"""Compare a 60-app and a 40-app final sample from the actual frame.

Cell sizes come from running the real sampler's allocation over the pool. Until
screening is complete that pool is the hand-screening subsample with the
keyword on-device flag standing in for the confirmed processing claim, and the
output says so. It does not recommend an option.
"""

from __future__ import annotations

import argparse
import math

from . import paths
from .frame import _is_complete
from .pilot import TIME_BUDGET_MINUTES, margin_of_error
from .sample import Candidate, draw, load_candidates
from .util import atomic_write_text, read_csv, rel, utc_now_iso

OPTIONS = (60, 40)
DEFAULT_SCREEN_MINUTES = 5.0


def reserve_for(n: int) -> int:
    return round(n / 4)


def projected_pool(rows: list[dict[str, str]]) -> list[Candidate]:
    return sorted((Candidate(
        frame_id=r["frame_id"], category=r["primary_genre"],
        dev_scale=r.get("dev_scale") or "small",
        processing_claim=("on_device" if r.get("on_device_claim_candidate") == "true"
                          else "cloud_or_unstated"),
        user_rating_count=0, content_advisory_rating="",
        coppa_candidate=False, ai_centrality="",
    ) for r in rows if r.get("screening_subsample") == "true"), key=lambda c: c.frame_id)


def observed_eligibility(rows: list[dict[str, str]]) -> tuple[float | None, int]:
    done = [r for r in rows if r.get("screening_subsample") == "true" and _is_complete(r)]
    if not done:
        return None, 0
    return sum(r["confirm_include"] == "true" for r in done) / len(done), len(done)


def build(screen_minutes: float = DEFAULT_SCREEN_MINUTES,
          session_minutes: float = TIME_BUDGET_MINUTES,
          eligibility: float | None = None) -> str:
    rows = read_csv(paths.SCREENING_CSV)
    subsample = [r for r in rows if r.get("screening_subsample") == "true"]
    n_auto = sum(r.get("auto_screen_pass") == "true" for r in rows)
    obs_rate, n_obs = observed_eligibility(rows)

    if subsample and all(_is_complete(r) for r in subsample):
        pool, pool_note = load_candidates(), "confirmed-eligible apps from screening"
    else:
        pool = projected_pool(rows)
        pool_note = ("the 300-app screening subsample, with the keyword on-device flag "
                     "standing in for the confirmed claim (projection; re-run after "
                     "`make screening-check` passes)")

    if eligibility is not None:
        rate, rate_note = eligibility, f"{eligibility:.0%} (set with ELIGIBILITY)"
    elif obs_rate is not None:
        rate, rate_note = obs_rate, f"{obs_rate:.0%} (observed over {n_obs} screened rows)"
    else:
        rate, rate_note = None, "unknown — no rows screened yet; pass ELIGIBILITY=<0-1>"

    strata: dict[int, dict[str, int]] = {}
    for n in OPTIONS:
        _, _, srows = draw(pool, n_sample=n, n_reserve=reserve_for(n))
        strata[n] = {r["stratum"]: r["allocated_n"] for r in srows}

    L = ["# Scope options: 60 vs 40 apps", "",
         f"Generated `{utc_now_iso()}` by `make scope-options` from "
         f"`{rel(paths.SCREENING_CSV)}`.", "",
         f"- Allocation pool: {pool_note}, {len(pool)} apps.",
         f"- Apps passing auto-screen: {n_auto}.",
         f"- Eligibility rate among hand-screened apps: {rate_note}.",
         f"- Hand-screening time per app: {screen_minutes:g} min (SCREEN_MIN).",
         f"- Device session time per app: {session_minutes:g} min (SESSION_MIN).", "",
         "| | n = 60 | n = 40 |", "|---|---:|---:|"]

    def row(label: str, f) -> None:
        L.append(f"| {label} | {f(60)} | {f(40)} |")

    row("Reserve", lambda n: reserve_for(n))
    if rate:
        need = {n: math.ceil((n + reserve_for(n)) / rate) for n in OPTIONS}
        row("Apps to hand-screen", lambda n: need[n])
        row("Screening hours", lambda n: f"{need[n] * screen_minutes / 60:.1f}")
    else:
        row("Apps to hand-screen", lambda n: "needs eligibility rate")
    row("Session hours", lambda n: f"{n * session_minutes / 60:.1f}")
    row("Worst-case 95% MOE", lambda n: f"±{margin_of_error(n):.1%}")
    if rate:
        pop = round(n_auto * rate)
        row(f"… with FPC (N ≈ {pop})",
            lambda n: f"±{margin_of_error(n, population=pop):.1%}")
    row("Strata with < 2 apps", lambda n: sum(1 for v in strata[n].values() if v < 2))
    L.append("")
    if rate and max(need.values()) > len(subsample):
        L += [f"> Needs more eligible apps than the {len(subsample)}-app subsample is "
              "expected to yield; the subsample would have to grow.", ""]

    L += ["## Per-stratum cell sizes", "",
          "| Stratum | Pool | n = 60 | n = 40 |", "|---|---:|---:|---:|"]
    pool_n: dict[str, int] = {}
    for c in pool:
        pool_n[c.stratum] = pool_n.get(c.stratum, 0) + 1
    for s in sorted(pool_n):
        flag = " ⚠" if strata[40].get(s, 0) < 2 else ""
        L.append(f"| {s.replace('|', ' · ')} | {pool_n[s]} | {strata[60].get(s, 0)} "
                 f"| {strata[40].get(s, 0)}{flag} |")
    L.append("")
    thin = [s for s in sorted(pool_n) if strata[40].get(s, 0) < 2]
    L.append(f"**Below 2 apps at n = 40** ({len(thin)}): "
             + (", ".join(s.replace("|", " · ") for s in thin) if thin else "none") + ".")
    L.append("")
    L.append("MOE is the worst case (p = 0.5) for the overall compliance rate among "
             "resolved apps; Tier 3 apps reduce the effective n further.")
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.scope")
    ap.add_argument("--screen-minutes", type=float, default=DEFAULT_SCREEN_MINUTES)
    ap.add_argument("--session-minutes", type=float, default=TIME_BUDGET_MINUTES)
    ap.add_argument("--eligibility", type=float, default=None)
    a = ap.parse_args(argv)
    if not paths.SCREENING_CSV.exists():
        print(f"No screening file at {rel(paths.SCREENING_CSV)}. Run: make frame")
        return 1
    text = build(a.screen_minutes, a.session_minutes, a.eligibility)
    out = paths.OUTPUTS / "scope_options.md"
    atomic_write_text(out, text)
    print(text)
    print(f"written to {rel(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
