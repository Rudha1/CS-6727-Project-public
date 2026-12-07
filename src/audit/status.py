"""One screen: how far each pipeline stage has got.

Every count is read from the data files, the same ones the report uses, so a
progress report can quote this directly.
"""

from __future__ import annotations

import argparse

from . import paths
from .frame import _is_complete
from .rejected import audit_csv, worksheet_path
from .sample import N_SAMPLE
from .session import DONE, PARTIAL, load_sessions, session_status
from .util import read_csv


def stages() -> list[tuple[str, str, str]]:
    screening = read_csv(paths.SCREENING_CSV)
    sub = [r for r in screening if r.get("screening_subsample") == "true"]
    ws = read_csv(paths.PRIVATE / "screening_worksheet.csv")
    rej = read_csv(audit_csv())
    rej_ws = read_csv(worksheet_path())
    sample = read_csv(paths.SAMPLE_CSV)
    ids = [r["app_id"] for r in sample]
    n = len(ids) or "—"
    sessions = load_sessions()
    status = {a: session_status(a, sessions)[0] for a in ids}

    meta = {r["app_id"]: r for r in read_csv(paths.LABEL_META_CSV)}
    labelled = sum(1 for a in ids if meta.get(a, {}).get("label_retrieved") == "true"
                   or meta.get(a, {}).get("label_absent") == "true")
    static = {r["app_id"]: r for r in read_csv(paths.STATIC_SCAN_CSV)}
    scanned = sum(1 for a in ids if static.get(a, {}).get("ipa_present") == "true")
    codes = {r["app_id"] for r in read_csv(paths.CODES_CSV)}

    from .pilot import PILOT_N, select_pilot
    pilot = [p.app_id for p in select_pilot(sample)] if sample else []

    filled = sum(1 for r in ws if _is_complete(r))
    rej_filled = sum(1 for r in rej_ws if _is_complete(r))
    return [
        ("Frame enumerated", str(len(screening)),
         f"{sum(r.get('auto_screen_pass') == 'true' for r in screening)} pass auto-screen"),
        ("Screening worksheet filled", f"{filled}/{len(ws) or '—'}",
         "private/screening_worksheet.csv"),
        ("Screening imported", f"{sum(_is_complete(r) for r in sub)}/{len(sub) or '—'}",
         f"{sum(r.get('confirm_include') == 'true' for r in sub)} confirmed eligible"),
        ("Rejected audit", f"{sum(_is_complete(r) for r in rej)}/{len(rej) or '—'}",
         f"worksheet {rej_filled}/{len(rej_ws)} filled" if rej_ws else "not drawn"),
        ("Sample drawn", f"{len(ids)}/{N_SAMPLE}",
         f"{len(read_csv(paths.RESERVE_CSV))} reserve"),
        ("Centrality tagged", f"{sum(bool(r.get('ai_centrality')) for r in sample)}/{n}", ""),
        ("Privacy labels", f"{labelled}/{n}", ""),
        ("Pilot sessions", f"{sum(status.get(a) == DONE for a in pilot)}/{PILOT_N}", ""),
        ("Sessions", f"{sum(s == DONE for s in status.values())}/{n}",
         f"{sum(s == PARTIAL for s in status.values())} partial"),
        ("Static scans", f"{scanned}/{n}", ""),
        ("Coded", f"{len(codes & set(ids))}/{n}", ""),
        ("Recode agreement", "done" if (paths.CODING_DIR / "recode_agreement.json").exists()
         else "—", ""),
    ]


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(prog="python -m audit.status").parse_args(argv)
    print("Pipeline status")
    print("=" * 72)
    for name, count, note in stages():
        print(f"  {name:<28} {count:>9}   {note}")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
