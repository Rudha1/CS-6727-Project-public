"""False-negative audit of the auto-screen."""

import json

import pytest

from audit import paths, rejected
from audit.schemas import COLUMNS
from audit.util import read_csv, write_csv


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    for name in ("FRAME_DIR", "PRIVATE", "DESCRIPTIONS"):
        d = tmp_path / name.lower()
        d.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(paths, name, d)
    monkeypatch.setattr(paths, "SCREENING_CSV", tmp_path / "frame_dir" / "screening.csv")
    monkeypatch.setattr(paths, "ID_MAP", tmp_path / "private" / "id_map.csv")
    rows = []
    for i in range(1, 101):
        rows.append({
            "frame_id": f"FRAME-{i:03d}", "primary_genre": "Utilities", "dev_scale": "small",
            "user_rating_count": 10, "content_advisory_rating": "4+",
            "is_free": i % 10 != 0, "has_english": True,
            "ai_feature_candidate": i % 2 == 0,
            "auto_screen_pass": i % 2 == 0 and i % 10 != 0,
        })
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"])
    write_csv(paths.ID_MAP, [{"frame_id": r["frame_id"], "trackName": f"Name {i}"}
                             for i, r in enumerate(rows)],
              ("frame_id", "trackId", "trackName", "sellerName", "trackViewUrl"))
    for r in rows:
        (paths.DESCRIPTIONS / f"{r['frame_id']}.txt").write_text("desc")
    return tmp_path


def fill(include_ids=()):
    ws = read_csv(rejected.worksheet_path())
    for w in ws:
        inc = w["frame_id"] in include_ids
        w.update({"confirm_free": "true", "confirm_english": "true",
                  "confirm_ai_feature": str(inc).lower(),
                  "confirm_ai_usable_unpaid": str(inc).lower(),
                  "confirm_on_device_claim": "false", "confirm_include": str(inc).lower(),
                  "ai_centrality": "ai_feature" if inc else "",
                  "screening_notes": "" if inc else "X3"})
    write_csv(rejected.worksheet_path(), ws, rejected.WORKSHEET_COLS)
    return [w["frame_id"] for w in ws]


def test_draws_only_rejected_and_is_seeded(workspace):
    rows = read_csv(paths.SCREENING_CSV)
    a = rejected.draw(rows, 30, 1)
    assert len(a) == 30
    assert all(r["auto_screen_pass"] == "false" for r in a)
    assert a == rejected.draw(rows, 30, 1)
    assert a != rejected.draw(rows, 30, 2)


def test_seed_recorded_and_names_stay_private(workspace):
    assert rejected.main([]) == 0
    meta = json.loads(rejected.audit_json().read_text())
    assert meta["seed"] == rejected.DEFAULT_SEED and meta["n_drawn"] == 30
    assert "Name" not in rejected.audit_csv().read_text()
    assert "Name" in rejected.worksheet_path().read_text()


def test_incomplete_worksheet_is_not_scored(workspace):
    rejected.main([])
    assert rejected.main([]) == 1
    assert "rate" not in json.loads(rejected.audit_json().read_text())


def test_scores_false_negatives(workspace):
    rejected.main([])
    ids = fill()
    fill(include_ids=ids[:2])
    assert rejected.main([]) == 0
    meta = json.loads(rejected.audit_json().read_text())
    assert meta["n_false_negative"] == 2 and meta["n_screened"] == 30
    assert meta["ci95_low"] < meta["rate"] < meta["ci95_high"]
    assert meta["revise_keywords"] is False


def test_flags_revision_at_threshold(workspace):
    rejected.main([])
    ids = fill()
    fill(include_ids=ids[:3])
    rejected.main([])
    assert json.loads(rejected.audit_json().read_text())["revise_keywords"] is True


def test_wilson_bounds():
    lo, hi = rejected.wilson(0, 30)
    assert lo == 0 and 0.1 < hi < 0.13
    lo, hi = rejected.wilson(15, 30)
    assert lo < 0.5 < hi


def screened_subsample(workspace):
    """Turn the fixture's passing rows into a screened subsample with tiers."""
    rows = read_csv(paths.SCREENING_CSV)
    for i, r in enumerate(r for r in rows if r["auto_screen_pass"] == "true"):
        r["screening_subsample"] = "true"
        r["decision_source"] = "prefilter" if i % 2 else "prefilter+llm"
        r["confirm_include"] = "false" if i % 2 else "true"
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"])


def test_tier_samples_are_added_once_the_screen_has_run(workspace):
    assert rejected.main([]) == 0
    assert len(read_csv(rejected.audit_csv())) == 30
    screened_subsample(workspace)
    assert rejected.main([]) == 0
    audit = read_csv(rejected.audit_csv())
    pops = {}
    for r in audit:
        pops[r["population"]] = pops.get(r["population"], 0) + 1
    assert pops == {"keyword_rejected": 30, "prefilter_exclude": 15, "prefilter_include": 15}
    ws = read_csv(rejected.worksheet_path())
    assert len(ws) == 60 and "population" not in ws[0]
    meta = json.loads(rejected.audit_json().read_text())
    assert set(meta["tier_draws"]) == {"prefilter_exclude", "prefilter_include"}
    rejected.main([])
    assert len(read_csv(rejected.audit_csv())) == 60, "each tier is drawn once"


def test_each_population_has_its_own_error(workspace):
    rejected.main([])
    screened_subsample(workspace)
    rejected.main([])
    audit = {r["frame_id"]: r["population"] for r in read_csv(rejected.audit_csv())}
    exc = [f for f, p in audit.items() if p == "prefilter_exclude"]
    inc = [f for f, p in audit.items() if p == "prefilter_include"]
    kw = [f for f, p in audit.items() if p == "keyword_rejected"]
    # I include 1 keyword-rejected, 2 auto-excluded; every auto-included except 3
    fill(include_ids=kw[:1] + exc[:2] + inc[3:])
    assert rejected.main([]) == 0
    pops = json.loads(rejected.audit_json().read_text())["populations"]
    assert pops["keyword_rejected"]["n_error"] == 1
    assert pops["prefilter_exclude"]["n_error"] == 2
    assert pops["prefilter_include"]["n_error"] == 3
    assert pops["prefilter_include"]["error"] == "should have been excluded"
    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by[inc[0]]["decision_source"] == "human" and by[inc[0]]["confirm_include"] == "false"
