import json

import pytest

from audit import coppa, paths
from audit.util import read_csv, write_csv


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "PRIVATE", tmp_path / "private")
    monkeypatch.setattr(paths, "ID_MAP", tmp_path / "private" / "id_map.csv")
    monkeypatch.setattr(paths, "SAMPLE_CSV", tmp_path / "sample.csv")
    monkeypatch.setattr(paths, "COPPA_REVIEW_CSV", tmp_path / "coppa_review.csv")
    write_csv(paths.SAMPLE_CSV, [
        {"app_id": "APP-01", "frame_id": "FRAME-1", "coppa_candidate": "true"},
        {"app_id": "APP-02", "frame_id": "FRAME-2", "coppa_candidate": "true"},
        {"app_id": "APP-03", "frame_id": "FRAME-3", "coppa_candidate": "false"},
    ], ("app_id", "frame_id", "coppa_candidate"))
    write_csv(paths.ID_MAP, [{"frame_id": "FRAME-1", "trackName": "Kids Tutor"}], ("frame_id", "trackName"))
    for d, fid, draft, model in (("screening_llm", "FRAME-1", "likely_child_directed", "m1"),
                                 ("screening_drafts", "FRAME-2", "not_child_directed", "m2")):
        (paths.PRIVATE / d).mkdir(parents=True)
        (paths.PRIVATE / d / f"{fid}.json").write_text(json.dumps({"model": model, "decision": {
            "child_directed": {"draft": draft, "reasoning": "", "indicators": [
                {"factor": "subject matter", "quote": "for kids"}]}}}))
    return tmp_path


def test_worksheet_holds_only_candidates_with_their_drafts(store):
    rows = {r["app_id"]: r for r in coppa.build_worksheet()}
    assert set(rows) == {"APP-01", "APP-02"}
    assert (rows["APP-01"]["draft"], rows["APP-01"]["draft_model"]) == ("child_directed", "m1")
    assert (rows["APP-02"]["draft"], rows["APP-02"]["draft_model"]) == ("not_child_directed", "m2")


def test_rebuilding_keeps_confirmed_rows(store):
    coppa.build_worksheet()
    assert coppa.save_row("APP-01", "unclear", "only one factor") == []
    rows = {r["app_id"]: r for r in coppa.build_worksheet()}
    assert (rows["APP-01"]["determination"], rows["APP-01"]["note"]) == ("unclear", "only one factor")


def test_save_rejects_an_unknown_determination(store):
    coppa.build_worksheet()
    assert coppa.save_row("APP-01", "maybe", "")
    assert coppa.save_row("APP-09", "unclear", "")


def test_import_records_who_decided(store):
    coppa.build_worksheet()
    coppa.save_row("APP-01", "child_directed", "")
    coppa.save_row("APP-02", "unclear", "")
    coppa.write_review()
    out = {r["app_id"]: r for r in read_csv(paths.COPPA_REVIEW_CSV)}
    assert out["APP-01"]["decision_source"] == "llm+human"
    assert (out["APP-02"]["decision_source"], out["APP-02"]["determination"]) == ("human", "unclear")
    assert "quote" not in out["APP-01"] and "app_name" not in out["APP-01"]


def test_unconfirmed_rows_carry_no_determination(store):
    coppa.build_worksheet()
    coppa.write_review()
    assert all(r["determination"] == "" and r["decision_source"] == ""
               for r in read_csv(paths.COPPA_REVIEW_CSV))
