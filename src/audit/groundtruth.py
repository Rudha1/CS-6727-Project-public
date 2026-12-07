"""The 10-app ground-truth subset: who gets a device session, and what it shows.

Selection is random within two groups, balanced between them rather than
proportional. The groups are the static prediction widened by the post-hoc AI
trace rule (protocol/expectations.md §6): the registered rule put all 40 apps in
one group, so balancing on it alone was impossible. A draw is accepted only if
it also spans enough categories and both AI-centrality types; the attempt number
that first satisfied them is recorded with the seed.

The report gives agreement under the registered prediction first, then under
the exploratory trace rule, each as PPV and NPV with the reweighted estimate
(protocol/expectations.md §4).
"""

from __future__ import annotations

import argparse
import hashlib
from typing import Any

import numpy as np
import yaml

from . import paths
from .rejected import wilson
from .util import atomic_write_json, read_csv, rel, utc_now_iso, write_csv

N_SUBSET = 10
MIN_CATEGORIES = 4
DEFAULT_SEED = 20261020
MAX_ATTEMPTS = 10_000

SUBSET_COLS = ("app_id", "role", "rank", "primary_genre", "ai_centrality",
               "static_prediction", "ai_trace", "predicts")


def subset_csv():
    return paths.GROUNDTRUTH_DIR / "subset.csv"


def subset_json():
    return paths.GROUNDTRUTH_DIR / "subset.json"


def predicts(static_prediction: str) -> str:
    """direct, or not_direct. on_device_only is a not-direct prediction."""
    return "direct" if static_prediction == "direct" else "not_direct"


def candidates() -> list[dict[str, str]]:
    scans = {r["app_id"]: r for r in read_csv(paths.STATIC_SCAN_CSV)}
    out = []
    for r in read_csv(paths.SAMPLE_CSV):
        pred = scans.get(r["app_id"], {}).get("static_prediction", "unavailable")
        if pred == "unavailable":
            continue
        trace = scans[r["app_id"]].get("ai_trace") == "true"
        out.append({"app_id": r["app_id"], "primary_genre": r["primary_genre"],
                    "ai_centrality": r.get("ai_centrality", ""), "static_prediction": pred,
                    "ai_trace": trace,
                    # the exploratory prediction used to balance the draw
                    "predicts": "direct" if trace else predicts(pred)})
    return sorted(out, key=lambda c: c["app_id"])


def _ok(pick: list[dict[str, str]]) -> bool:
    return (len({c["primary_genre"] for c in pick}) >= MIN_CATEGORIES
            and {c["ai_centrality"] for c in pick} >= {"ai_first", "ai_feature"})


def select(cands: list[dict[str, str]], n: int = N_SUBSET,
           seed: int = DEFAULT_SEED) -> tuple[list[dict[str, str]], list[dict[str, str]], int]:
    """(subset, reserve, attempt). attempt is 0 when no draw met the constraints."""
    groups = {g: [c for c in cands if c["predicts"] == g] for g in ("direct", "not_direct")}
    want = {"direct": min(n // 2, len(groups["direct"]))}
    want["not_direct"] = min(n - want["direct"], len(groups["not_direct"]))
    want["direct"] = min(n - want["not_direct"], len(groups["direct"]))

    h = int.from_bytes(hashlib.sha256(f"{seed}|groundtruth".encode()).digest()[:8], "big")
    rng = np.random.default_rng(h ^ seed)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        orders = {g: [groups[g][i] for i in rng.permutation(len(groups[g]))] for g in groups}
        pick = orders["direct"][:want["direct"]] + orders["not_direct"][:want["not_direct"]]
        if _ok(pick):
            reserve = orders["direct"][want["direct"]:] + orders["not_direct"][want["not_direct"]:]
            return pick, reserve, attempt
    return pick, orders["direct"][want["direct"]:] + orders["not_direct"][want["not_direct"]:], 0


def run_select(seed: int = DEFAULT_SEED) -> int:
    if subset_csv().exists():
        print(f"Subset already drawn: {rel(subset_csv())}. It is not redrawn.")
        return 1
    cands = candidates()
    if not cands:
        print("Need the sample and a static scan. Run: make sample, make static-scan")
        return 1
    pick, reserve, attempt = select(cands, seed=seed)
    rows = ([dict(c, role="subset", rank=i) for i, c in enumerate(pick, start=1)]
            + [dict(c, role="reserve", rank=i) for i, c in enumerate(reserve, start=1)])
    write_csv(subset_csv(), rows, SUBSET_COLS, sort_key=lambda r: (r["role"] != "subset", r["rank"]))
    atomic_write_json(subset_json(), {
        "seed": seed, "n": len(pick), "attempt": attempt, "constraints_met": attempt > 0,
        "min_categories": MIN_CATEGORIES, "pool": len(cands),
        "pool_by_prediction": {g: sum(1 for c in cands if c["predicts"] == g)
                               for g in ("direct", "not_direct")},
        "drawn_at": utc_now_iso()})

    print(f"Ground-truth subset — {len(pick)} of {len(cands)} scanned sample apps (seed {seed})")
    print("=" * 72)
    for c in pick:
        print(f"  {c['app_id']:<8} {c['primary_genre']:<18} {c['ai_centrality']:<11} {c['static_prediction']}")
    print("=" * 72)
    print(f"  categories: {len({c['primary_genre'] for c in pick})}   "
          f"{sum(c['ai_trace'] in (True, 'true') for c in pick)} with an AI trace / "
          f"{sum(c['ai_trace'] not in (True, 'true') for c in pick)} without "
          f"(all {len(pick)} no_direct_signal under the registered rule)"
          if any("ai_trace" in c for c in pick) else
          f"predictions: {sum(c['predicts'] == 'direct' for c in pick)} direct / "
          f"{sum(c['predicts'] == 'not_direct' for c in pick)} not direct")
    if attempt == 0:
        print(f"  CONSTRAINTS NOT MET in {MAX_ATTEMPTS} draws: the sample cannot give "
              f"{MIN_CATEGORIES} categories and both centrality types. Report this.")
    else:
        print(f"  constraints met on draw {attempt}; {len(reserve)} in reserve")
    print("  Next: make capture-batch")
    return 0


# =============================================================================
# Report
# =============================================================================

OBSERVED = {"tier1_confirmed_direct": "direct", "tier2_inferred_relay": "not_direct",
            "clean_negative": "not_direct"}


def agreement(rows: list[dict[str, str]], tiers: dict[str, str],
              static_only_predicts: list[str]) -> dict[str, Any]:
    """Agreement, PPV, NPV and the reweighted estimate. Tier 3 is excluded and counted."""
    resolved = [(r, OBSERVED[tiers[r["app_id"]]]) for r in rows
                if tiers.get(r["app_id"]) in OBSERVED]
    unresolved = [r["app_id"] for r in rows if tiers.get(r["app_id"]) == "tier3_unresolved"]

    def rate(pairs):
        k = sum(1 for r, obs in pairs if r["predicts"] == obs)
        lo, hi = wilson(k, len(pairs)) if pairs else (None, None)
        return {"k": k, "n": len(pairs), "rate": k / len(pairs) if pairs else None,
                "ci95": [lo, hi]}

    ppv = rate([p for p in resolved if p[0]["predicts"] == "direct"])
    npv = rate([p for p in resolved if p[0]["predicts"] == "not_direct"])
    w = (sum(1 for x in static_only_predicts if x == "direct") / len(static_only_predicts)
         if static_only_predicts else None)
    reweighted = (w * ppv["rate"] + (1 - w) * npv["rate"]
                  if w is not None and ppv["rate"] is not None and npv["rate"] is not None
                  else None)
    overall = rate(resolved)
    return {"n_subset": len(rows), "n_resolved": overall["n"], "n_agree": overall["k"],
            "agreement": overall["rate"], "ci95": overall["ci95"], "ppv": ppv, "npv": npv,
            "static_only_share_direct": w, "reweighted_agreement": reweighted,
            "unresolved": unresolved}


def i4_check(rows: list[dict[str, str]], sessions: dict[str, dict[str, str]]) -> dict[str, Any]:
    """How often the page-level I4 judgment was wrong, from the device."""
    seen = [sessions[r["app_id"]].get("ai_usable_unpaid_on_device", "")
            for r in rows if r["app_id"] in sessions]
    seen = [x for x in seen if x in ("true", "false")]
    wrong = sum(1 for x in seen if x == "false")
    lo, hi = wilson(wrong, len(seen)) if seen else (None, None)
    return {"n": len(seen), "n_wrong": wrong, "ci95": [lo, hi]}


def run_report() -> int:
    from .session import read_summary

    subset = [r for r in read_csv(subset_csv()) if r["role"] == "subset"]
    if not subset:
        print("No ground-truth subset. Run: make groundtruth-select")
        return 1
    sessions = {s["app_id"]: s for s in read_csv(paths.SESSION_LOG_CSV)}
    # a session whose AI feature couldn't be reached observed nothing
    tiers = {r["app_id"]: (read_summary(r["app_id"]) or {}).get("tier", "")
             for r in subset if r["app_id"] in sessions
             and sessions[r["app_id"]].get("testable") != "false"}
    if not tiers:
        print("No device sessions for the subset yet. Run: make capture-batch")
        return 1
    in_subset = {r["app_id"] for r in subset}
    others = [r for r in read_csv(paths.STATIC_SCAN_CSV)
              if r["app_id"] not in in_subset and r["static_prediction"] != "unavailable"]
    registered = [dict(r, predicts=predicts(r["static_prediction"])) for r in subset]
    res = agreement(registered, tiers, [predicts(r["static_prediction"]) for r in others])
    res["exploratory_trace"] = agreement(
        subset, tiers, ["direct" if r.get("ai_trace") == "true" else predicts(r["static_prediction"])
                        for r in others])
    ever = [r for r in read_csv(subset_csv()) if r["role"] in ("subset", "substituted")]
    res["i4_page_judgment"] = i4_check(ever, sessions)
    res["n_sessions"] = len(tiers)
    res["computed_at"] = utc_now_iso()
    atomic_write_json(paths.AGREEMENT_JSON, res)

    exp = {e["id"]: e for e in yaml.safe_load(paths.EXPECTATIONS_YAML.read_text())["expectations"]}
    floor = exp["static_agreement"]["surprise_below"]
    print(f"Static vs observed — {res['n_sessions']} of {len(subset)} sessions, "
          f"{res['n_resolved']} resolved, {len(res['unresolved'])} Tier 3 excluded")
    print("=" * 72)
    for name in ("ppv", "npv"):
        x = res[name]
        if x["n"]:
            print(f"  {name.upper()}  {x['k']}/{x['n']} = {x['rate']:.0%}  "
                  f"(Wilson 95% {x['ci95'][0]:.0%}–{x['ci95'][1]:.0%})")
    if res["agreement"] is not None:
        print(f"  agreement  {res['n_agree']}/{res['n_resolved']} = {res['agreement']:.0%}  "
              f"(Wilson 95% {res['ci95'][0]:.0%}–{res['ci95'][1]:.0%})")
    t = res["exploratory_trace"]
    if t["n_resolved"]:
        print("  exploratory trace rule (post hoc, protocol/expectations.md §6):")
        for name in ("ppv", "npv"):
            x = t[name]
            if x["n"]:
                print(f"    {name.upper()}  {x['k']}/{x['n']} = {x['rate']:.0%}  "
                      f"(Wilson 95% {x['ci95'][0]:.0%}–{x['ci95'][1]:.0%})")
    if res["reweighted_agreement"] is not None:
        print(f"  reweighted to the static-only apps "
              f"({res['static_only_share_direct']:.0%} predicted direct): "
              f"{res['reweighted_agreement']:.0%}")
    i4 = res["i4_page_judgment"]
    if i4["n"]:
        print(f"  I4 from the page was wrong on the device: {i4['n_wrong']}/{i4['n']}")
    print("=" * 72)
    if res["agreement"] is not None and res["agreement"] < floor:
        print("  THE STATIC METHOD IS NOT A RELIABLE PROXY FOR OBSERVED BEHAVIOUR HERE.")
        print(f"  Agreement is under the pre-registered {floor:.0%} surprise floor. Report the")
        print("  static findings on the other apps as limited by this, and report the limit")
        print("  itself: it is a finding about the limits of static auditing.")
    elif res["agreement"] is not None and res["ci95"][0] < floor:
        print(f"  The interval reaches below {floor:.0%}: at this n, agreement that poor")
        print("  cannot be ruled out. Say so wherever the static findings are used.")
    print(f"  written to {rel(paths.AGREEMENT_JSON)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.groundtruth")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select")
    s.add_argument("--seed", type=int, default=DEFAULT_SEED)
    sub.add_parser("report")
    a = ap.parse_args(argv)
    return run_select(a.seed) if a.cmd == "select" else run_report()


if __name__ == "__main__":
    raise SystemExit(main())
