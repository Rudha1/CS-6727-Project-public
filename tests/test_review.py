"""The review page writes my answers into the private worksheets, validated."""

import pytest

from audit import paths, review, screen
from audit.frame import IMPORT_COLS, awaiting_confirmation, label_source
from audit.util import read_csv, write_csv

INCLUDED = {"confirm_free": "true", "confirm_english": "true", "confirm_ai_feature": "true",
            "confirm_ai_usable_unpaid": "true", "confirm_on_device_claim": "false",
            "confirm_include": "true", "ai_centrality": "ai_feature", "screening_notes": ""}


@pytest.fixture
def sheet(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "PRIVATE", tmp_path)
    cols = ("frame_id", "trackName") + IMPORT_COLS + ("draft_source", "draft_values", "confirmed")
    write_csv(screen.worksheet_path(),
              [dict(INCLUDED, frame_id="FRAME-001", trackName="Notes",
                    draft_source="claude-sonnet-5-5 prompt v2 x", confirmed="")], cols)
    return tmp_path


def test_confirming_marks_the_row_mine_but_keeps_the_draft_provenance(sheet):
    row = read_csv(screen.worksheet_path())[0]
    assert awaiting_confirmation(row)
    assert review.save_row("routed", "FRAME-001", dict(INCLUDED, confirm_include="TRUE")) == []
    row = read_csv(screen.worksheet_path())[0]
    assert row["confirmed"] == "yes" and row["confirm_include"] == "true"
    assert not awaiting_confirmation(row) and label_source(row) == "draft+human"
    assert row["trackName"] == "Notes" and row["draft_source"].startswith("claude-sonnet")


def test_invalid_answer_is_refused_and_nothing_is_written(sheet):
    before = screen.worksheet_path().read_bytes()
    problems = review.save_row("routed", "FRAME-001", dict(INCLUDED, confirm_ai_usable_unpaid="false"))
    assert problems and "confirm_include=true but" in problems[0]
    problems = review.save_row("routed", "FRAME-001", dict(INCLUDED, confirm_include="false"))
    assert any("exclusion code" in p for p in problems)
    assert screen.worksheet_path().read_bytes() == before


def test_load_rows_lists_every_sheet(sheet):
    rows = review.load_rows()
    assert [(r["sheet"], r["frame_id"]) for r in rows] == [("routed", "FRAME-001")]
    assert rows[0]["values"]["confirm_include"] == "true"


def test_a_delisted_app_can_be_confirmed_as_x8_with_blank_criteria(sheet):
    blank = {c: "" for c in IMPORT_COLS}
    problems = review.save_row("routed", "FRAME-001",
                               dict(blank, confirm_include="false",
                                    screening_notes="X8 delisted (App Store 404, checked 2026-10-21)"))
    assert problems == []
    row = read_csv(screen.worksheet_path())[0]
    assert row["confirmed"] == "yes" and row["confirm_free"] == ""
