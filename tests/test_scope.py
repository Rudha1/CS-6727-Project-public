"""60 vs 40 scope comparison."""

import pytest

from audit import paths, scope
from audit.schemas import COLUMNS
from audit.util import read_csv, write_csv


@pytest.fixture
def screening(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "SCREENING_CSV", tmp_path / "screening.csv")
    rows = []
    for i in range(1, 201):
        rows.append({
            "frame_id": f"FRAME-{i:03d}",
            "primary_genre": ["Productivity", "Utilities", "Education", "Lifestyle"][i % 4],
            "dev_scale": "large" if i % 9 == 0 else "small",
            "on_device_claim_candidate": i % 11 == 0,
            "auto_screen_pass": True, "screening_subsample": i <= 150,
        })
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"])
    return rows


def test_projection_without_screening(screening):
    text = scope.build()
    assert "projection" in text
    assert "needs eligibility rate" in text
    assert "±12.7%" in text and "±15.5%" in text


def test_burden_with_eligibility(screening):
    text = scope.build(screen_minutes=6, eligibility=0.5)
    assert "| Apps to hand-screen | 150 | 100 |" in text
    assert "| Screening hours | 15.0 | 10.0 |" in text


def test_cells_sum_to_n(screening):
    pool = scope.projected_pool(read_csv(paths.SCREENING_CSV))
    for n in scope.OPTIONS:
        _, _, srows = scope.draw(pool, n_sample=n, n_reserve=scope.reserve_for(n))
        assert sum(r["allocated_n"] for r in srows) == n
