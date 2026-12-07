"""Error audit of every automatic screening decision.

Four populations, each with its own error:

  keyword_rejected   the keyword auto-screen rejected it; never screened at all
  prefilter_exclude  the metadata pre-filter excluded it (X4) with no LLM call
  prefilter_include  the pre-filter settled I3 and the LLM the rest
  llm                the LLM decided it; measured by make screen-validate

The first three are drawn here, seeded, and served blind in one worksheet; the
fourth is read from the validation. They are reported separately because they
are different errors: an auto-include that should have been excluded puts an
ineligible app in the sample, which is worse than missing one.

First run draws and writes the worksheet. Later runs add the tier samples once
the screen has produced them, validate the worksheet, copy the pseudonymous
columns into data/frame/rejected_audit.csv, and once every row is screened,
report each error rate with a Wilson 95% interval.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from typing import Any

import numpy as np
import yaml

from . import paths
from .frame import (CONFIRM_COLS, IMPORT_COLS, _is_complete, awaiting_confirmation,
                    changed_from_draft, label_source, row_problems)
from .util import atomic_write_json, read_csv, rel, utc_now_iso, write_csv

DEFAULT_N = 30
DEFAULT_SEED = 20260915
# share of rejected apps that turn out eligible before the keywords get revised
DEFAULT_THRESHOLD = 0.10

WORKSHEET_COLS = (
    "frame_id", "trackName", "sellerName", "primary_genre", "user_rating_count",
    "dev_scale", "content_advisory_rating", "app_store_url", "ai_feature_matches",
    "on_device_matches", "ambiguous_matches", "subscription_matches",
    "description_excerpt",
) + IMPORT_COLS
AUDIT_COLS = ("frame_id", "population", "primary_genre", "dev_scale",
              "rejection_reason") + IMPORT_COLS + ("label_source", "changed_from_draft")

# population -> the decision_source it is drawn from, and the hand-screened
# confirm_include value that means the automatic decision was wrong
TIER_POPULATIONS = {"prefilter_exclude": "prefilter", "prefilter_include": "prefilter+llm"}
ERROR_IF_HUMAN_SAYS = {"keyword_rejected": "true", "prefilter_exclude": "true",
                       "prefilter_include": "false"}


def worksheet_path():
    return paths.PRIVATE / "rejected_audit_worksheet.csv"


def audit_csv():
    return paths.FRAME_DIR / "rejected_audit.csv"


def audit_json():
    return paths.FRAME_DIR / "rejected_audit.json"


def read_audit() -> list[dict[str, str]]:
    """Rows drawn before the tier populations existed are the keyword audit."""
    rows = read_csv(audit_csv())
    for r in rows:
        r["population"] = r.get("population") or "keyword_rejected"
    return rows


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return float("nan"), float("nan")
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def rejection_reason(r: dict[str, str]) -> list[str]:
    out = []
    if r.get("is_free") != "true":
        out.append("not_free")
    if r.get("has_english") != "true":
        out.append("not_english")
    if r.get("ai_feature_candidate") != "true":
        out.append("no_ai_keyword")
    return out


def draw(rows: list[dict[str, str]], n: int, seed: int) -> list[dict[str, str]]:
    pool = sorted((r for r in rows if r.get("auto_screen_pass") == "false"),
                  key=lambda r: r["frame_id"])
    if len(pool) <= n:
        return pool
    idx = np.random.default_rng(seed).choice(len(pool), size=n, replace=False)
    return [pool[i] for i in sorted(idx)]


def draw_tier(rows: list[dict[str, str]], source: str, n: int, seed: int) -> list[dict[str, str]]:
    pool = sorted((r for r in rows if r.get("screening_subsample") == "true"
                   and r.get("decision_source") == source), key=lambda r: r["frame_id"])
    if len(pool) <= n:
        return pool
    h = int.from_bytes(hashlib.sha256(f"{seed}|audit|{source}".encode()).digest()[:8], "big")
    idx = np.random.default_rng(h ^ seed).choice(len(pool), size=n, replace=False)
    return [pool[i] for i in sorted(idx)]


def _worksheet_row(r: dict[str, str], names: dict[str, dict[str, str]],
                   desc: dict[str, str]) -> dict[str, Any]:
    fid = r["frame_id"]
    m = names.get(fid, {})
    return {
        "frame_id": fid, "trackName": m.get("trackName", ""),
        "sellerName": m.get("sellerName", ""), "primary_genre": r["primary_genre"],
        "user_rating_count": r["user_rating_count"], "dev_scale": r["dev_scale"],
        "content_advisory_rating": r["content_advisory_rating"],
        "app_store_url": m.get("trackViewUrl", ""),
        "ai_feature_matches": r["ai_feature_matches"],
        "on_device_matches": r["on_device_matches"],
        "ambiguous_matches": r["ambiguous_matches"],
        "subscription_matches": r["subscription_matches"],
        "description_excerpt": desc.get(fid, "")[:400],
    }


def add_tier_samples(n: int, seed: int) -> list[str]:
    """Append the pre-filter tiers to the audit once the screen has produced them.

    Each tier is drawn once. The worksheet shows no population, so a row's tier
    can't steer how I screen it.
    """
    rows = read_csv(paths.SCREENING_CSV)
    audit = read_audit()
    have = {r["population"] for r in audit}
    meta = json.loads(audit_json().read_text()) if audit_json().exists() else {}
    added = []
    for pop, source in TIER_POPULATIONS.items():
        if pop in have:
            continue
        picked = draw_tier(rows, source, n, seed)
        if not picked:
            continue
        ids = {r["frame_id"] for r in picked}
        names = {r["frame_id"]: r for r in read_csv(paths.ID_MAP) if r["frame_id"] in ids}
        desc = _descriptions(ids)
        ws = read_csv(worksheet_path())
        cols = WORKSHEET_COLS + tuple(c for c in (ws[0] if ws else {}) if c not in WORKSHEET_COLS)
        ws += [_worksheet_row(r, names, desc) for r in picked]
        write_csv(worksheet_path(), ws, cols, sort_key=lambda r: r["frame_id"])
        audit += [{"frame_id": r["frame_id"], "population": pop,
                   "primary_genre": r["primary_genre"], "dev_scale": r["dev_scale"],
                   "rejection_reason": source} for r in picked]
        meta.setdefault("tier_draws", {})[pop] = {
            "seed": seed, "n_drawn": len(picked),
            "pool_size": sum(1 for r in rows if r.get("decision_source") == source
                             and r.get("screening_subsample") == "true"),
            "drawn_at": utc_now_iso()}
        added.append(f"{pop}: {len(picked)}")
    if added:
        write_csv(audit_csv(), audit, AUDIT_COLS, sort_key=lambda r: r["frame_id"])
        atomic_write_json(audit_json(), meta)
    return added


def _descriptions(frame_ids: set[str]) -> dict[str, str]:
    """Listing descriptions from the cached API responses, no network.

    Only auto-passing apps had their description saved during the frame build,
    so rejected ones are recovered by replaying the enumeration offline.
    """
    out = {}
    for fid in frame_ids:
        p = paths.DESCRIPTIONS / f"{fid}.txt"
        if p.exists():
            out[fid] = p.read_text(encoding="utf-8")
    missing = frame_ids - set(out)
    if not missing:
        return out
    from .frame import EnumerationLog, enumerate_apps, load_configs
    from .itunes import ITunesClient
    tid_to_fid = {r["trackId"]: r["frame_id"] for r in read_csv(paths.ID_MAP)
                  if r["frame_id"] in missing}
    try:
        cats, kw = load_configs()
        records = enumerate_apps(ITunesClient(offline=True), cats, kw, EnumerationLog())
    except LookupError as e:
        print(f"  cache incomplete, descriptions left blank: {e}")
        return out
    for tid, rec in records.items():
        fid = tid_to_fid.get(str(tid))
        if fid:
            out[fid] = str(rec.get("description") or "")
    return out


def write_worksheet(n: int = DEFAULT_N, seed: int = DEFAULT_SEED,
                    threshold: float = DEFAULT_THRESHOLD) -> int:
    rows = read_csv(paths.SCREENING_CSV)
    if not rows:
        print(f"No screening file at {rel(paths.SCREENING_CSV)}. Run: make frame")
        return 1
    picked = draw(rows, n, seed)
    ids = {r["frame_id"] for r in picked}
    names = {r["frame_id"]: r for r in read_csv(paths.ID_MAP) if r["frame_id"] in ids}
    desc = _descriptions(ids)

    ws = [_worksheet_row(r, names, desc) for r in picked]
    audit = [{"frame_id": r["frame_id"], "population": "keyword_rejected",
              "primary_genre": r["primary_genre"], "dev_scale": r["dev_scale"],
              "rejection_reason": rejection_reason(r)} for r in picked]

    write_csv(worksheet_path(), ws, WORKSHEET_COLS, sort_key=lambda r: r["frame_id"])
    write_csv(audit_csv(), audit, AUDIT_COLS, sort_key=lambda r: r["frame_id"])
    n_pool = sum(1 for r in rows if r.get("auto_screen_pass") == "false")
    atomic_write_json(audit_json(), {
        "seed": seed, "n_drawn": len(picked), "pool_size": n_pool,
        "drawn_at": utc_now_iso(), "threshold": threshold,
    })

    print(f"Rejected-app audit — drew {len(picked)} of {n_pool} rejected apps (seed {seed})")
    print("=" * 72)
    print(f"  worksheet: {rel(worksheet_path())}  (gitignored, has names and links)")
    print(f"  record:    {rel(audit_csv())}")
    print()
    print("  Screen each row exactly as the main worksheet (inclusion_criteria.md")
    print("  §2–§3), then re-run: make audit-rejected")
    return 0


def check(threshold: float | None = None) -> int:
    ws = read_csv(worksheet_path())
    audit = read_audit()
    meta = json.loads(audit_json().read_text()) if audit_json().exists() else {}
    threshold = threshold if threshold is not None else meta.get("threshold", DEFAULT_THRESHOLD)
    by_id = {r["frame_id"]: r for r in audit}

    problems: list[tuple[str, str]] = []
    for w in ws:
        fid = w["frame_id"]
        if fid not in by_id:
            problems.append((fid, "not in the drawn audit sample"))
            continue
        if awaiting_confirmation(w) or not any(str(w.get(c, "")).strip() for c in CONFIRM_COLS):
            continue
        msgs = row_problems(w)
        if msgs:
            problems.extend((fid, m) for m in msgs)
            continue
        for c in IMPORT_COLS:
            v = str(w.get(c, "")).strip()
            by_id[fid][c] = v.lower() if c != "screening_notes" else v
        by_id[fid]["label_source"] = label_source(w)
        by_id[fid]["changed_from_draft"] = changed_from_draft(w)
    write_csv(audit_csv(), audit, AUDIT_COLS, sort_key=lambda r: r["frame_id"])

    done = [r for r in audit if _is_complete(r)]
    print(f"Screening error audit — {len(done)}/{len(audit)} screened")
    print("=" * 72)
    for fid, msg in problems:
        print(f"    {fid}: {msg}")
    if problems or len(done) < len(audit):
        print(f"  {len(audit) - len(done)} row(s) still to screen. Re-run when done.")
        return 1

    pops: dict[str, dict[str, Any]] = {}
    for pop, wrong in ERROR_IF_HUMAN_SAYS.items():
        members = [r for r in done if r["population"] == pop]
        if not members:
            continue
        k = sum(1 for r in members if r["confirm_include"] == wrong)
        lo, hi = wilson(k, len(members))
        pops[pop] = {"n": len(members), "n_error": k, "rate": round(k / len(members), 4),
                     "n_draft_confirmed": sum(1 for r in members if r.get("label_source") == "draft+human"),
                     "n_changed_from_draft": sum(1 for r in members
                                                 if r.get("changed_from_draft") == "true"),
                     "ci95_low": round(lo, 4), "ci95_high": round(hi, 4),
                     "error": ("should have been excluded" if wrong == "false"
                               else "should have been included"),
                     "error_ids": [r["frame_id"] for r in members if r["confirm_include"] == wrong]}

    kw = [r for r in done if r["population"] == "keyword_rejected"]
    fn = [r for r in kw if r["confirm_include"] == "true"]
    n, k = len(kw), len(fn)
    lo, hi = wilson(k, n)
    rate = k / n if n else float("nan")
    by_reason: dict[str, int] = {}
    for r in fn:
        for reason in r["rejection_reason"].split("|"):
            by_reason[reason] = by_reason.get(reason, 0) + 1
    revise = rate >= threshold
    meta.update({
        "n_screened": n, "n_false_negative": k, "rate": round(rate, 4),
        "ci95_low": round(lo, 4), "ci95_high": round(hi, 4), "threshold": threshold,
        "false_negatives_by_reason": by_reason, "revise_keywords": revise,
        "false_negative_ids": [r["frame_id"] for r in fn], "scored_at": utc_now_iso(),
        "populations": pops,
    })
    atomic_write_json(audit_json(), meta)
    _apply_tier_decisions(done)

    for pop, p in pops.items():
        print(f"  {pop:<18} {p['n_error']:>2}/{p['n']:<3} {p['rate']:.1%} {p['error']}  "
              f"(Wilson 95% {p['ci95_low']:.1%}–{p['ci95_high']:.1%})")
    llm = validation_errors()
    if llm:
        print(f"  {'llm':<18} {llm['n_false_include']:>2}/{llm['n']:<3} should have been excluded, "
              f"{llm['n_false_exclude']} should have been included (from make screen-validate)")
    print(f"  keyword threshold: {threshold:.0%}")
    print("=" * 72)
    if revise:
        print("  KEYWORD FALSE-NEGATIVE RATE AT OR ABOVE THRESHOLD.")
        print("  Revise config/keywords.yaml and re-screen the frame (make frame)")
        print("  before drawing the sample. This costs about a week.")
    else:
        print("  Keyword false negatives below threshold. Report every rate and its")
        print("  interval as a limitation.")
    print(f"  written to {rel(audit_json())}")
    return 0


def validation_errors() -> dict[str, int] | None:
    """The LLM population's errors, from the scored screen validation."""
    p = paths.FRAME_DIR / "screen_validation.json"
    meta = json.loads(p.read_text()) if p.exists() else {}
    m = meta.get("confusion_confirm_include")
    if not m:
        return None
    return {"n": meta["n"], "n_false_include": m["llm_true_human_false"],
            "n_false_exclude": m["llm_false_human_true"]}


def _apply_tier_decisions(done: list[dict[str, str]]) -> None:
    """My audit decisions replace the automatic ones for the tier rows I screened."""
    tier_ids = {r["frame_id"]: r for r in done if r.get("population") in TIER_POPULATIONS}
    if not tier_ids:
        return
    from .schemas import COLUMNS
    rows = read_csv(paths.SCREENING_CSV)
    for r in rows:
        a = tier_ids.get(r["frame_id"])
        if a is None:
            continue
        for c in IMPORT_COLS:
            r[c] = a.get(c, "")
        r["decision_source"], r["decision_confidence"] = a.get("label_source") or "human", ""
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.rejected")
    ap.add_argument("--n", type=int, default=DEFAULT_N)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--threshold", type=float, default=None)
    a = ap.parse_args(argv)
    fresh = not worksheet_path().exists()
    if fresh:
        write_worksheet(a.n, a.seed, a.threshold if a.threshold is not None
                        else DEFAULT_THRESHOLD)
    cfg = yaml.safe_load(paths.SCREENING_YAML.read_text())["audit"]
    added = add_tier_samples(cfg["n_per_tier"], cfg["seed"])
    if added:
        print(f"  added pre-filter tier samples (seed {cfg['seed']}): {', '.join(added)}")
    if fresh or added:
        print("  Screen the new rows, then re-run: make audit-rejected")
        return 0
    return check(a.threshold)


if __name__ == "__main__":
    raise SystemExit(main())
