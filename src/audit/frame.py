"""Build the sampling frame from Apple's public endpoints.

Enumerates candidates, dedupes on trackId, filters to the seven categories,
applies keyword screening, and writes a pseudonymous sheet for manual
confirmation. App names stay in private/.

Search runs in rounds and stops once the target is met. Everything is cached,
so a re-run makes no requests and produces identical bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from fractions import Fraction
from functools import lru_cache
from dataclasses import dataclass, field
from typing import Any

import yaml

from . import paths
from .allocate import allocate
from .itunes import CHART_OBSERVED_CAP, ITunesClient
from .schemas import COLUMNS, N_RESERVE, N_SAMPLE, dev_scale_of
from .util import atomic_write_json, read_csv, utc_now_iso, write_csv

TARGET_PASSING = 250

# The subsample must yield the sample plus its reserve. MIN_YIELD is the lowest
# share of screened apps passing every criterion that still gets there; Gao et
# al. saw 41%. A Fraction, because 55 / 0.275 in floating point is 199.999...
MIN_YIELD = Fraction("0.275")
SCREEN_N = math.ceil((N_SAMPLE + N_RESERVE) / MIN_YIELD)
# Re-drawn 2026-10-20 at the new size with a new seed. The 300-app draw used
# 20260915; truncating it would not have been a fresh stratified sample.
SCREEN_SEED = 20261020


# =============================================================================
# Keyword screening
# =============================================================================

@lru_cache(maxsize=4096)
def _kw_pattern(kw: str) -> re.Pattern[str]:
    """Compile a keyword to a word-boundary regex.

    Plain substring matching is wrong for short tokens - "ai" shows up inside
    "Thai", "aid", "air" and "aim", which pulled about a thousand non-AI apps into
    the pool on an earlier run. Boundaries only get added where the adjacent
    character is alphanumeric, so keywords ending in punctuation still match.
    A trailing * allows any word ending instead of the closing boundary.
    """
    stem = kw.endswith("*")
    core = kw[:-1] if stem else kw
    pat = re.escape(core)
    if core[:1].isalnum():
        pat = r"\b" + pat
    if stem:
        pat = pat + r"\w*"
    elif core[-1:].isalnum():
        pat = pat + r"\b"
    return re.compile(pat, re.IGNORECASE)


def match_keywords(text: str, keywords: list[str]) -> list[str]:
    """Case-insensitive word-boundary matches, de-duplicated, in config order.

    Returns the matched keywords themselves so a confirmation can be audited:
    a flag without its evidence is not reviewable.
    """
    hay = text or ""
    return [kw for kw in dict.fromkeys(keywords) if _kw_pattern(kw).search(hay)]


@dataclass
class Flags:
    is_free: bool
    has_english: bool
    ai_feature_candidate: bool
    ai_feature_matches: list[str]
    on_device_claim_candidate: bool
    on_device_matches: list[str]
    ambiguous_processing_claim: bool
    ambiguous_matches: list[str]
    subscription_gated_candidate: bool
    subscription_matches: list[str]
    provider_mention_candidate: bool
    provider_matches: list[str]
    kids_or_young_rating: bool

    @property
    def auto_screen_pass(self) -> bool:
        """Deliberately permissive.

        Gates on the three things metadata can settle - free, English, plausibly AI -
        and leaves I4 (an AI feature usable without paying) entirely to hands-on
        checking, since no listing field answers it. A subscription mention gets
        recorded, never used to exclude.
        """
        return self.is_free and self.has_english and self.ai_feature_candidate


def compute_flags(rec: dict[str, Any], kw: dict[str, list[str]]) -> Flags:
    text = " ".join(str(rec.get(f) or "") for f in ("trackName", "description", "subtitle"))
    langs = {str(x).upper() for x in (rec.get("languageCodesISO2A") or [])}
    price = rec.get("price")
    formatted = str(rec.get("formattedPrice") or "").strip().lower()

    ai = match_keywords(text, kw["ai_feature_keywords"])
    od = match_keywords(text, kw["on_device_claim_keywords"])
    amb = match_keywords(text, kw["ambiguous_processing_keywords"])
    sub = match_keywords(text, kw["subscription_keywords"])
    prov = match_keywords(text, kw["provider_mention_keywords"])

    return Flags(
        is_free=(price == 0 or price == 0.0) and formatted in {"free", "", "$0.00"},
        has_english=bool(langs & set(kw["english_language_codes"])),
        ai_feature_candidate=bool(ai), ai_feature_matches=ai,
        on_device_claim_candidate=bool(od), on_device_matches=od,
        ambiguous_processing_claim=bool(amb), ambiguous_matches=amb,
        subscription_gated_candidate=bool(sub), subscription_matches=sub,
        provider_mention_candidate=bool(prov), provider_matches=prov,
        kids_or_young_rating=str(rec.get("contentAdvisoryRating") or "") in kw["young_content_ratings"],
    )



def draw_screening_subsample(rows: list[dict[str, Any]], n: int, seed: int) -> set[str]:
    """Stratified subsample of the auto-passing pool, for hand screening.

    Keyword enumeration returns far more real candidates than one person can
    exercise - this run gave ~1,750. Gao et al. hit the same wall at 5,619 and drew
    a stratified sample before validating; same idea here.

    Stratified on category x dev_scale only. The processing-location claim is left
    out on purpose: it's an unconfirmed keyword flag at this stage, and stratifying
    on it would bake its error into the design.
    """
    import numpy as np

    pool = sorted((r for r in rows if r["auto_screen_pass"]), key=lambda r: r["frame_id"])
    if len(pool) <= n:
        return {r["frame_id"] for r in pool}

    cells: dict[str, list[dict[str, Any]]] = {}
    for r in pool:
        cells.setdefault(f"{r['primary_genre']}|{r['dev_scale']}", []).append(r)

    weights = {k: float(len(v)) for k, v in cells.items()}
    cap = {k: len(v) for k, v in cells.items()}
    alloc = allocate(weights, n, cap, min_each=1)

    picked: set[str] = set()
    for stratum in sorted(cells):
        members = sorted(cells[stratum], key=lambda r: r["frame_id"])
        k = alloc.get(stratum, 0)
        h = hashlib.sha256(f"{seed}|screen|{stratum}".encode()).digest()[:8]
        rng = np.random.default_rng(int.from_bytes(h, "big") ^ seed)
        idx = rng.permutation(len(members))
        picked.update(members[i]["frame_id"] for i in sorted(idx[:k]))
    return picked


# =============================================================================
# Enumeration
# =============================================================================

@dataclass
class QueryRecord:
    stage: str
    query: str
    url: str
    status: int
    n_results: int
    fetched_at: str
    from_cache: bool


@dataclass
class EnumerationLog:
    queries: list[QueryRecord] = field(default_factory=list)
    stages: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def q(self, **kw: Any) -> None:
        self.queries.append(QueryRecord(**kw))

    def note(self, s: str) -> None:
        self.notes.append(s)


def load_configs() -> tuple[dict, dict]:
    cats = yaml.safe_load(paths.CATEGORIES_YAML.read_text())
    kw = yaml.safe_load(paths.KEYWORDS_YAML.read_text())
    return cats, kw


def enumerate_apps(client: ITunesClient, cats: dict, kw: dict, log: EnumerationLog,
                   target: int = TARGET_PASSING) -> dict[int, dict[str, Any]]:
    """Collect raw records by trackId. Later sources never overwrite earlier ones."""
    records: dict[int, dict[str, Any]] = {}
    sources: dict[int, list[str]] = {}

    def absorb(rows: list[dict[str, Any]], source: str, fetched_at: str = "") -> int:
        added = 0
        for r in rows:
            tid = r.get("trackId")
            if not tid:
                continue
            tid = int(tid)
            if tid not in records:
                # stamp with the cached fetch time, not the clock, or the frame
                # stops being reproducible
                r["_collected_at"] = fetched_at
                records[tid] = r
                added += 1
            sources.setdefault(tid, [])
            if source not in sources[tid]:
                sources[tid].append(source)
        return added

    # --- charts: the legacy per-genre feed -----------------------------------
    chart_ids: list[int] = []
    chart_source: dict[int, str] = {}
    for c in cats["categories"]:
        rows, r = client.chart(c["genre_id"], limit=cats["chart"]["legacy_limit"])
        log.q(stage="chart", query=f"genre={c['genre_id']} ({c['name']})", url=r.url,
              status=r.status, n_results=len(rows), fetched_at=r.fetched_at,
              from_cache=r.from_cache)
        for row in rows:
            chart_ids.append(row["trackId"])
            chart_source.setdefault(row["trackId"], f"chart:{c['genre_id']}")
        if len(rows) >= CHART_OBSERVED_CAP:
            log.note(
                f"Genre {c['genre_id']} ({c['name']}) returned {len(rows)} entries - "
                f"Apple caps this feed at {CHART_OBSERVED_CAP} regardless of the "
                f"requested limit={cats['chart']['legacy_limit']}."
            )

    if chart_ids:
        uniq = sorted(set(chart_ids))
        looked, fetches = client.lookup(uniq)
        lookup_at = fetches[0].fetched_at if fetches else ""
        for fetch in fetches:
            log.q(stage="lookup", query=f"{len(uniq)} chart trackIds (batched)",
                  url=fetch.url, status=fetch.status, n_results=-1,
                  fetched_at=fetch.fetched_at, from_cache=fetch.from_cache)
        for row in looked:
            tid = row.get("trackId")
            if tid:
                absorb([row], chart_source.get(int(tid), "chart"), lookup_at)
    log.stages["after_charts"] = len(records)

    # --- search rounds -------------------------------------------------------
    def passing_count() -> int:
        n = 0
        for rec in records.values():
            if rec.get("primaryGenreName") not in {c["name"] for c in cats["categories"]}:
                continue
            if compute_flags(rec, kw).auto_screen_pass:
                n += 1
        return n

    def run_terms(stage: str, terms: list[str]) -> None:
        for term in terms:
            rows, r = client.search(term, limit=cats["search"]["limit"])
            log.q(stage=stage, query=term, url=r.url, status=r.status,
                  n_results=len(rows), fetched_at=r.fetched_at, from_cache=r.from_cache)
            absorb(rows, f"search:{term}", r.fetched_at)

    run_terms("search_round1", list(kw["ai_search_terms"]))
    log.stages["after_round1"] = len(records)
    log.stages["passing_after_round1"] = passing_count()

    if log.stages["passing_after_round1"] < target:
        crossed = [f"{a} {t}" for a in kw["core_ai_terms"]
                   for c in cats["categories"] for t in c["terms"]]
        run_terms("search_round2", crossed)
        log.stages["after_round2"] = len(records)
        log.stages["passing_after_round2"] = passing_count()
    else:
        log.note(
            f"Round 2 skipped: round 1 plus charts already yielded "
            f"{log.stages['passing_after_round1']} apps passing auto-screening "
            f"(target {target})."
        )

    current = log.stages.get("passing_after_round2", log.stages["passing_after_round1"])
    if current < target:
        remaining = [t for t in kw["ai_search_terms"] if t not in kw["core_ai_terms"]]
        crossed3 = [f"{a} {t}" for a in remaining
                    for c in cats["categories"] for t in c["terms"]]
        run_terms("search_round3", crossed3)
        log.stages["after_round3"] = len(records)
        log.stages["passing_after_round3"] = passing_count()

    for tid, rec in records.items():
        rec["_sources"] = sources.get(tid, [])
    return records


# =============================================================================
# Build
# =============================================================================

def screening_in_progress() -> list[str]:
    """Files a rebuild would overwrite that already hold screening decisions.

    A build writes the screening columns blank, so re-running it after screening
    would silently erase the decisions and the private worksheet.
    """
    held = []
    worksheet = paths.PRIVATE / "screening_worksheet.csv"
    for path in (paths.SCREENING_CSV, worksheet):
        if any(str(r.get(c, "")).strip() for r in read_csv(path)
               for c in IMPORT_COLS + ("decision_source",)):
            held.append(str(path))
    return held


def build(target: int = TARGET_PASSING, offline: bool = False,
          max_per_minute: int = 20, screen_n: int = SCREEN_N,
          screen_seed: int = SCREEN_SEED) -> int:
    held = screening_in_progress()
    if held:
        print("Refusing to rebuild: these already hold screening decisions that a")
        print("rebuild would erase:")
        for h in held:
            print(f"  {h}")
        print("Move them aside first if a rebuild is really intended.")
        return 1
    paths.ensure_dirs()
    cats, kw = load_configs()
    in_scope = {c["name"] for c in cats["categories"]}
    client = ITunesClient(max_per_minute=max_per_minute, offline=offline)
    log = EnumerationLog()

    print(f"Enumerating (target {target} apps passing auto-screening)...")
    records = enumerate_apps(client, cats, kw, log, target=target)
    print(f"  raw unique trackIds: {len(records)}")

    genre_filtered = {t: r for t, r in records.items()
                      if r.get("primaryGenreName") in in_scope}
    log.stages["raw_unique"] = len(records)
    log.stages["genre_filtered"] = len(genre_filtered)
    print(f"  in one of the 7 categories: {len(genre_filtered)}")

    # IDs go by ascending trackId, not enumeration order, so the same set of apps
    # always gets the same IDs no matter which query surfaced them first
    ordered = sorted(genre_filtered)
    frame_rows, screening_rows, id_map_rows = [], [], []
    pending_worksheet: list[dict[str, Any]] = []
    n_pass = 0

    for i, tid in enumerate(ordered, start=1):
        rec = genre_filtered[tid]
        fid = f"FRAME-{i:03d}"
        flags = compute_flags(rec, kw)
        n_pass += bool(flags.auto_screen_pass)
        urc = rec.get("userRatingCount") or 0
        collected = rec.get("_collected_at") or ""

        frame_rows.append({
            "frame_id": fid,
            "primary_genre": rec.get("primaryGenreName", ""),
            "price": rec.get("price"),
            "is_free": flags.is_free,
            "user_rating_count": urc,
            "dev_scale": dev_scale_of(urc),
            "content_advisory_rating": rec.get("contentAdvisoryRating", ""),
            "kids_or_young_rating": flags.kids_or_young_rating,
            "language_codes": rec.get("languageCodesISO2A") or [],
            "has_english": flags.has_english,
            "version": rec.get("version", ""),
            "current_version_release_date": rec.get("currentVersionReleaseDate", ""),
            "source": rec.get("_sources", []),
            "collected_at": collected,
        })

        screening_rows.append({
            "frame_id": fid,
            "primary_genre": rec.get("primaryGenreName", ""),
            "price": rec.get("price"),
            "user_rating_count": urc,
            "dev_scale": dev_scale_of(urc),
            "content_advisory_rating": rec.get("contentAdvisoryRating", ""),
            "language_codes": rec.get("languageCodesISO2A") or [],
            "is_free": flags.is_free,
            "has_english": flags.has_english,
            "ai_feature_candidate": flags.ai_feature_candidate,
            "ai_feature_matches": flags.ai_feature_matches,
            "on_device_claim_candidate": flags.on_device_claim_candidate,
            "on_device_matches": flags.on_device_matches,
            "ambiguous_processing_claim": flags.ambiguous_processing_claim,
            "ambiguous_matches": flags.ambiguous_matches,
            "subscription_gated_candidate": flags.subscription_gated_candidate,
            "subscription_matches": flags.subscription_matches,
            "kids_or_young_rating": flags.kids_or_young_rating,
            "provider_mention_candidate": flags.provider_mention_candidate,
            "provider_matches": flags.provider_matches,
            "auto_screen_pass": flags.auto_screen_pass,
            "screening_subsample": False,
            # left blank for manual screening
            "confirm_free": "", "confirm_english": "", "confirm_ai_feature": "",
            "confirm_ai_usable_unpaid": "", "confirm_on_device_claim": "",
            "confirm_include": "", "ai_centrality": "", "screening_notes": "",
        })

        id_map_rows.append({
            "frame_id": fid, "trackId": tid,
            "trackName": rec.get("trackName", ""),
            "bundleId": rec.get("bundleId", ""),
            "sellerName": rec.get("sellerName", ""),
            "trackViewUrl": rec.get("trackViewUrl", ""),
        })

        if flags.auto_screen_pass:
            desc = str(rec.get("description") or "")
            pending_worksheet.append({
                "frame_id": fid,
                "trackName": rec.get("trackName", ""),
                "sellerName": rec.get("sellerName", ""),
                "primary_genre": rec.get("primaryGenreName", ""),
                "user_rating_count": urc,
                "dev_scale": dev_scale_of(urc),
                "content_advisory_rating": rec.get("contentAdvisoryRating", ""),
                "app_store_url": rec.get("trackViewUrl", ""),
                "ai_feature_matches": flags.ai_feature_matches,
                "on_device_matches": flags.on_device_matches,
                "ambiguous_matches": flags.ambiguous_matches,
                "subscription_matches": flags.subscription_matches,
                "description_excerpt": desc[:400],
                "confirm_free": "", "confirm_english": "", "confirm_ai_feature": "",
                "confirm_ai_usable_unpaid": "", "confirm_on_device_claim": "",
                "confirm_include": "", "ai_centrality": "", "screening_notes": "",
            })
            (paths.DESCRIPTIONS / f"{fid}.txt").write_text(desc, encoding="utf-8")

    log.stages["auto_screen_pass"] = n_pass

    # two-stage: hand-screen a stratified subsample, not the whole pool
    picked = draw_screening_subsample(screening_rows, screen_n, screen_seed)
    for r in screening_rows:
        r["screening_subsample"] = r["frame_id"] in picked
    worksheet_rows = [w for w in pending_worksheet if w["frame_id"] in picked]
    log.stages["screening_subsample"] = len(picked)

    write_csv(paths.FRAME_CSV, frame_rows, COLUMNS["frame"], sort_key=lambda r: r["frame_id"])
    write_csv(paths.SCREENING_CSV, screening_rows, COLUMNS["screening"],
              sort_key=lambda r: r["frame_id"])
    write_csv(paths.ID_MAP, id_map_rows,
              ("frame_id", "trackId", "trackName", "bundleId", "sellerName", "trackViewUrl"),
              sort_key=lambda r: r["frame_id"])
    ws_cols = tuple(worksheet_rows[0]) if worksheet_rows else ("frame_id",)
    write_csv(paths.PRIVATE / "screening_worksheet.csv", worksheet_rows, ws_cols,
              sort_key=lambda r: r["frame_id"])

    atomic_write_json(paths.FRAME_DIR / "subsample.json", {
        "n": len(picked), "seed": screen_seed, "target_n": screen_n,
        "derivation": f"ceil(({N_SAMPLE} + {N_RESERVE}) / {float(MIN_YIELD)})",
        "stratified_on": "primary_genre x dev_scale",
    })
    write_procedure(log, cats, kw, client, target, screen_n, screen_seed)

    by_cat: dict[str, int] = {}
    for r in screening_rows:
        if r["auto_screen_pass"]:
            by_cat[r["primary_genre"]] = by_cat.get(r["primary_genre"], 0) + 1

    print()
    print(f"  frame.csv            {len(frame_rows)} rows")
    print(f"  screening.csv        {len(screening_rows)} rows")
    print(f"  passing auto-screen  {n_pass}")
    print(f"  screening subsample  {len(picked)}  (stratified, seed {screen_seed}) <- you screen these")
    print()
    print("  By category (passing auto-screen):")
    thin = []
    for c in cats["categories"]:
        n = by_cat.get(c["name"], 0)
        marker = "  <- thin" if n < 15 else ""
        if n < 15:
            thin.append((c["name"], n))
        print(f"    {c['name']:<20} {n:>4}{marker}")
    print()
    print(f"  network requests: {client.n_network}   cache hits: {client.n_cached}")

    if n_pass < target:
        print()
        print(f"  ACCEPTANCE NOT MET: {n_pass} < {target} passing auto-screening.")
        if thin:
            print("  Thin categories and suggested extra search terms:")
            for name, n in thin:
                print(f"    {name} ({n}): add terms to config/categories.yaml -> "
                      f"categories[{name}].terms, then re-run (cached queries are free).")
        return 1

    print()
    print(f"  ACCEPTANCE MET: {n_pass} >= {target}.")
    print()
    print(f"  NEXT (manual): private/screening_worksheet.csv holds {len(worksheet_rows)} apps.")
    print("  Fill every confirm_* column and ai_centrality, copy your answers into")
    print("  data/frame/screening.csv, then run: make screening-check")
    return 0


FLAG_COLS = ("is_free", "has_english", "ai_feature_candidate", "ai_feature_matches",
             "on_device_claim_candidate", "on_device_matches", "ambiguous_processing_claim",
             "ambiguous_matches", "subscription_gated_candidate", "subscription_matches",
             "kids_or_young_rating", "provider_mention_candidate", "provider_matches",
             "auto_screen_pass")


def reflag(seed: int, keywords_commit: str) -> int:
    """Re-apply revised keywords to the frame without discarding any screening.

    A rebuild would redraw the subsample and blank every decision. Instead the
    flags are recomputed from the cached records, every decision is kept, and
    apps the revision newly passes get a supplementary stratified draw at the
    same sampling rate as the original subsample, so the combined subsample
    stays a probability sample of the revised pool.
    """
    cats, kw = load_configs()
    records = enumerate_apps(ITunesClient(offline=True), cats, kw, EnumerationLog())
    by_tid = {str(t): r for t, r in records.items()}
    tid_of = {r["frame_id"]: r["trackId"] for r in read_csv(paths.ID_MAP)}
    rows = read_csv(paths.SCREENING_CSV)

    old_pool = sum(1 for r in rows if r["auto_screen_pass"] == "true")
    old_sub = sum(1 for r in rows if r["screening_subsample"] == "true")
    newly, lost = [], []
    for r in rows:
        rec = by_tid[tid_of[r["frame_id"]]]
        f = compute_flags(rec, kw)
        was = r["auto_screen_pass"] == "true"
        new = {"is_free": f.is_free, "has_english": f.has_english,
               "ai_feature_candidate": f.ai_feature_candidate, "ai_feature_matches": f.ai_feature_matches,
               "on_device_claim_candidate": f.on_device_claim_candidate,
               "on_device_matches": f.on_device_matches,
               "ambiguous_processing_claim": f.ambiguous_processing_claim,
               "ambiguous_matches": f.ambiguous_matches,
               "subscription_gated_candidate": f.subscription_gated_candidate,
               "subscription_matches": f.subscription_matches,
               "kids_or_young_rating": f.kids_or_young_rating,
               "provider_mention_candidate": f.provider_mention_candidate,
               "provider_matches": f.provider_matches, "auto_screen_pass": f.auto_screen_pass}
        r.update({k: ("true" if v is True else "false" if v is False else "|".join(v)
                      if isinstance(v, list) else v) for k, v in new.items()})
        if f.auto_screen_pass and not was:
            newly.append(r)
            (paths.DESCRIPTIONS / f"{r['frame_id']}.txt").write_text(
                str(rec.get("description") or ""), encoding="utf-8")
        elif was and not f.auto_screen_pass:
            lost.append(r["frame_id"])
    if lost:
        print(f"Refusing: the revision drops {len(lost)} app(s) from the pool, e.g. {lost[:5]}.")
        print("Keyword revisions here only ever add terms.")
        return 1

    n_supp = round(len(newly) * old_sub / old_pool) if old_pool else 0
    picked = draw_screening_subsample([dict(r, auto_screen_pass=True) for r in newly], n_supp, seed)
    for r in rows:
        if r["frame_id"] in picked:
            r["screening_subsample"] = "true"
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])

    meta_path = paths.FRAME_DIR / "subsample.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    meta["first_stage_keywords_commit"] = keywords_commit
    meta["supplement"] = {
        "reason": "keyword revision after the rejected-app audit exceeded its 10% rule",
        "newly_passing": len(newly), "sampling_rate": f"{old_sub}/{old_pool}",
        "n": len(picked), "seed": seed, "stratified_on": "primary_genre x dev_scale",
        "frame_ids": sorted(picked)}
    atomic_write_json(meta_path, meta)

    print(f"Re-flagged {len(rows)} frame apps with the revised keywords (offline)")
    print("=" * 72)
    print(f"  pool: {old_pool} -> {old_pool + len(newly)} passing auto-screen (+{len(newly)})")
    print(f"  supplementary subsample: {len(picked)} of the {len(newly)} new, at {old_sub}/{old_pool}"
          f" (seed {seed})")
    print(f"  subsample now: {old_sub + len(picked)}. Every existing decision kept.")
    print("  Next: make prefilter, then make screen-auto")
    return 0


def write_procedure(log: EnumerationLog, cats: dict, kw: dict,
                    client: ITunesClient, target: int,
                    screen_n: int = SCREEN_N, screen_seed: int = SCREEN_SEED) -> None:
    """Auto-write protocol/enumeration_procedure.md so the frame is reproducible."""
    L: list[str] = []
    A = L.append
    A("# Enumeration procedure")
    A("")
    A("**Auto-generated by `src/audit/frame.py` — do not edit by hand.**")
    A("Regenerate with `make frame`.")
    A("")
    A("This is the reproducibility record for the sampling frame: every query")
    A("issued, when its response was retrieved, and the count at each stage.")
    A("Someone else with this repository can re-run `make frame` and obtain the")
    A("same frame, because every response is cached under `private/cache/itunes/`")
    A("and nothing already cached is re-fetched.")
    A("")
    A("## Sources")
    A("")
    A("| Source | Endpoint | Notes |")
    A("|---|---|---|")
    A(f"| Search | `{cats['search']['url']}` | `entity={cats['search']['entity']}`, "
      f"`country={cats['country']}`, `limit={cats['search']['limit']}`. Apple returns "
      f"fewer than `limit` routinely, so cross-term de-duplication is required. |")
    A(f"| Charts | legacy `itunes.apple.com/us/rss/topfreeapplications/...` | "
      f"Per-genre. **Capped at {CHART_OBSERVED_CAP} entries** regardless of the "
      f"requested `limit={cats['chart']['legacy_limit']}`. |")
    A(f"| Lookup | `{cats['lookup']['url']}` | Full metadata, batched by trackId. |")
    A("")
    A("**Verified 2026-09-20:** `rss.marketingtools.apple.com` — Apple's current feed")
    A("generator — has **no per-genre variant** (the genre path returns 404), so the")
    A("legacy RSS feed is the only source of per-category charts and is used for that.")
    A("")
    A("## Stage counts")
    A("")
    A("| Stage | Apps |")
    A("|---|---:|")
    order = ["after_charts", "after_round1", "passing_after_round1", "after_round2",
             "passing_after_round2", "after_round3", "passing_after_round3",
             "raw_unique", "genre_filtered", "auto_screen_pass",
             "screening_subsample"]
    labels = {
        "after_charts": "Unique after per-genre charts + lookup",
        "after_round1": "Unique after search round 1 (standalone AI terms)",
        "passing_after_round1": "— passing auto-screen at that point",
        "after_round2": "Unique after search round 2 (core AI terms x category terms)",
        "passing_after_round2": "— passing auto-screen at that point",
        "after_round3": "Unique after search round 3 (remaining AI terms x category terms)",
        "passing_after_round3": "— passing auto-screen at that point",
        "raw_unique": "**Raw unique trackIds (deduped)**",
        "genre_filtered": "**In one of the 7 in-scope categories**",
        "auto_screen_pass": "**Passing auto-screening (enumerated pool)**",
        "screening_subsample": "**Stratified screening subsample (screened)**",
    }
    for k in order:
        if k in log.stages:
            A(f"| {labels[k]} | {log.stages[k]} |")
    A("")
    A(f"Acceptance target: **{target}** apps passing auto-screening.")
    A("")
    A("## Two-stage design")
    A("")
    A("Keyword enumeration over AI terms returns far more genuine candidates than")
    A("one person can exercise by hand. Rather than screen the whole pool or")
    A("truncate it arbitrarily, a **stratified random subsample** is drawn from the")
    A("auto-passing pool and only that subsample is hand-screened — the same")
    A("resolution Gao et al. (arXiv:2606.12212) used when 5,619 candidates met one")
    A("team's manual-validation budget.")
    A("")
    A("Subsample stratification is on `category x dev_scale` only. The")
    A("processing-location claim is deliberately excluded: it depends on a")
    A("confirmation that has not happened at this stage, and stratifying on an")
    A("unconfirmed keyword flag would bake that flag's error into the design.")
    A("")
    A(f"Subsample size **{screen_n}** = ceil(({N_SAMPLE} sample + {N_RESERVE} reserve) "
      f"/ {float(MIN_YIELD):.1%} minimum yield), drawn with seed **`{screen_seed}`**. "
      f"Recorded in `data/frame/subsample.json`.")
    A("")
    if log.notes:
        A("## Notes")
        A("")
        for n in log.notes:
            A(f"- {n}")
        A("")
    A("## Auto-screening definition")
    A("")
    A("`auto_screen_pass = is_free AND has_english AND ai_feature_candidate`")
    A("")
    A("Deliberately permissive. It gates only on what listing metadata can settle.")
    A("Criterion I4 — at least one AI feature usable without a paid subscription —")
    A("has no metadata answer and is left entirely to hands-on confirmation; a")
    A("subscription keyword match is *recorded*, never used to exclude.")
    A("")
    A("## Queries issued")
    A("")
    A(f"{len(log.queries)} requests. `cached` = served from `private/cache/itunes/`")
    A("without touching the network on this run.")
    A("")
    A("| # | Stage | Query | HTTP | Results | Retrieved (UTC) | Cached |")
    A("|---:|---|---|---:|---:|---|---|")
    for i, q in enumerate(log.queries, 1):
        n = "-" if q.n_results < 0 else str(q.n_results)
        A(f"| {i} | {q.stage} | `{q.query}` | {q.status} | {n} | {q.fetched_at} | "
          f"{'yes' if q.from_cache else 'no'} |")
    A("")
    A("## Outputs")
    A("")
    A("| File | Committed? | Contents |")
    A("|---|---|---|")
    A("| `data/frame/frame.csv` | yes | Pseudonymous frame |")
    A("| `data/frame/screening.csv` | yes | Auto flags + blank screening columns |")
    A("| `private/id_map.csv` | **no** | `frame_id` -> trackId / name / seller |")
    A("| `private/screening_worksheet.csv` | **no** | Human-readable screening sheet |")
    A("| `private/descriptions/FRAME-*.txt` | **no** | Listing descriptions |")
    A("")
    paths.ENUMERATION_PROCEDURE_MD.write_text("\n".join(L) + "\n", encoding="utf-8")


# =============================================================================
# Screening validation
# =============================================================================

# Every column that has to be filled before a row counts as screened.
# Blank means "not looked at yet".
CONFIRM_COLS = ("confirm_free", "confirm_english", "confirm_ai_feature",
                "confirm_ai_usable_unpaid", "confirm_on_device_claim", "confirm_include")

# The four inclusion criteria. Note what's missing: confirm_on_device_claim is a
# stratification variable, not a criterion. An app making no on-device claim is
# perfectly eligible - it just belongs in the cloud_or_unstated stratum.
INCLUSION_CONFIRM_COLS = ("confirm_free", "confirm_english",
                          "confirm_ai_feature", "confirm_ai_usable_unpaid")
BOOL_OK = {"true", "false"}
CENTRALITY_OK = {"ai_first", "ai_feature"}


def is_delisted(r: dict[str, str]) -> bool:
    """X8: the app is gone from the store, so I1-I4 can't be judged at all.

    The criteria stay blank rather than false - false would record claims about
    an app nobody could look at. Only confirm_include=false is required.
    """
    return (str(r.get("confirm_include", "")).strip().lower() == "false"
            and str(r.get("screening_notes", "")).strip().upper().startswith("X8"))


def row_problems(r: dict[str, str]) -> list[str]:
    """Everything wrong with one hand-screened row. Empty means complete."""
    vals = {c: str(r.get(c, "")).strip().lower() for c in CONFIRM_COLS}
    if is_delisted(r):
        bad = [f"{c}={v!r}" for c, v in vals.items() if v not in BOOL_OK | {""}]
        return [f"not true/false: {', '.join(bad)}"] if bad else []
    blanks = [c for c, v in vals.items() if v == ""]
    if blanks:
        return [f"not screened yet — blank: {', '.join(blanks)}"]
    bad = [f"{c}={vals[c]!r}" for c in CONFIRM_COLS if vals[c] not in BOOL_OK]
    if bad:
        return [f"not true/false: {', '.join(bad)}"]

    out = []
    include = vals["confirm_include"] == "true"
    failed = [c for c in INCLUSION_CONFIRM_COLS if vals[c] != "true"]
    if include and failed:
        out.append(f"confirm_include=true but {', '.join(failed)} are false")
    if not include and not str(r.get("screening_notes", "")).strip():
        out.append("confirm_include=false with no exclusion code (X1–X10) in screening_notes")
    if include:
        cen = str(r.get("ai_centrality", "")).strip().lower()
        if cen not in CENTRALITY_OK:
            out.append(f"ai_centrality must be ai_first or ai_feature, got {cen!r}")
    return out


# A model can draft a worksheet row for me to confirm (make screen-draft). Until I
# mark it confirmed its values are the model's, so nothing may treat them as mine.
DRAFTED_FIELDS = CONFIRM_COLS + ("ai_centrality",)


def awaiting_confirmation(w: dict[str, str]) -> bool:
    return (bool(str(w.get("draft_source", "")).strip())
            and str(w.get("confirmed", "")).strip().lower() != "yes")


def label_source(w: dict[str, str]) -> str:
    return "draft+human" if str(w.get("draft_source", "")).strip() else "human"


def changed_from_draft(w: dict[str, str]) -> bool:
    if not str(w.get("draft_source", "")).strip():
        return False
    now = [str(w.get(c, "")).strip().lower() for c in DRAFTED_FIELDS]
    return now != str(w.get("draft_values", "")).split("|")


def _is_complete(r: dict[str, str]) -> bool:
    return is_delisted(r) or all(str(r.get(c, "")).strip().lower() in BOOL_OK
                                 for c in CONFIRM_COLS)


def check_screening() -> int:
    """Validate the filled-in screening sheet.

    The sampler refuses to run unless this passes, so an unscreened or
    self-contradictory row cannot reach the sample by accident.
    """
    rows = read_csv(paths.SCREENING_CSV)
    if not rows:
        print(f"No screening file at {paths.SCREENING_CSV}. Run: make frame")
        return 1

    candidates = [r for r in rows
                  if str(r.get("screening_subsample", "")).lower() == "true"]
    if not candidates:  # frames built before the subsample step existed
        candidates = [r for r in rows if str(r.get("auto_screen_pass", "")).lower() == "true"]
    problems: list[tuple[str, str]] = []
    n_complete = n_included = 0

    for r in candidates:
        fid = r.get("frame_id", "?")
        problems.extend((fid, m) for m in row_problems(r))
        if _is_complete(r):
            n_complete += 1
            if str(r.get("confirm_include", "")).strip().lower() == "true":
                n_included += 1

    print(f"Screening validation — {paths.SCREENING_CSV}")
    print("=" * 72)
    print(f"  rows in file:            {len(rows)}")
    n_auto = sum(1 for r in rows if str(r.get("auto_screen_pass", "")).lower() == "true")
    print(f"  passing auto-screen:     {n_auto}")
    print(f"  in screening subsample:  {len(candidates)}")
    print(f"  fully screened by hand:  {n_complete}")
    print(f"  confirmed for inclusion: {n_included}")
    print("=" * 72)

    if problems:
        print(f"  {len(problems)} problem(s):")
        for fid, msg in problems[:40]:
            print(f"    {fid}: {msg}")
        if len(problems) > 40:
            print(f"    ... and {len(problems) - 40} more")
        print()
        print("  The sampler will not run until these are resolved.")
        return 1

    print("  OK — every auto-screened row is confirmed and internally consistent.")
    print(f"  {n_included} apps are eligible for sampling. Next: make sample")
    return 0


IMPORT_COLS = CONFIRM_COLS + ("ai_centrality", "screening_notes")


def import_worksheet(worksheet=None) -> int:
    """Validate the private worksheet and copy its filled rows into screening.csv.

    Copying 300 rows by hand is where a shifted column goes unnoticed. Only
    complete, consistent rows are copied; everything else is listed with what is
    missing. Blank worksheet rows never overwrite screening.csv.
    """
    worksheet = worksheet or paths.PRIVATE / "screening_worksheet.csv"
    ws = read_csv(worksheet)
    rows = read_csv(paths.SCREENING_CSV)
    if not ws:
        print(f"No worksheet at {worksheet}. Run: make frame")
        return 1
    by_id = {r["frame_id"]: r for r in rows}

    problems: list[tuple[str, str]] = []
    copied = blank = 0
    for w in ws:
        fid = w.get("frame_id", "?")
        if fid not in by_id:
            problems.append((fid, "not in data/frame/screening.csv"))
            continue
        if str(by_id[fid].get("screening_subsample", "")).lower() != "true":
            problems.append((fid, "not in the screening subsample"))
            continue
        if awaiting_confirmation(w) or not any(str(w.get(c, "")).strip() for c in CONFIRM_COLS):
            blank += 1
            continue
        msgs = row_problems(w)
        if msgs:
            problems.extend((fid, m) for m in msgs)
            continue
        for c in IMPORT_COLS:
            v = str(w.get(c, "")).strip()
            by_id[fid][c] = v.lower() if c != "screening_notes" else v
        by_id[fid]["decision_source"], by_id[fid]["decision_confidence"] = label_source(w), ""
        copied += 1

    if copied:
        write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"],
                  sort_key=lambda r: r["frame_id"])

    print(f"Worksheet import — {worksheet}")
    print("=" * 72)
    print(f"  worksheet rows:        {len(ws)}")
    print(f"  complete, copied:      {copied}")
    print(f"  not started:           {blank}")
    print(f"  with problems:         {len({f for f, _ in problems})}")
    print("=" * 72)
    for fid, msg in problems[:60]:
        print(f"    {fid}: {msg}")
    if len(problems) > 60:
        print(f"    ... and {len(problems) - 60} more")
    if problems or blank:
        print()
        print("  Fix the rows above in the worksheet and re-run. Rows already copied stay.")
        return 1
    print("  Every worksheet row is complete. Next: make screening-check")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.frame")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the sampling frame")
    b.add_argument("--target", type=int, default=TARGET_PASSING)
    b.add_argument("--offline", action="store_true",
                   help="use only cached responses; fail rather than fetch")
    b.add_argument("--rate", type=int, default=20, help="max requests per minute")
    b.add_argument("--screen-n", type=int, default=SCREEN_N,
                   help=f"how many auto-passing apps to screen (default {SCREEN_N})")
    b.add_argument("--screen-seed", type=int, default=SCREEN_SEED)
    sub.add_parser("check-screening", help="validate the completed screening sheet")
    sub.add_parser("import-worksheet", help="validate the private worksheet and copy it in")
    rf = sub.add_parser("reflag", help="re-apply revised keywords, keep decisions, supplement")
    rf.add_argument("--seed", type=int, required=True)
    rf.add_argument("--keywords-commit", required=True)
    a = ap.parse_args(argv)

    if a.cmd == "build":
        return build(target=a.target, offline=a.offline, max_per_minute=a.rate,
                     screen_n=a.screen_n, screen_seed=a.screen_seed)
    if a.cmd == "import-worksheet":
        return import_worksheet()
    if a.cmd == "reflag":
        return reflag(a.seed, a.keywords_commit)
    return check_screening()


if __name__ == "__main__":
    raise SystemExit(main())
