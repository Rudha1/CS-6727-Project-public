"""End-to-end: screening sheet -> validator -> draw -> substitute.

Exercises the code I actually invoke through the Makefile, with
`audit.paths` redirected at a tmp directory so nothing touches real data.
"""

import pytest

from audit import frame as frame_mod
from audit import paths
from audit import sample as sample_mod
from audit.schemas import COLUMNS
from audit.util import read_csv, write_csv

CATS = ["Productivity", "Photo & Video", "Education", "Health & Fitness",
        "Lifestyle", "Social Networking", "Utilities"]
SIZES = {"Productivity": 40, "Photo & Video": 30, "Education": 25,
         "Health & Fitness": 20, "Lifestyle": 18, "Social Networking": 12,
         "Utilities": 25}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    for name in ("FRAME_DIR", "SAMPLE_DIR", "LABELS_DIR", "SESSIONS_DIR",
                 "CODING_DIR", "OUTPUTS", "PRIVATE", "CAPTURES", "CACHE_ITUNES",
                 "CACHE_APPSTORE", "POLICIES", "DESCRIPTIONS"):
        d = tmp_path / name.lower()
        d.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(paths, name, d)
    monkeypatch.setattr(paths, "SCREENING_CSV", tmp_path / "screening.csv")
    monkeypatch.setattr(paths, "SAMPLE_CSV", tmp_path / "sample.csv")
    monkeypatch.setattr(paths, "RESERVE_CSV", tmp_path / "reserve.csv")
    monkeypatch.setattr(paths, "STRATA_CSV", tmp_path / "strata.csv")
    monkeypatch.setattr(paths, "SUBSTITUTIONS_CSV", tmp_path / "substitutions.csv")
    monkeypatch.setattr(paths, "SEED_TXT", tmp_path / "seed.txt")
    monkeypatch.setattr(paths, "ID_MAP", tmp_path / "id_map.csv")
    monkeypatch.setattr(paths, "ensure_dirs", lambda: None)
    return tmp_path


def build_screening(confirmed=True, n_bad=0):
    rows, i = [], 0
    for cat in CATS:
        for j in range(SIZES[cat]):
            i += 1
            ok = confirmed and i > n_bad
            rows.append({
                "frame_id": f"FRAME-{i:03d}", "primary_genre": cat,
                "price": 0, "user_rating_count": 50_000 if j % 4 == 0 else 120,
                "dev_scale": "large" if j % 4 == 0 else "small",
                "content_advisory_rating": "4+" if j % 5 == 0 else "12+",
                "language_codes": ["EN"], "is_free": True, "has_english": True,
                "ai_feature_candidate": True, "ai_feature_matches": ["ai"],
                "on_device_claim_candidate": j % 7 == 0,
                "on_device_matches": ["on-device"] if j % 7 == 0 else [],
                "ambiguous_processing_claim": False, "ambiguous_matches": [],
                "subscription_gated_candidate": False, "subscription_matches": [],
                "kids_or_young_rating": j % 5 == 0,
                "provider_mention_candidate": False, "provider_matches": [],
                "auto_screen_pass": True, "screening_subsample": True,
                "confirm_free": ok, "confirm_english": ok,
                "confirm_ai_feature": ok, "confirm_ai_usable_unpaid": ok,
                "confirm_on_device_claim": (j % 7 == 0) if ok else "",
                "confirm_include": ok,
                "ai_centrality": ("ai_first" if j % 3 == 0 else "ai_feature") if ok else "",
                "screening_notes": "",
            })
    return rows


def test_full_draw(workspace):
    write_csv(paths.SCREENING_CSV, build_screening(), COLUMNS["screening"],
              sort_key=lambda r: r["frame_id"])
    write_csv(paths.ID_MAP, [], ("frame_id", "trackId", "trackName", "bundleId",
                                 "sellerName", "trackViewUrl"))

    assert frame_mod.check_screening() == 0
    assert sample_mod.run_draw(seed=sample_mod.DEFAULT_SEED) == 0

    sample = read_csv(paths.SAMPLE_CSV)
    reserve = read_csv(paths.RESERVE_CSV)
    assert len(sample) == sample_mod.N_SAMPLE
    assert len(reserve) == sample_mod.N_RESERVE
    assert [r["app_id"] for r in sample] == [f"APP-{i:02d}" for i in range(1, sample_mod.N_SAMPLE + 1)]
    assert [r["reserve_id"] for r in reserve] == [f"RES-{i:02d}" for i in range(1, 16)]
    assert not ({r["frame_id"] for r in sample} & {r["frame_id"] for r in reserve})
    assert {r["primary_genre"] for r in sample} == set(CATS)
    assert paths.SEED_TXT.read_text().strip() == str(sample_mod.DEFAULT_SEED)

    strata = read_csv(paths.STRATA_CSV)
    assert sum(int(r["sample_n"]) for r in strata) == sample_mod.N_SAMPLE


def test_draw_is_byte_identical_on_rerun(workspace):
    write_csv(paths.SCREENING_CSV, build_screening(), COLUMNS["screening"],
              sort_key=lambda r: r["frame_id"])
    sample_mod.run_draw()
    first = paths.SAMPLE_CSV.read_bytes(), paths.STRATA_CSV.read_bytes()
    sample_mod.run_draw()
    assert (paths.SAMPLE_CSV.read_bytes(), paths.STRATA_CSV.read_bytes()) == first


def test_validator_blocks_unscreened_rows(workspace):
    write_csv(paths.SCREENING_CSV, build_screening(confirmed=False),
              COLUMNS["screening"], sort_key=lambda r: r["frame_id"])
    assert frame_mod.check_screening() == 1


def test_validator_rejects_include_without_criteria(workspace):
    rows = build_screening()
    rows[0]["confirm_ai_feature"] = False      # include=true but a criterion false
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"],
              sort_key=lambda r: r["frame_id"])
    assert frame_mod.check_screening() == 1


def test_validator_requires_exclusion_code(workspace):
    rows = build_screening()
    rows[0]["confirm_include"] = False
    rows[0]["screening_notes"] = ""
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"],
              sort_key=lambda r: r["frame_id"])
    assert frame_mod.check_screening() == 1

    rows[0]["screening_notes"] = "X3 — all AI features paywalled"
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"],
              sort_key=lambda r: r["frame_id"])
    assert frame_mod.check_screening() == 0


def test_substitution_preserves_stratum_and_logs(workspace):
    write_csv(paths.SCREENING_CSV, build_screening(), COLUMNS["screening"],
              sort_key=lambda r: r["frame_id"])
    sample_mod.run_draw()

    before = {r["app_id"]: dict(r) for r in read_csv(paths.SAMPLE_CSV)}
    target = "APP-01"
    assert sample_mod.substitute(target, "could not create an account (X6)") == 0

    after = {r["app_id"]: dict(r) for r in read_csv(paths.SAMPLE_CSV)}
    assert after[target]["frame_id"] != before[target]["frame_id"]
    assert after[target]["primary_genre"] == before[target]["primary_genre"]

    subs = read_csv(paths.SUBSTITUTIONS_CSV)
    assert len(subs) == 1
    assert subs[0]["removed_app_id"] == target
    assert subs[0]["same_category"] == "true"
    assert subs[0]["reason"].startswith("could not create")


def test_substitution_refuses_pinning_as_a_reason(workspace):
    """Tier 3 is a result. Substituting pinned apps would bias the headline."""
    write_csv(paths.SCREENING_CSV, build_screening(), COLUMNS["screening"],
              sort_key=lambda r: r["frame_id"])
    sample_mod.run_draw()
    for reason in ("certificate pinning", "TLS fail on every host", "Tier 3 unresolved"):
        assert sample_mod.substitute("APP-02", reason) == 2
    assert read_csv(paths.SUBSTITUTIONS_CSV) == []


def test_substitution_never_reuses_a_reserve(workspace):
    write_csv(paths.SCREENING_CSV, build_screening(), COLUMNS["screening"],
              sort_key=lambda r: r["frame_id"])
    sample_mod.run_draw()
    sample_mod.substitute("APP-01", "app crashed on launch (X6)")
    sample_mod.substitute("APP-02", "region locked (X8)")
    subs = read_csv(paths.SUBSTITUTIONS_CSV)
    used = [s["replacement_reserve_id"] for s in subs]
    assert len(used) == len(set(used))


WS_COLS = ("frame_id", "trackName") + frame_mod.IMPORT_COLS


def test_import_copies_complete_rows_then_check_passes(workspace):
    rows = build_screening()
    ws = [{c: r.get(c, "") for c in WS_COLS} for r in rows]
    for r in rows:
        for c in frame_mod.IMPORT_COLS:
            r[c] = ""
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])
    write_csv(paths.PRIVATE / "screening_worksheet.csv", ws, WS_COLS)
    assert frame_mod.import_worksheet() == 0
    assert frame_mod.check_screening() == 0


def test_import_skips_blank_and_reports_bad_rows(workspace):
    rows = build_screening()
    ws = [{c: r.get(c, "") for c in WS_COLS} for r in rows]
    ws[0]["confirm_free"] = "yes"
    for c in frame_mod.CONFIRM_COLS:
        ws[1][c] = ""
    for r in rows:
        for c in frame_mod.IMPORT_COLS:
            r[c] = ""
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])
    write_csv(paths.PRIVATE / "screening_worksheet.csv", ws, WS_COLS)
    assert frame_mod.import_worksheet() == 1
    after = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert after["FRAME-001"]["confirm_free"] == ""
    assert after["FRAME-002"]["confirm_free"] == ""
    assert after["FRAME-003"]["confirm_free"] == "true"


def test_import_never_writes_names(workspace):
    rows = build_screening()
    ws = [{**{c: r.get(c, "") for c in WS_COLS}, "trackName": "Secret App Name"} for r in rows]
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])
    write_csv(paths.PRIVATE / "screening_worksheet.csv", ws, WS_COLS)
    frame_mod.import_worksheet()
    assert "Secret App Name" not in paths.SCREENING_CSV.read_text()
