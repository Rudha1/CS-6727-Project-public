"""Guard: no app identity may appear in a committed artefact.

The study commits to pseudonymity - committed files refer to apps as
`FRAME-001` / `APP-01` / `RES-01` and nothing else, with the ID -> name map
confined to the gitignored `private/`. This test enforces that mechanically,
because the failure mode is silent: a name reaches a committed CSV, the commit
looks ordinary, and the disclosure is permanent once pushed.

Search *terms* are exempt and must be: the brief requires the enumeration
procedure to record every query issued, and some AI search terms ("ChatGPT",
"GPT") coincide with app names. A term does not identify an app - hundreds of
rows share `search:ChatGPT` - so it gets recorded, while the columns that
could identify a single row are checked strictly.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
import yaml

from audit import paths
from audit.util import read_csv

# Columns that legitimately contain query terms rather than identities.
TERM_COLUMNS = {"source", "query", "ai_feature_matches", "on_device_matches",
                "ambiguous_matches", "subscription_matches", "provider_matches"}

MIN_NAME_LEN = 8  # shorter names collide with ordinary English too often


def _search_terms() -> set[str]:
    if not paths.KEYWORDS_YAML.exists():
        return set()
    kw = yaml.safe_load(paths.KEYWORDS_YAML.read_text())
    terms: set[str] = set()
    for key in ("ai_search_terms", "core_ai_terms", "provider_mention_keywords",
                "ai_feature_keywords"):
        terms |= {str(t).lower() for t in kw.get(key, [])}
    if paths.CATEGORIES_YAML.exists():
        cats = yaml.safe_load(paths.CATEGORIES_YAML.read_text())
        for c in cats["categories"]:
            terms |= {str(t).lower() for t in c["terms"]}
            terms.add(str(c["name"]).lower())
    return terms


def _identities() -> set[str]:
    """App and seller names from the private map, minus anything that is also
    a search term or a category name."""
    if not paths.ID_MAP.exists():
        return set()
    terms = _search_terms()
    out: set[str] = set()
    for r in read_csv(paths.ID_MAP):
        for field in ("trackName", "sellerName"):
            v = (r.get(field) or "").strip()
            if len(v) >= MIN_NAME_LEN and v.lower() not in terms:
                out.add(v)
    return out


def _committed_csvs() -> list[Path]:
    return sorted(p for p in paths.DATA.rglob("*.csv") if p.is_file())


@pytest.mark.skipif(not paths.ID_MAP.exists(), reason="no frame built yet")
def test_no_app_name_in_committed_csv_identity_columns():
    names = _identities()
    assert names, "id_map.csv had no usable names to check against"

    offences: list[str] = []
    for path in _committed_csvs():
        with open(path, encoding="utf-8", newline="") as fh:
            for i, row in enumerate(csv.DictReader(fh), start=2):
                for col, val in row.items():
                    if col in TERM_COLUMNS or not val:
                        continue
                    for n in names:
                        if n in val:
                            offences.append(f"{path.name}:{i} column {col!r} contains {n!r}")
                            break
    assert not offences, "app identities in committed files:\n  " + "\n  ".join(offences[:20])


@pytest.mark.skipif(not paths.ID_MAP.exists(), reason="no frame built yet")
def test_committed_csvs_have_no_identity_columns_at_all():
    """Structural check: no committed CSV may even declare a name column."""
    forbidden = {"trackname", "sellername", "bundleid", "trackid", "trackviewurl",
                 "app_name", "developer", "description"}
    offences = []
    for path in _committed_csvs():
        with open(path, encoding="utf-8", newline="") as fh:
            header = next(csv.reader(fh), [])
        for col in header:
            if col.strip().lower() in forbidden:
                offences.append(f"{path.name} declares column {col!r}")
    assert not offences, "identity columns in committed schema:\n  " + "\n  ".join(offences)


def test_private_and_captures_are_ignored():
    """The .gitignore guarantee, asserted rather than assumed."""
    import subprocess
    for d in paths.GITIGNORED_DIRS:
        rel = d.relative_to(paths.ROOT)
        r = subprocess.run(["git", "check-ignore", "-q", str(rel)],
                           cwd=paths.ROOT, capture_output=True)
        assert r.returncode == 0, f"{rel}/ is NOT gitignored"


def test_nothing_private_is_tracked():
    import subprocess
    out = subprocess.run(["git", "ls-files", "--", "private", "captures"],
                         cwd=paths.ROOT, capture_output=True, text=True).stdout.strip()
    assert out == "", f"tracked files under private/ or captures/: {out}"
