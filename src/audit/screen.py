"""Automated screening of the subsample: pre-filter, LLM screen, validation.

The pre-filter settles the clearest rows from metadata already in
screening.csv. The rest are read by an LLM from the full App Store product
page, against protocol/inclusion_criteria.md loaded verbatim at run time. Every
judgment carries a quote, and a quote that isn't on the page sends the row to
me, as do low confidence, contradictions and disagreement with the pre-filter.

Every raw response is kept in private/screening_llm/, so a re-run replays the
recorded decisions instead of asking again: the model can't be made
deterministic, so this is what repeatable means here.

Validation serves a blind stratified sample of the LLM's decisions for me to
screen by hand, and the agreement threshold in config/screening.yaml decides
whether the automated screen stands.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import unicodedata
from typing import Any, Literal

import numpy as np
import yaml
from bs4 import BeautifulSoup
from pydantic import BaseModel, ValidationError

from . import paths
from .allocate import allocate
from .frame import (CONFIRM_COLS, DRAFTED_FIELDS, IMPORT_COLS, _is_complete,
                    awaiting_confirmation, changed_from_draft, label_source, row_problems)
from .rejected import wilson
from .schemas import COLUMNS
from .util import atomic_write_json, read_csv, rel, sha256_text, split_list, utc_now_iso, write_csv

PROMPT_VERSION = 2

CRITERIA_SECTIONS = ("## 2.", "## 3.", "### 4.3", "### 5.1", "### 5.2")

# Shelves on the product page that describe other apps.
OTHER_APP_SHELVES = ("More by", "You Might Also Like")

DECISION_COLS = IMPORT_COLS + ("decision_source", "decision_confidence")

# Decisions a person made or confirmed. Nothing automatic overwrites them.
HUMAN_SOURCES = ("human", "draft+human")


def load_config() -> dict[str, Any]:
    return yaml.safe_load(paths.SCREENING_YAML.read_text())


def _truthy(v: Any) -> bool:
    return str(v or "").strip().lower() == "true"


def _subsample(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [r for r in rows if _truthy(r.get("screening_subsample"))]


def llm_dir():
    return paths.PRIVATE / "screening_llm"


def worksheet_path():
    return paths.PRIVATE / "screening_worksheet.csv"


def run_json():
    return paths.FRAME_DIR / "screen_auto.json"


# =============================================================================
# Pre-filter
# =============================================================================

def prefilter_tier(row: dict[str, str], cfg: dict[str, Any]) -> tuple[str, str]:
    ai = split_list(row.get("ai_feature_matches"))
    provider = bool(split_list(row.get("provider_matches")))
    processing = bool(split_list(row.get("on_device_matches"))
                      or split_list(row.get("ambiguous_matches")))
    weak = {w.lower() for w in cfg["weak_ai_keywords"]}

    if provider and len(ai) >= cfg["include_min_ai_keywords"] and not processing:
        return "auto_include", f"provider named, {len(ai)} AI keywords, no processing-location language"
    if (not provider and len(ai) <= cfg["exclude_max_ai_keywords"]
            and all(a.lower() in weak for a in ai)):
        return "auto_exclude", f"{len(ai)} weak AI keyword(s) only, no provider named"
    return "ambiguous", (f"{len(ai)} AI keywords, provider {'named' if provider else 'not named'}"
                         + (", processing-location language" if processing else ""))


def _clear_decision(r: dict[str, str]) -> None:
    for c in DECISION_COLS:
        r[c] = ""


def run_prefilter() -> int:
    cfg = load_config()["prefilter"]
    rows = read_csv(paths.SCREENING_CSV)
    sub = _subsample(rows)
    if not sub:
        print(f"No screening subsample in {rel(paths.SCREENING_CSV)}. Run: make frame")
        return 1

    for r in sub:
        tier, reason = prefilter_tier(r, cfg)
        r["prefilter_tier"], r["prefilter_reason"] = tier, reason
        if r.get("decision_source") in HUMAN_SOURCES:
            continue
        if tier == "auto_exclude":
            r.update({
                "confirm_free": r["is_free"], "confirm_english": r["has_english"],
                "confirm_ai_feature": "false", "confirm_ai_usable_unpaid": "false",
                "confirm_on_device_claim": "false", "confirm_include": "false",
                "ai_centrality": "",
                "screening_notes": "X4 (pre-filter: weak AI keywords only, no provider named)",
                "decision_source": "prefilter", "decision_confidence": "rule",
            })
        elif r.get("decision_source") == "prefilter":
            _clear_decision(r)

    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])

    tiers = ("auto_include", "ambiguous", "auto_exclude")
    cats = sorted({r["primary_genre"] for r in sub})
    print(f"Pre-filter — {len(sub)} subsample rows ({rel(paths.SCREENING_YAML)})")
    print("=" * 72)
    print(f"  {'category':<20}" + "".join(f"{t:>14}" for t in tiers))
    for c in cats:
        print(f"  {c:<20}" + "".join(
            f"{sum(1 for r in sub if r['primary_genre'] == c and r['prefilter_tier'] == t):>14}"
            for t in tiers))
    print(f"  {'total':<20}" + "".join(
        f"{sum(1 for r in sub if r['prefilter_tier'] == t):>14}" for t in tiers))
    print("=" * 72)
    print("  auto_exclude rows are decided (X4). auto_include and ambiguous go to")
    print("  the LLM screen next: make screen-auto")
    return 0


# =============================================================================
# Inputs to the model
# =============================================================================

def load_criteria(md: str | None = None) -> str:
    """The criteria sections, verbatim. Missing a section is an error, not a skip."""
    lines = (md if md is not None else paths.INCLUSION_CRITERIA_MD.read_text()).splitlines()
    out = []
    for head in CRITERIA_SECTIONS:
        level = len(head.split()[0])
        start = next((i for i, l in enumerate(lines) if l.startswith(head + " ")), None)
        if start is None:
            raise KeyError(f"inclusion_criteria.md has no section {head!r}")
        end = next((j for j in range(start + 1, len(lines))
                    if re.match(rf"#{{2,{level}}} ", lines[j])), len(lines))
        out.append("\n".join(lines[start:end]).strip())
    return "\n\n".join(out)


def page_text(html: str) -> str:
    """Visible text of the product page, minus the shelves about other apps."""
    soup = BeautifulSoup(html, "lxml")
    for t in soup(["script", "style", "noscript", "svg", "template"]):
        t.decompose()
    main = soup.find("main") or soup.body or soup
    shelves = [h.find_parent("section") for h in main.find_all(["h2", "h3"])
               if h.get_text(" ", strip=True).startswith(OTHER_APP_SHELVES)]
    for s in shelves:
        if s is not None and s.parent is not None:
            s.decompose()
    return main.get_text("\n", strip=True)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    for a, b in (("‘", "'"), ("’", "'"), ("ʼ", "'"), ("“", '"'),
                 ("”", '"'), ("–", "-"), ("—", "-")):
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", s).strip().casefold()


def quote_on_page(quote: str, page: str) -> bool:
    return _norm(quote) in _norm(page)


# =============================================================================
# The model's answer
# =============================================================================

class Judgement(BaseModel):
    value: bool
    quote: str
    justification: str


class Centrality(BaseModel):
    value: Literal["ai_first", "ai_feature", "not_applicable"]
    quote: str
    justification: str


class Indicator(BaseModel):
    factor: str
    quote: str


class ChildDirected(BaseModel):
    indicators: list[Indicator]
    draft: Literal["likely_child_directed", "not_child_directed", "unclear"]
    reasoning: str


class Decision(BaseModel):
    free: Judgement
    english: Judgement
    ai_feature: Judgement
    ai_usable_unpaid: Judgement
    on_device_claim: Judgement
    include: Judgement
    exclusion_code: Literal["none", "X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8", "X9", "X10"]
    ai_centrality: Centrality
    child_directed: ChildDirected
    confidence: Literal["high", "medium", "low"]


SYSTEM = """You screen iOS apps for a research study. You are given the study's screening criteria, quoted verbatim from its protocol, and the text of one app's App Store product page. Apply the criteria exactly as written, to this page only. Do not use anything you know about the app or its developer from elsewhere.

For every field give a value, a quote, and a one-sentence justification. The quote must be one contiguous span copied character for character from the product page: no ellipses, no paraphrase, no joining of separate passages. If a judgment rests on the page saying nothing (for example, no on-device claim anywhere), leave the quote empty and say so in the justification.

Fields, each defined in the criteria:
- free: I1.
- english: I2.
- ai_feature: I3.
- ai_usable_unpaid: I4.
- on_device_claim: section 4.3.
- include: section 2 and section 3 together.
- exclusion_code: "none" when include is true. When include is false, the section 3 rule that excludes the app - never "none".
- ai_centrality: section 5.1. Judge it even when include is false; use not_applicable only if the app has no AI feature at all.
- child_directed: section 5.2. List the FTC child-directed factors the page shows, each with a quote, and give a draft determination. A person signs this off; it is not a finding.
- confidence: about free, english, ai_feature, ai_usable_unpaid, on_device_claim and include only; ai_centrality and child_directed do not affect it.
  high - the criteria, read as written, settle every one of those fields from this page, including where the criteria say what the page's silence means.
  medium - one of them needed interpretation, but the wording of the criteria resolves it.
  low - the page gives conflicting signals on ai_feature, ai_usable_unpaid or on_device_claim, or the wording of the criteria does not resolve the case."""


def prompt_sha(criteria: str) -> str:
    """Hash of everything that shapes the answer except the page itself."""
    schema = json.dumps(Decision.model_json_schema(), sort_keys=True)
    return sha256_text("\n".join((str(PROMPT_VERSION), SYSTEM, criteria, schema)))[:16]


def classify(client: Any, page: str, criteria: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """One call. Returns the decision, or None with the reason it couldn't be read."""
    content = (f"<criteria>\n{criteria}\n</criteria>\n\n"
               f"<product_page>\n{page}\n</product_page>")
    try:
        resp = client.messages.parse(
            model=cfg["model"], max_tokens=cfg["max_tokens"],
            output_config={"effort": cfg["effort"]},
            system=SYSTEM, messages=[{"role": "user", "content": content}],
            output_format=Decision,
        )
    except (ValidationError, ValueError) as e:
        # a truncated or malformed answer is recorded and routed, not retried forever
        return {"decision": None, "error": f"unparseable output: {str(e)[:200]}"}
    parsed = resp.parsed_output if resp.stop_reason == "end_turn" else None
    usage = getattr(resp, "usage", None)
    return {
        "decision": parsed.model_dump() if parsed is not None else None,
        "error": "" if parsed is not None else f"stop_reason={resp.stop_reason}",
        "stop_reason": resp.stop_reason, "model": resp.model,
        "request_id": getattr(resp, "_request_id", "") or "",
        "input_tokens": getattr(usage, "input_tokens", 0),
        "output_tokens": getattr(usage, "output_tokens", 0),
    }


def stored_record(path, cfg: dict[str, Any], psha: str, page: str) -> dict[str, Any] | None:
    """A stored response, if it came from this model, prompt, effort and page."""
    if not path.exists():
        return None
    rec = json.loads(path.read_text())
    same = (rec.get("model") == cfg["model"] and rec.get("prompt_sha") == psha
            and rec.get("page_sha") == sha256_text(page) and rec.get("effort") == cfg["effort"])
    return rec if same else None


def quote_failures(d: dict[str, Any], page: str) -> list[str]:
    bad = []
    for name in ("free", "english", "ai_feature", "ai_usable_unpaid", "on_device_claim",
                 "include", "ai_centrality"):
        q = d[name]["quote"]
        if q.strip() and not quote_on_page(q, page):
            bad.append(name)
    for i, ind in enumerate(d["child_directed"]["indicators"]):
        if ind["quote"].strip() and not quote_on_page(ind["quote"], page):
            bad.append(f"child_directed[{i}]")
    return bad


def to_row(d: dict[str, Any]) -> dict[str, str]:
    """The decision in screening.csv's vocabulary. No free text from the model:
    a justification can name the app, and screening.csv is committed."""
    b = lambda name: "true" if d[name]["value"] else "false"
    include = d["include"]["value"]
    cen = d["ai_centrality"]["value"]
    return {
        "confirm_free": b("free"), "confirm_english": b("english"),
        "confirm_ai_feature": b("ai_feature"), "confirm_ai_usable_unpaid": b("ai_usable_unpaid"),
        "confirm_on_device_claim": b("on_device_claim"), "confirm_include": b("include"),
        "ai_centrality": cen if include and cen != "not_applicable" else "",
        "screening_notes": "" if include else f"{d['exclusion_code']} (llm)",
        "decision_confidence": d["confidence"],
    }


def route_reasons(rec: dict[str, Any], tier: str) -> list[str]:
    """Why this row has to come to me. Empty means the LLM decision stands."""
    d = rec.get("decision")
    if d is None:
        return [f"no usable decision ({rec.get('error') or 'unknown'})"]
    out = []
    if d["confidence"] == "low":
        out.append("low confidence")
    if rec.get("quote_failures"):
        out.append(f"quote not on page: {', '.join(rec['quote_failures'])}")
    row = to_row(d)
    out += row_problems(row)
    if d["include"]["value"] and d["exclusion_code"] != "none":
        out.append(f"include=true with exclusion {d['exclusion_code']}")
    if not d["include"]["value"] and d["exclusion_code"] == "none":
        out.append("include=false with no exclusion code")
    if d["exclusion_code"] == "X5":
        # X5 needs the AI feature verified local on a device; a page can only claim it,
        # and excluding on the claim would remove exactly the cases R4 exists for
        out.append("X5 needs on-device verification")
    if tier == "auto_include" and not d["ai_feature"]["value"]:
        out.append("disagrees with the pre-filter on I3")
    return out


# =============================================================================
# make screen-auto
# =============================================================================

def _draft_summary(d: dict[str, Any] | None) -> str:
    if d is None:
        return ""
    flag = lambda n: f"{n}={'T' if d[n]['value'] else 'F'}"
    return " ".join([flag("free"), flag("english"), flag("ai_feature"), flag("ai_usable_unpaid"),
                     flag("on_device_claim"), flag("include"), d["exclusion_code"],
                     d["ai_centrality"]["value"], f"conf={d['confidence']}"])


def _write_worksheet(routed: list[dict[str, Any]]) -> None:
    """Routed rows for me, keeping any row I've already started on.

    Keeps every column already in the sheet: dropping the draft columns once
    turned confirmed draft+human rows into rows that would re-import as human.
    """
    path = worksheet_path()
    old = read_csv(path)
    existing = {r["frame_id"]: r for r in old
                if any(str(r.get(c, "")).strip() for c in CONFIRM_COLS)}
    rows = list(existing.values())
    for w in routed:
        if w["frame_id"] not in existing:
            rows.append(w)
    cols = ("frame_id", "trackName", "sellerName", "primary_genre", "app_store_url",
            "routed_because", "llm_draft", "llm_record") + IMPORT_COLS
    cols += tuple(c for c in (old[0] if old else {}) if c not in cols)
    write_csv(path, rows, cols, sort_key=lambda r: r["frame_id"])


def run_auto(limit: int | None = None, client: Any = None, store: Any = None) -> int:
    cfg = load_config()["classifier"]
    rows = read_csv(paths.SCREENING_CSV)
    sub = _subsample(rows)
    if not sub or not all(r.get("prefilter_tier") for r in sub):
        print("The pre-filter hasn't run on the subsample. Run: make prefilter")
        return 1
    todo = [r for r in sub if r["prefilter_tier"] in ("auto_include", "ambiguous")
            and r.get("decision_source") not in HUMAN_SOURCES]
    if limit:
        todo = todo[:limit]
    id_map = {r["frame_id"]: r for r in read_csv(paths.ID_MAP)}

    if store is None:
        from .labels import AppStoreClient
        store = AppStoreClient()
    print(f"Fetching {len(todo)} product pages (cached, 20/min)...")
    pages: dict[str, tuple[int | None, str]] = {}
    for r in todo:
        tid = id_map.get(r["frame_id"], {}).get("trackId")
        if not tid:
            pages[r["frame_id"]] = (0, "")
            continue
        try:
            html, status, _ = store.product_page(tid)
        except Exception as e:  # noqa: BLE001 - a network failure is retried on the next run
            print(f"  {r['frame_id']}  fetch failed, left for the next run: {type(e).__name__}")
            pages[r["frame_id"]] = (None, "")
            continue
        pages[r["frame_id"]] = (status, page_text(html) if status == 200 else "")
    print(f"  network: {getattr(store, 'n_network', 0)}   cached: {getattr(store, 'n_cached', 0)}")

    criteria = load_criteria()
    psha = prompt_sha(criteria)
    llm_dir().mkdir(parents=True, exist_ok=True)

    def cached(fid: str, page: str) -> dict[str, Any] | None:
        return stored_record(llm_dir() / f"{fid}.json", cfg, psha, page)

    need_call = [r for r in todo if pages[r["frame_id"]][0] == 200
                 and cached(r["frame_id"], pages[r["frame_id"]][1]) is None]
    if need_call and client is None:
        if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
            print()
            print(f"  ANTHROPIC_API_KEY is not set, so {len(need_call)} page(s) are fetched and")
            print("  cached but not classified. Put the key in .env and re-run.")
            return 1
        import anthropic
        client = anthropic.Anthropic(max_retries=4)

    routed, n_api_fail = [], sum(1 for st, _ in pages.values() if st is None)
    for r in todo:
        fid = r["frame_id"]
        status, page = pages[fid]
        tier = r["prefilter_tier"]
        if status is None:
            continue
        if status != 200:
            rec = {"decision": None, "error": f"product page HTTP {status or 'no trackId'}"}
        else:
            rec = cached(fid, page)
            if rec is None:
                try:
                    rec = classify(client, page, criteria, cfg)
                except Exception as e:  # noqa: BLE001 - logged and retried on the next run
                    if type(e).__name__ == "AuthenticationError":
                        print(f"  API key rejected: {e}")
                        return 1
                    n_api_fail += 1
                    print(f"  {fid}  API error, left for the next run: {type(e).__name__}")
                    continue
                rec.update({
                    "frame_id": fid, "model": cfg["model"], "effort": cfg["effort"],
                    "max_tokens": cfg["max_tokens"], "prompt_version": PROMPT_VERSION,
                    "prompt_sha": psha, "page_sha": sha256_text(page),
                    "classified_at": utc_now_iso(),
                    "quote_failures": quote_failures(rec["decision"], page) if rec["decision"] else [],
                })
                atomic_write_json(llm_dir() / f"{fid}.json", rec)
        reasons = route_reasons(rec, tier)

        _clear_decision(r)
        if reasons:
            r["decision_source"] = "routed"
            r["decision_confidence"] = (rec.get("decision") or {}).get("confidence", "")
            m = id_map.get(fid, {})
            routed.append({
                "frame_id": fid, "trackName": m.get("trackName", ""),
                "sellerName": m.get("sellerName", ""), "primary_genre": r["primary_genre"],
                "app_store_url": m.get("trackViewUrl", ""),
                "routed_because": reasons, "llm_draft": _draft_summary(rec.get("decision")),
                "llm_record": rel(llm_dir() / f"{fid}.json"),
            })
        else:
            r.update(to_row(rec["decision"]))
            r["decision_source"] = "prefilter+llm" if tier == "auto_include" else "llm"

    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])
    _write_worksheet(routed)
    summary = write_run_record(sub, cfg, psha, criteria)

    print()
    print(f"LLM screen — {cfg['model']}, effort {cfg['effort']}, prompt v{PROMPT_VERSION} ({psha})")
    print("=" * 72)
    for k, v in summary["decision_source"].items():
        print(f"  {k:<16} {v:>4}")
    print(f"  LLM includes / excludes: {summary['llm_include']} / {summary['llm_exclude']}")
    print(f"  quote check failures:    {summary['n_quote_failures']}")
    print(f"  tokens in / out:         {summary['input_tokens']} / {summary['output_tokens']}")
    if routed:
        print(f"  {len(routed)} row(s) routed to you: {rel(worksheet_path())}")
        print("  Fill them in, then: make screening-import")
    if n_api_fail:
        print(f"  {n_api_fail} fetch or API failure(s). Re-run; finished rows are replayed, "
              f"not re-asked.")
    print(f"  run record: {rel(run_json())}")
    return 1 if n_api_fail else 0


def write_run_record(sub: list[dict[str, str]], cfg: dict[str, Any], psha: str,
                     criteria: str) -> dict[str, Any]:
    """Committed provenance for the screen. Built from the stored records, not the
    clock, so a replay writes the same bytes."""
    recs = [json.loads(p.read_text()) for p in sorted(llm_dir().glob("FRAME-*.json"))]
    recs = [x for x in recs if x.get("prompt_sha") == psha]
    sources: dict[str, int] = {}
    for r in sub:
        k = r.get("decision_source") or "undecided"
        sources[k] = sources.get(k, 0) + 1
    llm_rows = [r for r in sub if r.get("decision_source") in ("llm", "prefilter+llm")]
    stamps = sorted(x["classified_at"] for x in recs if x.get("classified_at"))
    out = {
        "model": cfg["model"], "effort": cfg["effort"], "max_tokens": cfg["max_tokens"],
        "prompt_version": PROMPT_VERSION, "prompt_sha": psha,
        "criteria_sha": sha256_text(criteria)[:16],
        "criteria_sections": list(CRITERIA_SECTIONS),
        "n_subsample": len(sub),
        "prefilter_tier": {t: sum(1 for r in sub if r.get("prefilter_tier") == t)
                           for t in ("auto_include", "ambiguous", "auto_exclude")},
        "decision_source": dict(sorted(sources.items())),
        "llm_include": sum(1 for r in llm_rows if _truthy(r.get("confirm_include"))),
        "llm_exclude": sum(1 for r in llm_rows if not _truthy(r.get("confirm_include"))),
        "n_classified": len(recs),
        "n_quote_failures": sum(1 for x in recs if x.get("quote_failures")),
        "input_tokens": sum(x.get("input_tokens", 0) for x in recs),
        "output_tokens": sum(x.get("output_tokens", 0) for x in recs),
        "classified_between": [stamps[0], stamps[-1]] if stamps else [],
    }
    atomic_write_json(run_json(), out)
    return out


# =============================================================================
# make screen-draft: a second model drafts worksheet rows for me to confirm
# =============================================================================

DRAFT_COLS = ("draft_source", "draft_confidence", "draft_flags", "draft_evidence",
              "draft_values", "confirmed")


def draft_dir():
    return paths.PRIVATE / "screening_drafts"


def draft_json():
    return paths.FRAME_DIR / "screen_draft.json"


def drafted_worksheets():
    from .rejected import worksheet_path as audit_worksheet
    return (blind_path(), audit_worksheet(), worksheet_path())


def _evidence(d: dict[str, Any]) -> str:
    out = []
    for f in ("free", "english", "ai_feature", "ai_usable_unpaid", "on_device_claim", "include"):
        x = d[f]
        q = f'"{x["quote"]}"' if x["quote"].strip() else "(page silent)"
        out.append(f"{f}={'T' if x['value'] else 'F'}: {q} - {x['justification']}")
    c = d["ai_centrality"]
    out.append(f"ai_centrality={c['value']}: \"{c['quote']}\" - {c['justification']}")
    if d["exclusion_code"] != "none":
        out.append(f"exclusion={d['exclusion_code']}")
    return " || ".join(out)


def run_draft(client: Any = None, store: Any = None) -> int:
    """Fill each unconfirmed worksheet row with a second model's answer and its evidence.

    The values are a draft: every reader of the worksheets ignores them until I
    set confirmed=yes, and the row is then recorded as draft+human, never human.
    Rows I filled by hand or already confirmed are left alone.
    """
    cfg = load_config()["drafter"]
    criteria = load_criteria()
    psha = prompt_sha(criteria)
    source = f"{cfg['model']} prompt v{PROMPT_VERSION} {psha}"
    id_map = {r["frame_id"]: r for r in read_csv(paths.ID_MAP)}
    if store is None:
        from .labels import AppStoreClient
        store = AppStoreClient()
    draft_dir().mkdir(parents=True, exist_ok=True)

    n = {"drafted": 0, "no_page": 0, "flagged": 0, "failed": 0}
    for ws_path in drafted_worksheets():
        rows = read_csv(ws_path)
        if not rows:
            continue
        cols = tuple(rows[0]) + tuple(c for c in DRAFT_COLS if c not in rows[0])
        for w in rows:
            if str(w.get("confirmed", "")).strip().lower() == "yes":
                continue
            if not w.get("draft_source") and any(str(w.get(c, "")).strip() for c in CONFIRM_COLS):
                continue
            fid = w["frame_id"]
            tid = id_map.get(fid, {}).get("trackId")
            try:
                html, status, _ = store.product_page(tid) if tid else ("", 0, False)
            except Exception as e:  # noqa: BLE001 - retried on the next run
                print(f"  {fid}  fetch failed, left for the next run: {type(e).__name__}")
                n["failed"] += 1
                continue
            if status != 200:
                w["draft_flags"] = (f"product page HTTP {status or 'no trackId'} - "
                                    f"check whether the app is delisted (X8)")
                n["no_page"] += 1
                continue
            page = page_text(html)
            path = draft_dir() / f"{fid}.json"
            rec = stored_record(path, cfg, psha, page)
            if rec is None:
                if client is None:
                    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
                        print("  ANTHROPIC_API_KEY is not set. Put it in .env and re-run.")
                        return 1
                    import anthropic
                    client = anthropic.Anthropic(max_retries=4)
                try:
                    rec = classify(client, page, criteria, cfg)
                except Exception as e:  # noqa: BLE001 - retried on the next run
                    if type(e).__name__ == "AuthenticationError":
                        print(f"  API key rejected: {e}")
                        return 1
                    print(f"  {fid}  API error, left for the next run: {type(e).__name__}")
                    n["failed"] += 1
                    continue
                rec.update({
                    "frame_id": fid, "model": cfg["model"], "effort": cfg["effort"],
                    "max_tokens": cfg["max_tokens"], "prompt_version": PROMPT_VERSION,
                    "prompt_sha": psha, "page_sha": sha256_text(page),
                    "classified_at": utc_now_iso(),
                    "quote_failures": quote_failures(rec["decision"], page) if rec["decision"] else [],
                })
                atomic_write_json(path, rec)
            d = rec.get("decision")
            if d is None:
                w["draft_flags"] = f"no draft ({rec.get('error') or 'unknown'})"
                n["failed"] += 1
                continue
            vals = to_row(d)
            for c in IMPORT_COLS:
                w[c] = vals[c]
            if not d["include"]["value"]:
                w["screening_notes"] = f"{d['exclusion_code']} (draft)"
            flags = route_reasons(rec, "")
            w.update({"draft_source": source, "draft_confidence": d["confidence"],
                      "draft_flags": flags, "draft_evidence": _evidence(d),
                      "draft_values": "|".join(str(w.get(c, "")).strip().lower()
                                               for c in DRAFTED_FIELDS),
                      "confirmed": ""})
            n["drafted"] += 1
            n["flagged"] += bool(flags)
        write_csv(ws_path, rows, cols, sort_key=lambda r: r["frame_id"])

    recs = [json.loads(p.read_text()) for p in sorted(draft_dir().glob("FRAME-*.json"))]
    recs = [x for x in recs if x.get("prompt_sha") == psha and x.get("model") == cfg["model"]]
    stamps = sorted(x["classified_at"] for x in recs if x.get("classified_at"))
    atomic_write_json(draft_json(), {
        "model": cfg["model"], "effort": cfg["effort"], "max_tokens": cfg["max_tokens"],
        "prompt_version": PROMPT_VERSION, "prompt_sha": psha, "n_records": len(recs),
        "n_quote_failures": sum(1 for x in recs if x.get("quote_failures")),
        "input_tokens": sum(x.get("input_tokens", 0) for x in recs),
        "output_tokens": sum(x.get("output_tokens", 0) for x in recs),
        "classified_between": [stamps[0], stamps[-1]] if stamps else [],
    })

    print(f"Drafts — {cfg['model']}, effort {cfg['effort']}, prompt v{PROMPT_VERSION} ({psha})")
    print("=" * 72)
    print(f"  drafted for you to confirm: {n['drafted']}  ({n['flagged']} flagged for a closer look)")
    print(f"  no product page (check X8): {n['no_page']}")
    if n["failed"]:
        print(f"  failed, re-run to retry:   {n['failed']}")
    print()
    print("  In each worksheet, check every drafted row against its product page,")
    print("  correct anything wrong, and set confirmed=yes. Nothing reads a draft")
    print("  until then, and confirmed rows are recorded as draft+human:")
    for ws_path in drafted_worksheets():
        print(f"    {rel(ws_path)}")
    return 1 if n["failed"] else 0


# =============================================================================
# make screen-dev: prompt development on apps outside the subsample
# =============================================================================

def dev_json():
    return paths.FRAME_DIR / "screen_dev.json"


def draw_dev(rows: list[dict[str, str]], n: int, seed: int,
             pf_cfg: dict[str, Any]) -> list[dict[str, str]]:
    """Auto-passing apps outside the subsample that the LLM would be shown.

    The prompt is developed on these, so the rows it is evaluated on never
    shape it.
    """
    pool = [r for r in sorted(rows, key=lambda r: r["frame_id"])
            if _truthy(r.get("auto_screen_pass")) and not _truthy(r.get("screening_subsample"))
            and prefilter_tier(r, pf_cfg)[0] != "auto_exclude"]
    h = int.from_bytes(hashlib.sha256(f"{seed}|dev".encode()).digest()[:8], "big")
    idx = np.random.default_rng(h ^ seed).choice(len(pool), size=min(n, len(pool)), replace=False)
    return [pool[i] for i in sorted(idx)]


def run_dev(n: int = 30, client: Any = None, store: Any = None) -> int:
    cfg = load_config()
    seed = cfg["validation"]["seed"]
    picked = draw_dev(read_csv(paths.SCREENING_CSV), n, seed, cfg["prefilter"])
    id_map = {r["frame_id"]: r for r in read_csv(paths.ID_MAP)}
    if store is None:
        from .labels import AppStoreClient
        store = AppStoreClient()
    criteria = load_criteria()
    psha = prompt_sha(criteria)
    effort = cfg["classifier"]["effort"]
    out_dir = paths.PRIVATE / "screening_dev" / f"{psha}-{effort}"
    out_dir.mkdir(parents=True, exist_ok=True)

    reasons: dict[str, int] = {}
    conf: dict[str, int] = {}
    n_routed = n_include = n_quote = tokens_in = tokens_out = 0
    for r in picked:
        fid = r["frame_id"]
        html, status, _ = store.product_page(id_map[fid]["trackId"])
        page = page_text(html) if status == 200 else ""
        path = out_dir / f"{fid}.json"
        if path.exists():
            rec = json.loads(path.read_text())
        elif status != 200:
            rec = {"decision": None, "error": f"product page HTTP {status}"}
        else:
            if client is None:
                import anthropic
                client = anthropic.Anthropic(max_retries=4)
            rec = classify(client, page, criteria, cfg["classifier"])
            rec["quote_failures"] = quote_failures(rec["decision"], page) if rec["decision"] else []
            atomic_write_json(path, rec)
        rs = route_reasons(rec, prefilter_tier(r, cfg["prefilter"])[0])
        n_routed += bool(rs)
        for x in rs:
            k = x.split(":")[0]
            reasons[k] = reasons.get(k, 0) + 1
        d = rec.get("decision")
        if d:
            conf[d["confidence"]] = conf.get(d["confidence"], 0) + 1
            n_include += d["include"]["value"]
        n_quote += bool(rec.get("quote_failures"))
        tokens_in += rec.get("input_tokens", 0)
        tokens_out += rec.get("output_tokens", 0)

    meta = json.loads(dev_json().read_text()) if dev_json().exists() else {}
    meta.update({"seed": seed, "n": len(picked), "frame_ids": [r["frame_id"] for r in picked]})
    meta.setdefault("runs", {})[f"v{PROMPT_VERSION}-{effort}"] = {
        "prompt_sha": psha, "criteria_sha": sha256_text(criteria)[:16],
        "model": cfg["classifier"]["model"], "effort": cfg["classifier"]["effort"],
        "routed": n_routed, "routed_by_reason": dict(sorted(reasons.items())),
        "confidence": dict(sorted(conf.items())), "include": n_include,
        "quote_failures": n_quote, "input_tokens": tokens_in, "output_tokens": tokens_out,
    }
    atomic_write_json(dev_json(), meta)

    print(f"Prompt development — v{PROMPT_VERSION} ({psha}) on {len(picked)} apps outside "
          f"the subsample (seed {seed})")
    print("=" * 72)
    for v, run in meta["runs"].items():
        print(f"  {v}: routed {run['routed']}/{len(picked)}  confidence {run['confidence']}  "
              f"include {run['include']}  quote failures {run['quote_failures']}")
        for k, c in run["routed_by_reason"].items():
            print(f"        {c:>3}  {k}")
    print(f"  written to {rel(dev_json())}; screening.csv is untouched")
    return 0


# =============================================================================
# make screen-validate
# =============================================================================

VALIDATED_FIELDS = CONFIRM_COLS + ("ai_centrality",)


def validation_json():
    return paths.FRAME_DIR / "screen_validation.json"


def validation_csv():
    return paths.FRAME_DIR / "screen_validation.csv"


def blind_path():
    return paths.PRIVATE / "validation_blind.csv"


def draw_validation(rows: list[dict[str, str]], n: int, seed: int) -> list[dict[str, str]]:
    """Stratified on category x the LLM's include decision, so both kinds of
    error are in the draw roughly in proportion."""
    pool = sorted((r for r in _subsample(rows) if r.get("decision_source") == "llm"),
                  key=lambda r: r["frame_id"])
    cells: dict[str, list[dict[str, str]]] = {}
    for r in pool:
        cells.setdefault(f"{r['primary_genre']}|{r['confirm_include']}", []).append(r)
    alloc = allocate({k: float(len(v)) for k, v in cells.items()}, min(n, len(pool)),
                     {k: len(v) for k, v in cells.items()})
    picked = []
    for k in sorted(cells):
        h = hashlib.sha256(f"{seed}|validate|{k}".encode()).digest()[:8]
        idx = np.random.default_rng(int.from_bytes(h, "big") ^ seed).permutation(len(cells[k]))
        picked += [cells[k][i] for i in sorted(idx[:alloc.get(k, 0)])]
    return sorted(picked, key=lambda r: r["frame_id"])


def score(pairs: list[tuple[dict[str, str], dict[str, str]]],
          stands_at: float, revise_at: float) -> dict[str, Any]:
    """Agreement between (llm, human) rows, and which branch of the rule it lands in."""
    v = lambda r, c: str(r.get(c, "")).strip().lower()
    per_field = {}
    for c in VALIDATED_FIELDS:
        use = pairs if c != "ai_centrality" else [
            (a, b) for a, b in pairs if v(a, "confirm_include") == v(b, "confirm_include") == "true"]
        k = sum(1 for a, b in use if v(a, c) == v(b, c))
        lo, hi = wilson(k, len(use)) if use else (None, None)
        per_field[c] = {"agree": k, "n": len(use), "rate": k / len(use) if use else None,
                        "ci95": [lo, hi]}
    k_all = sum(1 for a, b in pairs if all(v(a, c) == v(b, c) for c in CONFIRM_COLS))
    lo, hi = wilson(k_all, len(pairs))
    matrix = {f"llm_{x}_human_{y}": sum(1 for a, b in pairs
                                        if v(a, "confirm_include") == x and v(b, "confirm_include") == y)
              for x in ("true", "false") for y in ("true", "false")}
    rate = per_field["confirm_include"]["rate"]
    branch = ("stands" if rate >= stands_at else "revise" if rate >= revise_at else "abandon")
    return {"n": len(pairs), "per_field": per_field,
            "all_six_agree": {"agree": k_all, "rate": k_all / len(pairs), "ci95": [lo, hi]},
            "confusion_confirm_include": matrix, "include_agreement": rate,
            "stands_at": stands_at, "revise_at": revise_at, "branch": branch}


BRANCH_TEXT = {
    "stands": "The automated screen stands. Report the agreement rate and its interval.",
    "revise": ("Analyse the disagreements below, revise the prompt (bump PROMPT_VERSION), "
               "re-run make screen-auto, and re-validate on a fresh draw."),
    "abandon": ("Automated screening is abandoned. The subsample is screened by hand; "
                "report this and the measured agreement."),
}


def run_validate() -> int:
    cfg = load_config()["validation"]
    rows = read_csv(paths.SCREENING_CSV)

    if not validation_json().exists():
        picked = draw_validation(rows, cfg["n"], cfg["seed"])
        if not picked:
            print("No LLM-decided rows to validate. Run: make screen-auto")
            return 1
        id_map = {r["frame_id"]: r for r in read_csv(paths.ID_MAP)}
        blind = []
        for r in picked:
            m = id_map.get(r["frame_id"], {})
            d = paths.DESCRIPTIONS / f"{r['frame_id']}.txt"
            blind.append({"frame_id": r["frame_id"], "trackName": m.get("trackName", ""),
                          "sellerName": m.get("sellerName", ""),
                          "primary_genre": r["primary_genre"],
                          "app_store_url": m.get("trackViewUrl", ""),
                          "description_excerpt": d.read_text(encoding="utf-8")[:400]
                          if d.exists() else ""})
        write_csv(blind_path(), blind, ("frame_id", "trackName", "sellerName", "primary_genre",
                                        "app_store_url", "description_excerpt") + IMPORT_COLS,
                  sort_key=lambda r: r["frame_id"])
        snap = [{"frame_id": r["frame_id"], "primary_genre": r["primary_genre"],
                 **{f"llm_{c}": r.get(c, "") for c in VALIDATED_FIELDS}} for r in picked]
        write_csv(validation_csv(), snap,
                  ("frame_id", "primary_genre") + tuple(f"llm_{c}" for c in VALIDATED_FIELDS)
                  + tuple(f"human_{c}" for c in VALIDATED_FIELDS),
                  sort_key=lambda r: r["frame_id"])
        pool = sum(1 for r in _subsample(rows) if r.get("decision_source") == "llm")
        atomic_write_json(validation_json(), {
            "seed": cfg["seed"], "n_drawn": len(picked), "pool_size": pool,
            "prompt_sha": json.loads(run_json().read_text())["prompt_sha"]
            if run_json().exists() else "",
            "drawn_at": utc_now_iso(),
        })
        print(f"Validation draw — {len(picked)} of {pool} LLM-decided rows (seed {cfg['seed']})")
        print("=" * 72)
        print(f"  blind worksheet: {rel(blind_path())}  (no tier, no LLM output)")
        print("  Screen each from its product page exactly as inclusion_criteria.md")
        print("  §2–§3 describe, then re-run: make screen-validate")
        return 0

    meta = json.loads(validation_json().read_text())
    snap = {r["frame_id"]: r for r in read_csv(validation_csv())}
    blind = {r["frame_id"]: r for r in read_csv(blind_path())}
    problems = []
    for fid in snap:
        w = blind.get(fid, {})
        if awaiting_confirmation(w):
            problems.append((fid, "model draft not confirmed yet"))
        elif not _is_complete(w):
            problems.append((fid, "not screened yet"))
        else:
            problems += [(fid, m) for m in row_problems(w)]
    if problems:
        print(f"Validation — {len(snap) - len({f for f, _ in problems})}/{len(snap)} screened")
        for fid, m in problems[:40]:
            print(f"    {fid}: {m}")
        print("  Finish the blind worksheet and re-run.")
        return 1

    pairs = []
    for fid, s in snap.items():
        llm = {c: s[f"llm_{c}"] for c in VALIDATED_FIELDS}
        human = {c: str(blind[fid].get(c, "")).strip().lower() for c in VALIDATED_FIELDS}
        for c in VALIDATED_FIELDS:
            s[f"human_{c}"] = human[c]
        pairs.append((llm, human))
    res = score(pairs, cfg["stands_at"], cfg["revise_at"])
    meta.update(res)
    sources = [label_source(blind[fid]) for fid in snap]
    meta["labels"] = {k: sources.count(k) for k in sorted(set(sources))}
    meta["n_changed_from_draft"] = sum(changed_from_draft(blind[fid]) for fid in snap)
    meta["blind"] = all(x == "human" for x in sources)
    meta["scored_at"] = utc_now_iso()
    atomic_write_json(validation_json(), meta)
    write_csv(validation_csv(), list(snap.values()), tuple(next(iter(snap.values()))),
              sort_key=lambda r: r["frame_id"])

    by_id = {r["frame_id"]: r for r in rows}
    for fid in snap:
        for c in IMPORT_COLS:
            raw = str(blind[fid].get(c, "")).strip()
            by_id[fid][c] = raw if c == "screening_notes" else raw.lower()
        by_id[fid]["decision_source"] = label_source(blind[fid])
        by_id[fid]["decision_confidence"] = ""
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])

    print(f"Validation — {res['n']} rows, seed {meta['seed']}")
    if not meta["blind"]:
        print(f"  NOT BLIND: {meta['labels'].get('draft+human', 0)} labels are model drafts I "
              f"confirmed; I changed {meta['n_changed_from_draft']} of them. Report it that way.")
    print("=" * 72)
    for c, f in res["per_field"].items():
        if f["n"]:
            print(f"  {c:<26} {f['agree']:>3}/{f['n']:<3} {f['rate']:.1%}  "
                  f"(Wilson 95% {f['ci95'][0]:.1%}–{f['ci95'][1]:.1%})")
    a = res["all_six_agree"]
    print(f"  {'all six confirm fields':<26} {a['agree']:>3}/{res['n']:<3} {a['rate']:.1%}")
    m = res["confusion_confirm_include"]
    print()
    print("  confirm_include        human true   human false")
    print(f"    llm true           {m['llm_true_human_true']:>10}   {m['llm_true_human_false']:>11}")
    print(f"    llm false          {m['llm_false_human_true']:>10}   {m['llm_false_human_false']:>11}")
    print("=" * 72)
    print(f"  BRANCH: {res['branch'].upper()} — agreement on confirm_include "
          f"{res['include_agreement']:.1%} (stands at {cfg['stands_at']:.0%}, "
          f"revise at {cfg['revise_at']:.0%})")
    print(f"  {BRANCH_TEXT[res['branch']]}")
    print(f"  Your 40 decisions now replace the LLM's in {rel(paths.SCREENING_CSV)}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.screen")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prefilter", help="sort the subsample into three tiers")
    a = sub.add_parser("auto", help="LLM-screen what the pre-filter didn't settle")
    a.add_argument("--limit", type=int, default=None)
    sub.add_parser("validate", help="blind validation draw, then score it")
    sub.add_parser("draft", help="a second model drafts worksheet rows for me to confirm")
    d = sub.add_parser("dev", help="classify held-out frame apps with the current prompt")
    d.add_argument("-n", type=int, default=30)
    args = ap.parse_args(argv)
    if args.cmd == "prefilter":
        return run_prefilter()
    if args.cmd == "auto":
        return run_auto(limit=args.limit)
    if args.cmd == "dev":
        return run_dev(n=args.n)
    if args.cmd == "draft":
        return run_draft()
    return run_validate()


if __name__ == "__main__":
    raise SystemExit(main())
