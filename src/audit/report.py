"""Regenerate outputs/numbers.md from the data files.

Nothing here is hardcoded - every figure comes from a committed artefact and
each section names the file it came from. Sections with no data yet say so
rather than disappearing.

The compliance section always emits the primary rate and both bounds together.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from typing import Any

from . import paths
from .schemas import CODES, SEVERITY
from .util import atomic_write_text, read_csv, rel, utc_now_iso

UNRESOLVED_HEADLINE_THRESHOLD = 0.30


def _truthy(v: Any) -> bool:
    return str(v or "").strip().lower() == "true"


def _pct(n: int, d: int) -> str:
    return f"{n / d:.1%}" if d else "—"



def compute_bounds(codes: list[dict[str, Any]],
                   code_field: str = "app_code") -> dict[str, Any]:
    """The bounds rule, as arithmetic.

    Fixed 2026-09-20 in protocol/evidence_taxonomy.md, before collection started:

        primary         = C / R
        lower           = C / (R + U)        every Tier 3 non-compliant
        upper           = (C + U) / (R + U)  every Tier 3 compliant
        unresolved rate = U / (R + U)

    Headline is the primary rate at or below 30% unresolved, the range above it.
    All four come back together; there's deliberately no way to get one alone.
    """
    resolved = [r for r in codes if _truthy(r.get("resolved"))]
    unresolved = [r for r in codes if not _truthy(r.get("resolved"))]
    R, U = len(resolved), len(unresolved)
    C = sum(1 for r in resolved
            if (r.get(code_field) or r.get("app_code")) == "compliant")
    total = R + U

    unres_rate = (U / total) if total else 0.0
    return {
        "R": R, "U": U, "C": C, "total": total,
        "primary": (C / R) if R else float("nan"),
        "lower": (C / total) if total else float("nan"),
        "upper": ((C + U) / total) if total else float("nan"),
        "unresolved_rate": unres_rate,
        "headline": ("bounded_range" if unres_rate > UNRESOLVED_HEADLINE_THRESHOLD
                     else "primary"),
    }


def in_surprise_band(exp: dict[str, Any], value: float) -> bool:
    if exp.get("surprise_if_zero") and value == 0:
        return True
    if "surprise_below" in exp and value < exp["surprise_below"]:
        return True
    return "surprise_above" in exp and value > exp["surprise_above"]


def measure_expectations(sessions: list[dict[str, Any]],
                         label_meta: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The measured value for each pre-registered expectation that has data.

    Definitions and denominators are protocol/expectations.md §2. Proportions
    come back as k and n so the interval can be shown; a measure with no data is
    simply absent.
    """
    from .session import read_summary

    out: dict[str, dict[str, Any]] = {}
    mins = []
    for s in sessions:
        try:
            m = float(s.get("minutes") or 0)
        except ValueError:
            continue
        if m > 0:
            mins.append(m)
    if mins:
        out["minutes_per_app"] = {"value": statistics.median(mins), "n": len(mins)}

    meta = {m["app_id"]: m for m in label_meta}
    summaries = {s["app_id"]: read_summary(s["app_id"]) for s in sessions}
    summaries = {a: v for a, v in summaries.items() if v}
    if summaries:
        n = len(summaries)
        out["tier3_rate"] = {"k": sum(1 for v in summaries.values()
                                      if v.get("tier") == "tier3_unresolved"), "n": n}
        out["aggregator_share"] = {"k": sum(1 for v in summaries.values()
                                            if v.get("tier1_aggregators")), "n": n}
        with_label = [a for a in summaries if a in meta]
        if with_label:
            out["dnc_while_transmitting"] = {"k": sum(
                1 for a in with_label
                if _truthy(meta[a].get("declares_data_not_collected"))
                and summaries[a].get("n_canary_hits", 0) > 0
                and summaries[a].get("tier") in {"tier1_confirmed_direct",
                                                 "tier2_inferred_relay"}),
                "n": len(with_label)}

    fetched = [m for m in label_meta
               if _truthy(m.get("label_retrieved")) or _truthy(m.get("label_absent"))]
    if fetched:
        out["names_ai_provider"] = {"k": sum(1 for m in fetched
                                             if _truthy(m.get("ai_mention_in_listing"))),
                                    "n": len(fetched)}

    if paths.AGREEMENT_JSON.exists():
        agr = json.loads(paths.AGREEMENT_JSON.read_text())
        if agr.get("n_resolved"):
            out["static_agreement"] = {"k": agr["n_agree"], "n": agr["n_resolved"]}

    for m in out.values():
        if "k" in m:
            m["value"] = m["k"] / m["n"]
    return out


class Report:
    def __init__(self) -> None:
        self.L: list[str] = []
        self.frame = read_csv(paths.FRAME_CSV)
        self.screening = read_csv(paths.SCREENING_CSV)
        self.sample = read_csv(paths.SAMPLE_CSV)
        self.reserve = read_csv(paths.RESERVE_CSV)
        self.strata = read_csv(paths.STRATA_CSV)
        self.subs = read_csv(paths.SUBSTITUTIONS_CSV)
        self.labels = read_csv(paths.PRIVACY_LABELS_CSV)
        self.label_meta = read_csv(paths.LABEL_META_CSV)
        self.sessions = read_csv(paths.SESSION_LOG_CSV)
        self.codes = read_csv(paths.CODES_CSV)
        self.coding_log = read_csv(paths.CODING_LOG_CSV)
        self.seed = (paths.SEED_TXT.read_text().strip()
                     if paths.SEED_TXT.exists() else "(not drawn)")

    def A(self, s: str = "") -> None:
        self.L.append(s)

    def pending(self, what: str, how: str) -> None:
        self.A(f"> **Not yet collected.** {what}")
        self.A(f"> Run `{how}` once the prerequisite step is complete.")
        self.A()

    # --- sections ------------------------------------------------------------

    def header(self) -> None:
        self.A("# Numbers")
        self.A()
        self.A("Auto-generated by `src/audit/report.py`. **Do not edit by hand** —")
        self.A("regenerate with `make report`. Every figure below is read from a data")
        self.A("file, named in its section. No figure is hardcoded.")
        self.A()
        self.A(f"Generated: `{utc_now_iso()}`")
        self.A()
        self.A("## Data provenance")
        self.A()
        self.A("| Artefact | Rows | Present |")
        self.A("|---|---:|:--:|")
        for label, path, rows in (
            ("Frame", paths.FRAME_CSV, self.frame),
            ("Screening", paths.SCREENING_CSV, self.screening),
            ("Sample", paths.SAMPLE_CSV, self.sample),
            ("Reserve", paths.RESERVE_CSV, self.reserve),
            ("Strata table", paths.STRATA_CSV, self.strata),
            ("Substitutions", paths.SUBSTITUTIONS_CSV, self.subs),
            ("Privacy labels", paths.PRIVACY_LABELS_CSV, self.labels),
            ("Label metadata", paths.LABEL_META_CSV, self.label_meta),
            ("Session log", paths.SESSION_LOG_CSV, self.sessions),
            ("Codes", paths.CODES_CSV, self.codes),
            ("Coding log", paths.CODING_LOG_CSV, self.coding_log),
        ):
            self.A(f"| `{rel(path)}` | {len(rows)} | {'yes' if rows else 'no'} |")
        self.A()

    def frame_section(self) -> None:
        self.A("## 1. Sampling frame")
        self.A()
        self.A(f"Source: `{rel(paths.FRAME_CSV)}`, `{rel(paths.SCREENING_CSV)}`. "
               f"Procedure: `{rel(paths.ENUMERATION_PROCEDURE_MD)}`.")
        self.A()
        if not self.screening:
            self.pending("No frame has been built.", "make frame")
            return

        cats = sorted({r["primary_genre"] for r in self.screening})
        auto = [r for r in self.screening if _truthy(r.get("auto_screen_pass"))]
        sub = [r for r in self.screening if _truthy(r.get("screening_subsample"))]
        confirmed = [r for r in sub if _truthy(r.get("confirm_include"))]
        screened = [r for r in sub if str(r.get("confirm_include", "")).strip()]

        self.A("| Category | Enumerated | Passing auto-screen | In screening subsample | Confirmed included |")
        self.A("|---|---:|---:|---:|---:|")
        for c in cats:
            self.A(f"| {c} "
                   f"| {sum(1 for r in self.screening if r['primary_genre'] == c)} "
                   f"| {sum(1 for r in auto if r['primary_genre'] == c)} "
                   f"| {sum(1 for r in sub if r['primary_genre'] == c)} "
                   f"| {sum(1 for r in confirmed if r['primary_genre'] == c)} |")
        self.A(f"| **Total** | **{len(self.screening)}** | **{len(auto)}** "
               f"| **{len(sub)}** | **{len(confirmed)}** |")
        self.A()
        if not screened:
            self.A(f"**{len(sub)} apps await screening.** Run `make prefilter`, then "
                   f"`make screen-auto`.")
        elif len(screened) < len(sub):
            self.A(f"**{len(screened)} of {len(sub)} subsample apps decided.** The "
                   f"screening yield is reported once every row is decided.")
        else:
            yield_pct = _pct(len(confirmed), len(screened))
            self.A(f"Screening yield: **{len(confirmed)} / {len(screened)} = {yield_pct}** "
                   f"of the screened subsample met all four inclusion criteria.")
        self.A()
        self.A("> The study is a **two-stage sample**: a stratified subsample is drawn "
               "from the auto-passing pool and only that subsample is screened. "
               "See `protocol/inclusion_criteria.md` §6.")
        self.A()
        self._screening_provenance(sub)

    def _screening_provenance(self, sub: list[dict[str, Any]]) -> None:
        """Who decided each subsample row, and how well the automatic deciders did."""
        tiers = Counter(r.get("prefilter_tier") or "" for r in sub)
        if not any(tiers.values()) or not tiers.keys() - {""}:
            return
        sources = Counter(r.get("decision_source") or "undecided" for r in sub)
        self.A("### Who screened the subsample")
        self.A()
        self.A("Pre-filter thresholds: `config/screening.yaml`. Rules: "
               "`protocol/inclusion_criteria.md` §6 and §8.")
        self.A()
        self.A("| Pre-filter tier | Apps |")
        self.A("|---|---:|")
        for t in ("auto_include", "ambiguous", "auto_exclude"):
            self.A(f"| `{t}` | {tiers.get(t, 0)} |")
        self.A()
        self.A("| Decision source | Apps | Included |")
        self.A("|---|---:|---:|")
        for k in ("prefilter", "prefilter+llm", "llm", "routed", "human", "undecided"):
            if sources.get(k):
                inc = sum(1 for r in sub if (r.get("decision_source") or "undecided") == k
                          and _truthy(r.get("confirm_include")))
                self.A(f"| `{k}` | {sources[k]} | {inc} |")
        self.A()
        run = paths.FRAME_DIR / "screen_auto.json"
        if run.exists():
            m = json.loads(run.read_text())
            self.A(f"LLM screen: `{m['model']}`, effort `{m['effort']}`, prompt "
                   f"v{m['prompt_version']} (`{m['prompt_sha']}`), {m['n_classified']} pages "
                   f"classified, {m['n_quote_failures']} with a quote not found on the page. "
                   f"Record: `{rel(run)}`.")
            self.A()
        val = paths.FRAME_DIR / "screen_validation.json"
        v = json.loads(val.read_text()) if val.exists() else {}
        if "branch" in v:
            f = v["per_field"]["confirm_include"]
            self.A(f"**Validation:** agreement with my blind hand screening on "
                   f"`confirm_include` was **{f['agree']} / {f['n']} = {f['rate']:.1%}** "
                   f"(Wilson 95% {f['ci95'][0]:.1%}–{f['ci95'][1]:.1%}), seed `{v['seed']}`. "
                   f"Pre-registered rule: stands at {v['stands_at']:.0%}, revise at "
                   f"{v['revise_at']:.0%}. **Branch: {v['branch']}.**")
            self.A()
            if not v.get("blind", True):
                self.A(f"> **Not blind.** {v['labels'].get('draft+human', 0)} of the {v['n']} "
                       f"reference labels are second-model drafts I confirmed; I changed "
                       f"{v['n_changed_from_draft']}. Agreement against confirmed drafts is "
                       f"likely biased upward. See `protocol/inclusion_criteria.md` §8.")
                self.A()
            self.A("| Field | Agree | Rate (Wilson 95%) |")
            self.A("|---|---:|---:|")
            for c, x in v["per_field"].items():
                if x["n"]:
                    self.A(f"| `{c}` | {x['agree']} / {x['n']} | {x['rate']:.1%} "
                           f"({x['ci95'][0]:.1%}–{x['ci95'][1]:.1%}) |")
            m = v["confusion_confirm_include"]
            self.A()
            self.A("| `confirm_include` | Human true | Human false |")
            self.A("|---|---:|---:|")
            self.A(f"| LLM true | {m['llm_true_human_true']} | {m['llm_true_human_false']} |")
            self.A(f"| LLM false | {m['llm_false_human_true']} | {m['llm_false_human_false']} |")
            self.A()
        elif v:
            self.A(f"**Validation:** {v['n_drawn']} LLM decisions drawn (seed `{v['seed']}`), "
                   f"awaiting my blind screening (`make screen-validate`).")
            self.A()

    def sample_section(self) -> None:
        self.A("## 2. Sample")
        self.A()
        self.A(f"Source: `{rel(paths.SAMPLE_CSV)}`, `{rel(paths.STRATA_CSV)}`. "
               f"Seed: **`{self.seed}`** (`{rel(paths.SEED_TXT)}`).")
        self.A()
        if not self.sample:
            self.pending("No sample has been drawn.", "make sample")
            return

        self.A(f"**n = {len(self.sample)} sampled, {len(self.reserve)} reserve.**")
        self.A()
        for title, key in (("Developer scale", "dev_scale"),
                           ("Declared processing location", "processing_claim"),
                           ("AI centrality", "ai_centrality"),
                           ("Category", "primary_genre")):
            c = Counter((r.get(key) or "(untagged)") for r in self.sample)
            self.A(f"**{title}**")
            self.A()
            self.A("| Level | n | % |")
            self.A("|---|---:|---:|")
            for k, v in sorted(c.items()):
                self.A(f"| {k} | {v} | {_pct(v, len(self.sample))} |")
            self.A()

        coppa = sum(1 for r in self.sample if _truthy(r.get("coppa_candidate")))
        self.A(f"**COPPA candidates flagged for manual determination: {coppa} / "
               f"{len(self.sample)} ({_pct(coppa, len(self.sample))}).**")
        self.A()
        self.A("> A COPPA *candidate* flag is an age rating, which describes content "
               "suitability, not audience. It selects apps for the FTC's multi-factor "
               "child-directed determination; it is never itself that determination.")
        self.A()
        review = read_csv(paths.COPPA_REVIEW_CSV)
        done = [r for r in review if r.get("decision_source")]
        if not done:
            self.pending("No COPPA determinations recorded.", "make coppa-review && make coppa-import")
        else:
            det = Counter(r["determination"] for r in done)
            kept = sum(1 for r in done if r["decision_source"] == "llm+human")
            self.A(f"**My determination for {len(done)} of {coppa} candidates:** "
                   + ", ".join(f"`{k}` {det.get(k, 0)}"
                               for k in ("child_directed", "not_child_directed", "unclear")) + ".")
            self.A(f"The model's draft stood unchanged in {kept} of {len(done)}, checked with "
                   f"the draft in front of me rather than blind. Made from the App Store page "
                   f"alone: the FTC test also weighs evidence of the actual audience, which "
                   f"this study does not have.")
            self.A()

        if self.strata:
            self.A("### Strata table")
            self.A()
            self.A("| Stratum | Frame n | Frame share | Allocated | Sampled | Reserve |")
            self.A("|---|---:|---:|---:|---:|---:|")
            for r in self.strata:
                self.A(f"| `{r['stratum']}` | {r['frame_n']} | {r['frame_share']} "
                       f"| {r['allocated_n']} | {r['sample_n']} | {r['reserve_n']} |")
            self.A()

        if self.subs:
            self.A("### Substitutions")
            self.A()
            self.A("| Removed | Replacement | Same category | Same dev scale | Reason |")
            self.A("|---|---|:--:|:--:|---|")
            for s in self.subs:
                self.A(f"| {s['removed_app_id']} | {s['replacement_reserve_id']} "
                       f"| {s['same_category']} | {s['same_dev_scale']} | {s['reason']} |")
            self.A()

    def labels_section(self) -> None:
        self.A("## 3. Privacy Labels")
        self.A()
        self.A(f"Source: `{rel(paths.PRIVACY_LABELS_CSV)}`, `{rel(paths.LABEL_META_CSV)}`.")
        self.A()
        if not self.label_meta:
            self.pending("No labels recorded.", "make labels")
            return

        target = len(self.sample) or len(self.label_meta)
        got = sum(1 for m in self.label_meta if _truthy(m.get("label_retrieved")))
        absent = sum(1 for m in self.label_meta if _truthy(m.get("label_absent")))
        ai_mention = sum(1 for m in self.label_meta if _truthy(m.get("ai_mention_in_listing")))
        not_collected = sum(1 for m in self.label_meta
                            if _truthy(m.get("declares_data_not_collected")))
        no_uc = sum(1 for m in self.label_meta if _truthy(m.get("declares_no_user_content")))

        self.A("| Measure | n | of | % |")
        self.A("|---|---:|---:|---:|")
        self.A(f"| Labels recorded | {got} | {target} | {_pct(got, target)} |")
        self.A(f"| Publishing **no label at all** | {absent} | {target} | {_pct(absent, target)} |")
        self.A(f"| Mentioning AI or a provider anywhere | {ai_mention} | {target} | {_pct(ai_mention, target)} |")
        self.A(f"| Declaring **Data Not Collected** | {not_collected} | {target} | {_pct(not_collected, target)} |")
        self.A(f"| Declaring **no User Content** anywhere | {no_uc} | {target} | {_pct(no_uc, target)} |")
        self.A(f"| Total label rows | {len(self.labels)} | | |")
        self.A()
        self.A("> The last two rows are **contrary-disclosure candidates**, not findings. "
               "Only the whole-app *Data Not Collected* declaration can fire rule R2; "
               "omitting User Content is silence (R5/R6) and is reported separately. "
               "See `protocol/codebook.md` decision 5.")
        self.A()
        self.A("> A **missing** label is not a *Data Not Collected* claim: it makes no "
               "affirmative statement and so cannot be contradicted.")
        self.A()

        if self.labels:
            sec = Counter(r["section"] for r in self.labels)
            self.A("**Declared items by label section**")
            self.A()
            self.A("| Section | Rows |")
            self.A("|---|---:|")
            for k, v in sorted(sec.items()):
                self.A(f"| `{k}` | {v} |")
            self.A()
            uc = [r for r in self.labels if r.get("data_category") == "User Content"]
            apps_uc = len({r["app_id"] for r in uc})
            self.A(f"Apps declaring any **User Content**: **{apps_uc}** "
                   f"({_pct(apps_uc, target)} of {target}).")
            self.A()

    def sessions_section(self) -> None:
        from .session import read_summary

        self.A("## 4. Sessions and interception")
        self.A()
        self.A(f"Source: `{rel(paths.SESSION_LOG_CSV)}` plus each "
               f"`captures/<APP>/session_summary.json`.")
        self.A()
        if not self.sessions:
            self.pending("No interaction sessions run.", "make pilot")
            return

        mins = []
        for s in self.sessions:
            try:
                mins.append(float(s.get("minutes") or 0))
            except ValueError:
                pass
        mins = [m for m in mins if m > 0]

        tiers: Counter[str] = Counter()
        providers: Counter[str] = Counter()
        n_tls = n_canary = n_bypass = 0
        aggregators: Counter[str] = Counter()
        for s in self.sessions:
            summ = read_summary(s["app_id"])
            if not summ:
                continue
            tiers[summ.get("tier", "unknown")] += 1
            if summ.get("tls_failures"):
                n_tls += 1
            if summ.get("n_canary_hits", 0) > 0:
                n_canary += 1
            if summ.get("proxy_bypass_suspected"):
                n_bypass += 1
            for p in summ.get("tier1_providers", []):
                providers[p] += 1
            for p in summ.get("tier1_aggregators", []):
                aggregators[p] += 1

        n = len(self.sessions)
        if mins:
            self.A("| Time per app | Minutes |")
            self.A("|---|---:|")
            self.A(f"| Mean | {statistics.mean(mins):.1f} |")
            self.A(f"| Median | {statistics.median(mins):.1f} |")
            self.A(f"| Max | {max(mins):.1f} |")
            self.A()

        self.A("| Interception measure | n | of | % |")
        self.A("|---|---:|---:|---:|")
        self.A(f"| TLS failures observed (pinning candidates) | {n_tls} | {n} | {_pct(n_tls, n)} |")
        self.A(f"| Canary observed leaving the device | {n_canary} | {n} | {_pct(n_canary, n)} |")
        self.A(f"| Zero flows captured (proxy-bypass suspected) | {n_bypass} | {n} | {_pct(n_bypass, n)} |")
        self.A()
        if n_bypass:
            self.A("> Zero-flow sessions are **not clean negatives**. Retest with "
                   "VPN-based transparent interception before recording T3c.")
            self.A()

        self.A("**Tier distribution**")
        self.A()
        self.A("| Tier | Apps | % |")
        self.A("|---|---:|---:|")
        for t in sorted(tiers):
            self.A(f"| `{t}` | {tiers[t]} | {_pct(tiers[t], n)} |")
        self.A()

        if providers:
            self.A("**Providers detected (Tier 1)**")
            self.A()
            self.A("| Provider | Apps | Aggregator |")
            self.A("|---|---:|:--:|")
            for p, c in sorted(providers.items(), key=lambda kv: (-kv[1], kv[0])):
                self.A(f"| {p} | {c} | {'yes' if p in aggregators else 'no'} |")
            self.A()
            self.A("> An aggregator satisfies Tier 1 as to *a* third-party AI recipient, "
                   "but the underlying model provider is unknowable from the flow — to "
                   "us and to the user.")
            self.A()

        consent = Counter((s.get("consent_before_first_ai_call") or "unrecorded")
                          for s in self.sessions)
        self.A("**`consent_before_first_ai_call`** — the key 5.1.2(i) variable")
        self.A()
        self.A("| Value | Apps |")
        self.A("|---|---:|")
        for k in ("true", "false", "no_consent_screen", "unknown", "unrecorded"):
            if consent.get(k):
                self.A(f"| `{k}` | {consent[k]} |")
        self.A()
        if consent.get("false"):
            self.A(f"> **{consent['false']} app(s) transmitted user content before "
                   f"soliciting permission** — rule R10 candidates.")
            self.A()

    def coding_section(self) -> None:
        self.A("## 5. Disclosure coding and the bounds rule")
        self.A()
        self.A(f"Source: `{rel(paths.CODES_CSV)}`, `{rel(paths.CODING_LOG_CSV)}`. "
               f"Codebook: `{rel(paths.CODEBOOK_YAML)}`.")
        self.A()
        if not self.codes:
            self.pending("No apps coded.", "make code")
            self.A("When coding exists this section will always report the primary "
                   "rate **and both bounds together**, per the pre-registered rule in "
                   "`protocol/evidence_taxonomy.md` §6. There is no code path that "
                   "emits one without the others.")
            self.A()
            return

        codes = Counter(r["app_code"] for r in self.codes)
        b = compute_bounds(self.codes)
        R, U, C, total = b["R"], b["U"], b["C"], b["total"]

        self.A("| Code | Apps | % of all coded |")
        self.A("|---|---:|---:|")
        for c in sorted(codes, key=lambda x: -SEVERITY[x]):
            self.A(f"| `{c}` | {codes[c]} | {_pct(codes[c], len(self.codes))} |")
        self.A()

        unres_rate = b["unresolved_rate"]
        primary, lower, upper = b["primary"], b["lower"], b["upper"]

        self.A("### Compliance")
        self.A()
        self.A(f"Resolved (Tier 1 or 2): **R = {R}**; unresolved (Tier 3): **U = {U}**; "
               f"compliant among resolved: **C = {C}**.")
        self.A()
        self.A("| Figure | Definition | Value |")
        self.A("|---|---|---:|")
        self.A(f"| **Primary** | C / R | {primary:.1%} |" if R else
               "| **Primary** | C / R | — (no resolved apps) |")
        self.A(f"| Lower bound | C / (R+U) — every Tier 3 non-compliant | {lower:.1%} |")
        self.A(f"| Upper bound | (C+U) / (R+U) — every Tier 3 compliant | {upper:.1%} |")
        self.A(f"| Unresolved rate | U / (R+U) | {unres_rate:.1%} |")
        self.A()
        if b["headline"] == "bounded_range":
            self.A(f"> **HEADLINE = the bounded range {lower:.1%} – {upper:.1%}.** "
                   f"The unresolved rate of {unres_rate:.1%} exceeds the pre-registered "
                   f"{UNRESOLVED_HEADLINE_THRESHOLD:.0%} threshold, so the range is the "
                   f"headline number and the primary rate of {primary:.1%} is secondary.")
        else:
            self.A(f"> **HEADLINE = {primary:.1%}**, reported alongside the bounded "
                   f"range {lower:.1%} – {upper:.1%}. The unresolved rate of "
                   f"{unres_rate:.1%} is at or below the pre-registered "
                   f"{UNRESOLVED_HEADLINE_THRESHOLD:.0%} threshold.")
        self.A()
        self.A("> These bounds express **measurement uncertainty from "
               "non-interception**, not sampling error. They are not a confidence "
               "interval. Sampling precision is reported separately in "
               "`outputs/pilot_report.md`.")
        self.A()

        self._sensitivity()

        if self.coding_log:
            rules = Counter(r["rule_id"] for r in self.coding_log)
            self.A("**Rules fired** (audit trail: every coded triple cites one)")
            self.A()
            self.A("| Rule | Triples |")
            self.A("|---|---:|")
            for r in sorted(rules, key=lambda x: int(x[1:])):
                self.A(f"| `{r}` | {rules[r]} |")
            self.A()
            ntr = len(self.coding_log)
            self.A(f"Total triples coded: **{ntr}** across {len(self.codes)} apps "
                   f"(mean {ntr / len(self.codes):.1f} per app).")
            self.A()


    def _sensitivity(self) -> None:
        """Both pre-registered alternatives, reported next to the primary."""
        self.A("### Sensitivity analyses")
        self.A()
        self.A("Both were fixed in `config/codebook.yaml` before collection started, "
               "so neither can be chosen after seeing the numbers.")
        self.A()

        lenient = compute_bounds(self.codes, "app_code_lenient_recipient")
        strict = compute_bounds(self.codes)
        flips = sum(1 for r in self.codes
                    if r.get("app_code_lenient_recipient")
                    and r["app_code_lenient_recipient"] != r["app_code"])

        self.A("**1. Is naming AI enough, or must the recipient be identifiable?** "
               "(rule R15)")
        self.A()
        self.A("| Reading | Compliant | Rate among resolved |")
        self.A("|---|---:|---:|")
        self.A(f"| Strict - recipient identifiable (primary) | {strict['C']} "
               f"| {strict['primary']:.1%} |" if strict["R"] else
               "| Strict (primary) | — | — |")
        self.A(f"| Lenient - naming AI processing is enough | {lenient['C']} "
               f"| {lenient['primary']:.1%} |" if lenient["R"] else
               "| Lenient | — | — |")
        self.A()
        self.A(f"{flips} app(s) move between the two. 5.1.2(i) requires disclosing "
               f"*where* data is shared, which the strict reading takes literally; "
               f"the lenient reading treats \"where\" as the kind of recipient "
               f"rather than its name.")
        self.A()

        alt = Counter(r.get("app_code_r10_as_inadequate") or r["app_code"]
                      for r in self.codes)
        prim = Counter(r["app_code"] for r in self.codes)
        moved = sum(1 for r in self.codes
                    if r.get("app_code_r10_as_inadequate")
                    and r["app_code_r10_as_inadequate"] != r["app_code"])

        self.A("**2. Is consent solicited after transmission contrary, or merely "
               "inadequate?** (rule R10)")
        self.A()
        self.A("| Code | Primary | R10 as inadequate |")
        self.A("|---|---:|---:|")
        for c in sorted(set(prim) | set(alt), key=lambda x: -SEVERITY[x]):
            self.A(f"| `{c}` | {prim.get(c, 0)} | {alt.get(c, 0)} |")
        self.A()
        self.A(f"{moved} app(s) change code. **This does not move the compliance "
               f"rate** - both codings are non-compliant, so the count of compliant "
               f"apps is identical either way. What changes is the severity mix.")
        self.A()

    def _aggregators(self) -> None:
        """Apps where even a perfect disclosure leaves the recipient unknowable."""
        from .session import read_summary

        agg: dict[str, list[str]] = {}
        for srow in self.sessions:
            summ = read_summary(srow["app_id"])
            if not summ:
                continue
            for a in summ.get("tier1_aggregators", []):
                agg.setdefault(a, []).append(srow["app_id"])
        if not agg:
            return

        apps = {a for ids in agg.values() for a in ids}
        self.A("### Recipients the user cannot learn")
        self.A()
        self.A(f"**{len(apps)} app(s) route through an aggregator.**")
        self.A()
        self.A("| Aggregator | Apps |")
        self.A("|---|---:|")
        for a, ids in sorted(agg.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            self.A(f"| {a} | {len(ids)} |")
        self.A()
        self.A("> These are coded no differently from a direct provider call, and "
               "deliberately so: the developer's obligation is to disclose *their* "
               "recipient, and they cannot disclose a downstream routing decision "
               "they do not control. Penalising them for naming the aggregator "
               "accurately would be wrong.")
        self.A()
        self.A("> But it is a finding in its own right. Even under a fully compliant "
               "disclosure, the user cannot learn which model provider processed "
               "their content - a gap the Privacy Label has no way to express.")
        self.A()

    def static_section(self) -> None:
        self.A("## 6. Static evidence")
        self.A()
        self.A(f"Source: `{rel(paths.STATIC_SCAN_CSV)}`, `{rel(paths.STATIC_CODES_CSV)}`. "
               f"Prediction rule: `protocol/expectations.md` §3.")
        self.A()
        scans = read_csv(paths.STATIC_SCAN_CSV)
        if not scans:
            self.pending("No IPAs scanned.", "make static-scan")
            return
        codes = read_csv(paths.STATIC_CODES_CSV)
        n = len(scans)
        readable = sum(1 for r in scans if _truthy(r.get("readable")))
        enc = sum(1 for r in scans if _truthy(r.get("binary_encrypted")))
        man = sum(1 for r in scans if _truthy(r.get("privacy_manifest_present")))
        preds = Counter(r.get("static_prediction") or "unavailable" for r in scans)
        self.A("| Measure | Apps | of |")
        self.A("|---|---:|---:|")
        self.A(f"| IPA readable | {readable} | {n} |")
        self.A(f"| Main binary FairPlay-encrypted | {enc} | {readable} |")
        self.A(f"| Ships a PrivacyInfo.xcprivacy manifest | {man} | {readable} |")
        for k in ("direct", "no_direct_signal", "on_device_only", "unavailable"):
            self.A(f"| Static prediction `{k}` | {preds.get(k, 0)} | {n} |")
        self.A()
        if codes:
            self.A("**Label–static consistency.** Reported apart from the compliance codes in "
                   "§5 and never pooled with them: no static signal shows a transmission, so "
                   "these are candidates, at most medium confidence.")
            self.A()
            self.A("| Outcome | Static-only apps | Device apps |")
            self.A("|---|---:|---:|")
            from .coder import STATIC_OUTCOMES
            for o in STATIC_OUTCOMES:
                a = sum(1 for r in codes if r["static_outcome"] == o and r["evidence"] == "static_only")
                b = sum(1 for r in codes if r["static_outcome"] == o and r["evidence"] == "device+static")
                self.A(f"| `{o}` | {a} | {b} |")
            gap = sum(1 for r in codes if (r.get("manifest_types_not_on_label") or "").strip())
            self.A()
            self.A(f"Apps whose privacy manifests declare a data type their label omits: "
                   f"**{gap}** of {len(codes)}.")
            self.A()
        self.A("> **No direct signal is not evidence of no transmission.** Mach-O strings "
               "are encrypted, Swift packages leave no framework directory, and most AI "
               "apps relay through their own backend.")
        self.A()

    def policy_section(self) -> None:
        self.A("### Privacy policies against the Privacy Label")
        self.A()
        self.A(f"Source: `{rel(paths.POLICY_FETCH_CSV)}`, `{rel(paths.POLICY_CODES_CSV)}`, "
               f"`{rel(paths.STATIC_CODES_CSV)}`. Each policy was archived from the app's "
               f"App Store link and coded by an LLM with a verified quote for every "
               f"judgment; `decision_source` says which codings I have confirmed.")
        self.A()
        pol = read_csv(paths.POLICY_CODES_CSV)
        if not pol:
            self.pending("No privacy policies coded.", "make policies && make policy-code")
            return
        n = len(pol)
        src = Counter(r.get("decision_source") or "uncoded" for r in pol)
        self.A("Coding provenance: " + ", ".join(f"`{k}` {v}" for k, v in sorted(src.items())) + ".")
        checked = [r for r in pol if r.get("decision_source") in ("llm+human", "human")
                   and (r.get("model") or "").strip()]
        if checked:
            kept = sum(1 for r in checked if r["decision_source"] == "llm+human")
            self.A(f"Of the {len(checked)} model codings I confirmed, **{kept}** stood unchanged "
                   f"({_pct(kept, len(checked))}). I checked the model's answers with them in "
                   f"front of me rather than coding blind, so this is an upper bound on "
                   f"agreement, not an independent reliability figure.")
        if src.get("llm"):
            self.A(f"**{src['llm']} coding(s) are the model's alone and not yet confirmed.**")
        self.A()
        own = [r for r in pol if _truthy(r.get("is_app_policy"))]
        third = [r for r in own if _truthy(r.get("ai_third_party"))]
        named = [r for r in third if (r.get("ai_providers") or "").strip()]
        self.A("| Measure | Apps | of |")
        self.A("|---|---:|---:|")
        self.A(f"| Policy link leads to a policy for the app | {len(own)} | {n} |")
        self.A(f"| Policy says the app processes user content with AI "
               f"| {sum(1 for r in own if _truthy(r.get('mentions_ai')))} | {len(own)} |")
        self.A(f"| Policy says user content goes to a third party for AI | {len(third)} | {len(own)} |")
        self.A(f"| ... and names the provider | {len(named)} | {len(third)} |")
        self.A()
        prov = Counter(p for r in named for p in r["ai_providers"].split("|") if p)
        if prov:
            self.A("Providers named: " + ", ".join(f"{k} {v}" for k, v in prov.most_common()) + ".")
            self.A()
        codes = read_csv(paths.STATIC_CODES_CSV)
        if codes and "policy_label_outcome" in codes[0]:
            from .coder import POLICY_LABEL_OUTCOMES
            out = Counter(r["policy_label_outcome"] for r in codes)
            self.A("| Policy against label | Apps |")
            self.A("|---|---:|")
            for o in POLICY_LABEL_OUTCOMES:
                self.A(f"| `{o}` | {out.get(o, 0)} |")
            self.A()
            self.A("> A candidate, not a violation: Apple does not count data processed only "
                   "to serve a request in real time as collected, so a policy that sends "
                   "prompts to a provider and a label without User Content can both be "
                   "accurate.")
            self.A()

    def expectations_section(self) -> None:
        import yaml
        from .rejected import wilson

        self.A("## 7. Pre-registered expectations")
        self.A()
        self.A(f"Source: `{rel(paths.EXPECTATIONS_YAML)}`, defined in "
               f"`protocol/expectations.md`.")
        self.A()
        if not paths.EXPECTATIONS_YAML.exists():
            self.pending("No expectations registered.", "git log -- config/expectations.yaml")
            return
        cfg = yaml.safe_load(paths.EXPECTATIONS_YAML.read_text())
        measured = measure_expectations(self.sessions, self.label_meta)

        def fmt(v: float, unit: str) -> str:
            return f"{v:.0%}" if unit == "proportion" else f"{v:g}"

        self.A(f"Registered **{cfg['registered']}**, before any of the data below "
               f"existed. Predictions are shown for comparison only and are never "
               f"results.")
        self.A()
        self.A("| Measure | Predicted | Surprise if | Measured | |")
        self.A("|---|---|---|---|---|")
        n_surprise = 0
        for e in cfg["expectations"]:
            unit = e["unit"]
            lo, hi = e["expected"]
            pred = f"{fmt(lo, unit)}–{fmt(hi, unit)}"
            bands = []
            if "surprise_below" in e:
                bands.append(f"< {fmt(e['surprise_below'], unit)}")
            if "surprise_above" in e:
                bands.append(f"> {fmt(e['surprise_above'], unit)}")
            if e.get("surprise_if_zero"):
                bands.append("zero")
            m = measured.get(e["id"])
            if m is None:
                self.A(f"| {e['measure']} | {pred} | {' or '.join(bands)} "
                       f"| not yet measured | |")
                continue
            if "k" in m:
                ci_lo, ci_hi = wilson(m["k"], m["n"])
                got = (f"{m['k']}/{m['n']} = {m['value']:.0%} "
                       f"(95% CI {ci_lo:.0%}–{ci_hi:.0%})")
            else:
                got = f"{fmt(m['value'], unit)} (n = {m['n']})"
            if in_surprise_band(e, m["value"]):
                flag = "**SURPRISE**"
                n_surprise += 1
            elif lo <= m["value"] <= hi:
                flag = "as expected"
            else:
                flag = "outside expected"
            self.A(f"| {e['measure']} | {pred} | {' or '.join(bands)} | {got} | {flag} |")
        self.A()
        if n_surprise:
            self.A(f"> **{n_surprise} measure(s) landed in the pre-registered surprise "
                   f"band.** Report them as surprises, beside the prediction.")
            self.A()

    def limitations_section(self) -> None:
        from .rejected import audit_json

        self.A("## 8. Limitations")
        self.A()
        self.A("### Auto-screen false negatives")
        self.A()
        self.A(f"Source: `{rel(audit_json())}`. A seeded random sample of apps the "
               "keyword auto-screen rejected, hand-screened with the same criteria.")
        self.A()
        meta = json.loads(audit_json().read_text()) if audit_json().exists() else {}
        if "rate" not in meta:
            self.pending("Rejected-app audit not scored.", "make audit-rejected")
            return
        self.A("| | |")
        self.A("|---|---:|")
        self.A(f"| Rejected apps in frame | {meta['pool_size']} |")
        self.A(f"| Audited (seed `{meta['seed']}`) | {meta['n_screened']} |")
        self.A(f"| Should have been included | {meta['n_false_negative']} |")
        self.A(f"| False-negative rate | {meta['rate']:.1%} "
               f"(Wilson 95% CI {meta['ci95_low']:.1%}–{meta['ci95_high']:.1%}) |")
        self.A(f"| Revision threshold | {meta['threshold']:.0%} |")
        self.A()
        if meta.get("revise_keywords"):
            self.A("> **At or above threshold.** The keyword list needs revising and "
                   "the frame re-screening before the sample is final.")
            self.A()

        from .rejected import validation_errors
        pops = meta.get("populations", {})
        llm = validation_errors()
        if pops or llm:
            self.A("### Error rate of each automatic screening decision")
            self.A()
            self.A("Reported separately because they are different errors. An automatic "
                   "include that should have been excluded puts an ineligible app in the "
                   "sample.")
            self.A()
            self.A("| Population | Error | k / n | Rate (Wilson 95%) | Reference labels |")
            self.A("|---|---|---:|---:|---|")
            for name, p in pops.items():
                dc = p.get("n_draft_confirmed", 0)
                ref = (f"{dc} confirmed drafts ({p.get('n_changed_from_draft', 0)} changed)"
                       if dc else "hand-screened")
                self.A(f"| `{name}` | {p['error']} | {p['n_error']} / {p['n']} "
                       f"| {p['rate']:.1%} ({p['ci95_low']:.1%}–{p['ci95_high']:.1%}) | {ref} |")
            if llm:
                from .rejected import wilson
                for label, k in (("should have been excluded", llm["n_false_include"]),
                                 ("should have been included", llm["n_false_exclude"])):
                    lo, hi = wilson(k, llm["n"])
                    self.A(f"| `llm` | {label} | {k} / {llm['n']} "
                           f"| {k / llm['n']:.1%} ({lo:.1%}–{hi:.1%}) | see validation |")
            self.A()

    def outstanding(self) -> None:
        self.A("## 9. Outstanding before results are final")
        self.A()
        items = []
        if not any(str(r.get("confirm_include", "")).strip() for r in self.screening):
            items.append("Manual screening of the 300-app subsample "
                         "(`private/screening_worksheet.csv` → `make screening-check`)")
        from .rejected import audit_json
        if not audit_json().exists() or "rate" not in json.loads(audit_json().read_text()):
            items.append("Hand-screen the rejected-app audit (`make audit-rejected`)")
        if not self.sample:
            items.append("Draw the sample (`make sample`)")
        if self.sample and not all((r.get("ai_centrality") or "").strip() for r in self.sample):
            items.append("Sampled apps missing `ai_centrality` — check their screening "
                         "decisions (`make screening-check`)")
        if not self.label_meta:
            items.append("Record Privacy Labels (`make labels`)")
        if not self.sessions:
            items.append("Run the pilot sessions (`make validate-capture`, then `make pilot`)")
        if not self.codes:
            items.append("Code the sessions (`make code`)")
        items.append("Confirm the six pre-registered decisions in "
                     "`protocol/codebook.md` §7 still read correctly, then stop "
                     "revisiting them - they are fixed once coding starts")
        for i in items:
            self.A(f"- [ ] {i}")
        self.A()

    def build(self) -> str:
        self.header()
        self.frame_section()
        self.sample_section()
        self.labels_section()
        self.sessions_section()
        self._aggregators()
        self.coding_section()
        self.static_section()
        self.policy_section()
        self.expectations_section()
        self.limitations_section()
        self.outstanding()
        return "\n".join(self.L).rstrip() + "\n"


def build_report() -> int:
    paths.ensure_dirs()
    r = Report()
    text = r.build()
    atomic_write_text(paths.NUMBERS_MD, text)
    print(f"Wrote {rel(paths.NUMBERS_MD)} ({len(text.splitlines())} lines)")
    have = sum(1 for x in (r.frame, r.sample, r.labels, r.sessions, r.codes) if x)
    print(f"  {have}/5 pipeline stages have data")
    if not r.codes:
        print("  Compliance section is pending — no apps coded yet.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.report")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    ap.parse_args(argv)
    return build_report()


if __name__ == "__main__":
    raise SystemExit(main())
