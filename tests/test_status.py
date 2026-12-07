"""Progress dashboard."""

from audit import paths, status
from audit.util import write_csv


def test_counts_from_data(tmp_path, monkeypatch):
    for name in ("FRAME_DIR", "PRIVATE", "CAPTURES", "CODING_DIR", "DATA"):
        monkeypatch.setattr(paths, name, tmp_path / name.lower())
    for name, f in (("SCREENING_CSV", "screening.csv"), ("SAMPLE_CSV", "sample.csv"),
                    ("RESERVE_CSV", "reserve.csv"), ("LABEL_META_CSV", "label_meta.csv"),
                    ("CODES_CSV", "codes.csv"), ("SESSION_LOG_CSV", "session_log.csv")):
        monkeypatch.setattr(paths, name, tmp_path / f)
    monkeypatch.setattr(paths, "session_dir", lambda a: tmp_path / "captures" / a)
    write_csv(paths.SAMPLE_CSV, [{"app_id": "APP-01", "ai_centrality": "ai_first"},
                                 {"app_id": "APP-02"}], ("app_id", "ai_centrality"))
    write_csv(paths.LABEL_META_CSV, [{"app_id": "APP-01", "label_absent": True}],
              ("app_id", "label_retrieved", "label_absent"))
    write_csv(paths.CODES_CSV, [{"app_id": "APP-02"}], ("app_id",))
    got = {name: count for name, count, _ in status.stages()}
    assert got["Sample drawn"] == f"2/{status.N_SAMPLE}"
    assert got["Centrality tagged"] == "1/2"
    assert got["Privacy labels"] == "1/2"
    assert got["Sessions"] == "0/2"
    assert got["Coded"] == "1/2"
