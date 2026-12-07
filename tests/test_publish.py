import pytest

from audit import publish
from audit.util import read_csv, write_csv


def test_redact_drops_only_the_named_columns(tmp_path):
    p = tmp_path / "frame.csv"
    write_csv(p, [{"frame_id": "FRAME-1", "version": "2.8.1", "dev_scale": "small"},
                  {"frame_id": "FRAME-2", "version": "1.0", "dev_scale": "large"}],
              ("frame_id", "version", "dev_scale"))
    publish.redact(p, ("version",))
    assert publish.header(p) == ["frame_id", "dev_scale"]
    assert read_csv(p) == [{"frame_id": "FRAME-1", "dev_scale": "small"},
                           {"frame_id": "FRAME-2", "dev_scale": "large"}]


def test_redact_stops_when_a_column_is_gone(tmp_path):
    p = tmp_path / "frame.csv"
    write_csv(p, [{"frame_id": "FRAME-1"}], ("frame_id",))
    with pytest.raises(SystemExit):
        publish.redact(p, ("version",))


def test_build_will_not_clear_a_folder_that_is_not_a_public_copy(tmp_path):
    (tmp_path / "notes.txt").write_text("mine")
    assert publish.build(tmp_path) == 1
    assert (tmp_path / "notes.txt").read_text() == "mine"
