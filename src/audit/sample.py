"""Draw 40 apps plus 15 reserve, stratified.

Strata are category x dev_scale x processing_claim. 40 splits across categories
by frame share, then across the cells inside each category, then apps are drawn
from each cell.

Each stratum gets its own RNG stream derived from the seed, so adding apps to
one category can't reshuffle another.
"""

from __future__ import annotations

import argparse
import hashlib
from dataclasses import dataclass
from typing import Any

import numpy as np

from . import paths
from .allocate import allocate
from .frame import CONFIRM_COLS, INCLUSION_CONFIRM_COLS
from .schemas import COLUMNS, N_RESERVE, N_SAMPLE
from .util import atomic_write_text, read_csv, rel, utc_now_iso, write_csv

DEFAULT_SEED = 20260915


@dataclass(frozen=True)
class Candidate:
    frame_id: str
    category: str
    dev_scale: str
    processing_claim: str
    user_rating_count: int
    content_advisory_rating: str
    coppa_candidate: bool
    ai_centrality: str
    # who decided it: the justification and quote live in the private screening record
    centrality_source: str = ""

    @property
    def stratum(self) -> str:
        return f"{self.category}|{self.dev_scale}|{self.processing_claim}"


def _truthy(v: Any) -> bool:
    return str(v or "").strip().lower() == "true"


def load_candidates() -> list[Candidate]:
    """Rows confirmed eligible during screening.

    That's the four inclusion criteria plus confirm_include.
    confirm_on_device_claim is deliberately not required to be true - it's a
    stratification variable, and an app making no such claim belongs in the
    cloud_or_unstated stratum rather than out of the study. It does still have to
    be filled in, which check_screening enforces.
    """
    out: list[Candidate] = []
    for r in read_csv(paths.SCREENING_CSV):
        if not all(_truthy(r.get(c)) for c in INCLUSION_CONFIRM_COLS):
            continue
        if not _truthy(r.get("confirm_include")):
            continue
        try:
            urc = int(float(r.get("user_rating_count") or 0))
        except ValueError:
            urc = 0
        out.append(Candidate(
            frame_id=r["frame_id"],
            category=r.get("primary_genre", ""),
            dev_scale=(r.get("dev_scale") or "small").strip(),
            processing_claim=("on_device" if _truthy(r.get("confirm_on_device_claim"))
                              else "cloud_or_unstated"),
            user_rating_count=urc,
            content_advisory_rating=r.get("content_advisory_rating", ""),
            coppa_candidate=_truthy(r.get("kids_or_young_rating")),
            ai_centrality=(r.get("ai_centrality") or "").strip(),
            centrality_source=(r.get("decision_source") or "").strip(),
        ))
    return sorted(out, key=lambda c: c.frame_id)


def _child_rng(seed: int, label: str) -> np.random.Generator:
    """A generator derived from the seed and a stratum name.

    Per-stratum streams mean adding an app to Utilities can't perturb the apps
    drawn for Education - worth having when the frame gets rebuilt and one category
    grows.
    """
    h = hashlib.sha256(f"{seed}|{label}".encode()).digest()[:8]
    return np.random.default_rng(int.from_bytes(h, "big") ^ seed)


def draw(candidates: list[Candidate], seed: int = DEFAULT_SEED,
         n_sample: int = N_SAMPLE, n_reserve: int = N_RESERVE,
         ) -> tuple[list[Candidate], list[Candidate], list[dict[str, Any]]]:
    by_cat: dict[str, list[Candidate]] = {}
    for c in candidates:
        by_cat.setdefault(c.category, []).append(c)

    cat_weights = {k: float(len(v)) for k, v in by_cat.items()}
    cat_cap = {k: len(v) for k, v in by_cat.items()}
    cat_alloc = allocate(cat_weights, n_sample, cat_cap, min_each=1)

    sample: list[Candidate] = []
    remainder: dict[str, list[Candidate]] = {}
    strata_rows: list[dict[str, Any]] = []
    total_frame = len(candidates)

    for cat in sorted(by_cat):
        pool = sorted(by_cat[cat], key=lambda c: c.frame_id)
        cells: dict[str, list[Candidate]] = {}
        for c in pool:
            cells.setdefault(c.stratum, []).append(c)

        cell_w = {k: float(len(v)) for k, v in cells.items()}
        cell_cap = {k: len(v) for k, v in cells.items()}
        cell_alloc = allocate(cell_w, cat_alloc.get(cat, 0), cell_cap)

        left_over: list[Candidate] = []
        for stratum in sorted(cells):
            members = sorted(cells[stratum], key=lambda c: c.frame_id)
            k = cell_alloc.get(stratum, 0)
            rng = _child_rng(seed, stratum)
            idx = rng.permutation(len(members))
            chosen = [members[i] for i in sorted(idx[:k])]
            rest = [members[i] for i in sorted(idx[k:])]
            sample.extend(chosen)
            left_over.extend(rest)

            strata_rows.append({
                "stratum": stratum,
                "primary_genre": cat,
                "dev_scale": stratum.split("|")[1],
                "processing_claim": stratum.split("|")[2],
                "frame_n": len(members),
                "frame_share": round(len(members) / total_frame, 6) if total_frame else 0,
                "allocated_n": k,
                "sample_n": len(chosen),
                "reserve_n": 0,
            })
        remainder[cat] = sorted(left_over, key=lambda c: c.frame_id)

    # --- reserve: same logic over what is left -------------------------------
    res_w = {k: float(len(v)) for k, v in remainder.items() if v}
    res_cap = {k: len(v) for k, v in remainder.items() if v}
    res_alloc = allocate(res_w, n_reserve, res_cap) if res_w else {}

    reserve: list[Candidate] = []
    for cat in sorted(res_alloc):
        pool = remainder[cat]
        k = res_alloc[cat]
        rng = _child_rng(seed, f"reserve|{cat}")
        idx = rng.permutation(len(pool))
        reserve.extend(pool[i] for i in sorted(idx[:k]))

    picked = {c.frame_id for c in reserve}
    for row in strata_rows:
        row["reserve_n"] = sum(
            1 for c in reserve if c.stratum == row["stratum"] and c.frame_id in picked
        )

    sample.sort(key=lambda c: (c.category, c.frame_id))
    reserve.sort(key=lambda c: (c.category, c.frame_id))
    return sample, reserve, strata_rows


def _centrality_note(c: Candidate) -> str:
    """Where the centrality call came from. The quote stays private: it can name the app."""
    return f"screening ({c.centrality_source}); quote in private record" if c.centrality_source else ""


def run_draw(seed: int = DEFAULT_SEED) -> int:
    paths.ensure_dirs()
    candidates = load_candidates()
    if not candidates:
        print("No confirmed candidates in data/frame/screening.csv.")
        print("Every confirm_* column must be 'true'. Run: make screening-check")
        return 1

    if len(candidates) < N_SAMPLE + N_RESERVE:
        print(f"Only {len(candidates)} confirmed apps; need at least "
              f"{N_SAMPLE + N_RESERVE} to draw {N_SAMPLE} + {N_RESERVE}.")
        return 1

    sample, reserve, strata_rows = draw(candidates, seed=seed)

    sample_rows = [{
        "app_id": f"APP-{i:02d}", "frame_id": c.frame_id, "primary_genre": c.category,
        "dev_scale": c.dev_scale, "processing_claim": c.processing_claim,
        "stratum": c.stratum, "user_rating_count": c.user_rating_count,
        "content_advisory_rating": c.content_advisory_rating,
        "coppa_candidate": c.coppa_candidate, "ai_centrality": c.ai_centrality,
        "ai_centrality_justification": _centrality_note(c), "draw_order": i,
    } for i, c in enumerate(sample, start=1)]

    cat_rank: dict[str, int] = {}
    reserve_rows = []
    for i, c in enumerate(reserve, start=1):
        cat_rank[c.category] = cat_rank.get(c.category, 0) + 1
        reserve_rows.append({
            "reserve_id": f"RES-{i:02d}", "frame_id": c.frame_id,
            "primary_genre": c.category, "dev_scale": c.dev_scale,
            "processing_claim": c.processing_claim, "stratum": c.stratum,
            "user_rating_count": c.user_rating_count,
            "content_advisory_rating": c.content_advisory_rating,
            "coppa_candidate": c.coppa_candidate, "ai_centrality": c.ai_centrality,
            "ai_centrality_justification": _centrality_note(c),
            "category_rank": cat_rank[c.category],
        })

    write_csv(paths.SAMPLE_CSV, sample_rows, COLUMNS["sample"], sort_key=lambda r: r["app_id"])
    write_csv(paths.RESERVE_CSV, reserve_rows, COLUMNS["reserve"], sort_key=lambda r: r["reserve_id"])
    write_csv(paths.STRATA_CSV, strata_rows, COLUMNS["strata"], sort_key=lambda r: r["stratum"])
    if not paths.SUBSTITUTIONS_CSV.exists():
        write_csv(paths.SUBSTITUTIONS_CSV, [], COLUMNS["substitutions"])
    atomic_write_text(paths.SEED_TXT, f"{seed}\n")

    print(f"Stratified draw — seed {seed}")
    print("=" * 72)
    print(f"  confirmed frame: {len(candidates)}")
    print(f"  sample:          {len(sample_rows)}  (APP-01..APP-{len(sample_rows):02d})")
    print(f"  reserve:         {len(reserve_rows)}  (RES-01..RES-{len(reserve_rows):02d})")
    print()
    print(f"  {'category':<20} {'frame':>6} {'sample':>7} {'reserve':>8}")
    cats = sorted({c.category for c in candidates})
    for cat in cats:
        fn = sum(1 for c in candidates if c.category == cat)
        sn = sum(1 for c in sample if c.category == cat)
        rn = sum(1 for c in reserve if c.category == cat)
        print(f"  {cat:<20} {fn:>6} {sn:>7} {rn:>8}")
    print()
    print(f"  seed written to {rel(paths.SEED_TXT)}")
    print("  NEXT: make labels")
    return 0


# =============================================================================
# Substitution
# =============================================================================

def substitute(app_id: str, reason: str, notes: str = "") -> int:
    """Replace an untestable app with the next eligible reserve.

    Same category first, same dev-scale stratum where one's available. Whether both
    held is recorded rather than assumed, since a substitution that changes the
    stratum changes the design.

    Pinning is not a substitution reason - a pinned app is a result, and replacing
    it would select the sample toward interceptable apps.
    """
    if not app_id or not reason:
        print("Usage: make substitute APP=APP-07 REASON=\"could not create an account\"")
        return 2

    sample = read_csv(paths.SAMPLE_CSV)
    reserve = read_csv(paths.RESERVE_CSV)
    subs = read_csv(paths.SUBSTITUTIONS_CSV)
    if not sample:
        print("No sample.csv. Run: make sample")
        return 1

    low = reason.lower()
    if any(w in low for w in ("pinning", "pinned", "tier 3", "tier3", "tls fail")):
        print("REFUSED: pinning is a Tier 3 finding, not a substitution reason.")
        print("Replacing pinned apps would bias the sample toward interceptable apps")
        print("and inflate the headline compliance rate by construction.")
        print("See protocol/inclusion_criteria.md section 7.")
        return 2

    target = next((r for r in sample if r["app_id"] == app_id), None)
    if target is None:
        print(f"{app_id} is not in the sample.")
        return 1

    used = {s["replacement_reserve_id"] for s in subs}
    avail = [r for r in reserve if r["reserve_id"] not in used]
    same_cat = [r for r in avail if r["primary_genre"] == target["primary_genre"]]
    pick = next((r for r in same_cat if r["dev_scale"] == target["dev_scale"]), None)
    same_scale = pick is not None
    if pick is None:
        pick = same_cat[0] if same_cat else None
    if pick is None:
        print(f"No reserve left in category {target['primary_genre']!r}.")
        print("Record this as a realised-n shortfall in the methods section rather")
        print("than substituting across categories, which would break the design.")
        return 1

    subs.append({
        "substituted_at": utc_now_iso(),
        "removed_app_id": app_id, "removed_frame_id": target["frame_id"],
        "replacement_reserve_id": pick["reserve_id"],
        "replacement_frame_id": pick["frame_id"],
        "same_category": True, "same_dev_scale": same_scale,
        "reason": reason, "notes": notes,
    })
    write_csv(paths.SUBSTITUTIONS_CSV, subs, COLUMNS["substitutions"],
              sort_key=lambda r: (r["substituted_at"], r["removed_app_id"]))

    for r in sample:
        if r["app_id"] == app_id:
            r.update({
                "frame_id": pick["frame_id"], "primary_genre": pick["primary_genre"],
                "dev_scale": pick["dev_scale"], "processing_claim": pick["processing_claim"],
                "stratum": pick["stratum"], "user_rating_count": pick["user_rating_count"],
                "content_advisory_rating": pick["content_advisory_rating"],
                "coppa_candidate": pick["coppa_candidate"],
                "ai_centrality": pick["ai_centrality"],
                "ai_centrality_justification": pick.get("ai_centrality_justification", ""),
            })
    write_csv(paths.SAMPLE_CSV, sample, COLUMNS["sample"], sort_key=lambda r: r["app_id"])

    print(f"{app_id}: {target['frame_id']} -> {pick['frame_id']} (from {pick['reserve_id']})")
    print(f"  category preserved:   yes ({pick['primary_genre']})")
    print(f"  dev_scale preserved:  {'yes' if same_scale else 'NO — stratum changed, note this in methods'}")
    print(f"  reason: {reason}")
    print(f"  logged to {rel(paths.SUBSTITUTIONS_CSV)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.sample")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draw", help=f"draw {N_SAMPLE} + {N_RESERVE} reserve")
    d.add_argument("--seed", type=int, default=DEFAULT_SEED)
    s = sub.add_parser("substitute", help="replace an untestable app from the reserve")
    s.add_argument("--app", required=True)
    s.add_argument("--reason", required=True)
    s.add_argument("--notes", default="")
    a = ap.parse_args(argv)

    if a.cmd == "draw":
        return run_draw(seed=a.seed)
    return substitute(a.app, a.reason, a.notes)


if __name__ == "__main__":
    raise SystemExit(main())
