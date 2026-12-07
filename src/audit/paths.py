"""Where everything lives.

Every module resolves paths through here so the committed/gitignored boundary
is defined in one place. Nothing under private/ or captures/ goes into git.
"""

from __future__ import annotations

from pathlib import Path

# repo root - this file is <root>/src/audit/paths.py
ROOT = Path(__file__).resolve().parents[2]

# --- committed ---------------------------------------------------------------
CONFIG = ROOT / "config"
DATA = ROOT / "data"
FRAME_DIR = DATA / "frame"
SAMPLE_DIR = DATA / "sample"
LABELS_DIR = DATA / "labels"
SESSIONS_DIR = DATA / "sessions"
CODING_DIR = DATA / "coding"
POLICIES_DIR = DATA / "policies"
GROUNDTRUTH_DIR = DATA / "groundtruth"
PROTOCOL = ROOT / "protocol"
DOCS = ROOT / "docs"
OUTPUTS = ROOT / "outputs"
TESTS = ROOT / "tests"

# --- gitignored --------------------------------------------------------------
PRIVATE = ROOT / "private"
CAPTURES = ROOT / "captures"

CACHE = PRIVATE / "cache"
CACHE_ITUNES = CACHE / "itunes"
CACHE_APPSTORE = CACHE / "appstore"
POLICIES = PRIVATE / "policies"
DESCRIPTIONS = PRIVATE / "descriptions"
ID_MAP = PRIVATE / "id_map.csv"

# --- config files ------------------------------------------------------------
CATEGORIES_YAML = CONFIG / "categories.yaml"
CODEBOOK_YAML = CONFIG / "codebook.yaml"
FINGERPRINTS_YAML = CONFIG / "fingerprints.yaml"
KEYWORDS_YAML = CONFIG / "keywords.yaml"
EXPECTATIONS_YAML = CONFIG / "expectations.yaml"
SCREENING_YAML = CONFIG / "screening.yaml"
CAPTURE_YAML = CONFIG / "capture.yaml"
POLICY_YAML = CONFIG / "policy.yaml"

# --- committed data artefacts ------------------------------------------------
FRAME_CSV = FRAME_DIR / "frame.csv"
SCREENING_CSV = FRAME_DIR / "screening.csv"
SAMPLE_CSV = SAMPLE_DIR / "sample.csv"
RESERVE_CSV = SAMPLE_DIR / "reserve.csv"
STRATA_CSV = SAMPLE_DIR / "strata_table.csv"
SUBSTITUTIONS_CSV = SAMPLE_DIR / "substitutions.csv"
SEED_TXT = SAMPLE_DIR / "seed.txt"
COPPA_REVIEW_CSV = SAMPLE_DIR / "coppa_review.csv"
PRIVACY_LABELS_CSV = LABELS_DIR / "privacy_labels.csv"
LABEL_META_CSV = LABELS_DIR / "label_meta.csv"
SESSION_LOG_CSV = SESSIONS_DIR / "session_log.csv"
TRIPLES_CSV = CODING_DIR / "triples.csv"
CODES_CSV = CODING_DIR / "codes.csv"
CODING_LOG_CSV = CODING_DIR / "coding_log.csv"
AGREEMENT_JSON = GROUNDTRUTH_DIR / "agreement.json"
STATIC_SCAN_CSV = DATA / "static" / "static_scan.csv"
STATIC_CODES_CSV = CODING_DIR / "static_codes.csv"
POLICY_FETCH_CSV = POLICIES_DIR / "policy_fetch.csv"
POLICY_CODES_CSV = POLICIES_DIR / "policy_codes.csv"

# --- protocol documents ------------------------------------------------------
CODEBOOK_MD = PROTOCOL / "codebook.md"
EVIDENCE_TAXONOMY_MD = PROTOCOL / "evidence_taxonomy.md"
INCLUSION_CRITERIA_MD = PROTOCOL / "inclusion_criteria.md"
INTERACTION_SCRIPT_MD = PROTOCOL / "interaction_script.md"
ENUMERATION_PROCEDURE_MD = PROTOCOL / "enumeration_procedure.md"

NUMBERS_MD = OUTPUTS / "numbers.md"

# mitmproxy runs from its own venv; see requirements-mitm.txt
MITMDUMP = ROOT / ".venv-mitm" / "bin" / "mitmdump"

# have to exist, must never be committed
GITIGNORED_DIRS = (PRIVATE, CAPTURES)


def session_dir(app_id: str) -> Path:
    """Capture directory for one interaction session (gitignored)."""
    return CAPTURES / app_id


def ensure_dirs() -> None:
    """Create every directory the pipeline writes to."""
    for d in (
        FRAME_DIR, SAMPLE_DIR, LABELS_DIR, SESSIONS_DIR, CODING_DIR, POLICIES_DIR,
        OUTPUTS, PRIVATE, CAPTURES, CACHE_ITUNES, CACHE_APPSTORE,
        POLICIES, DESCRIPTIONS,
    ):
        d.mkdir(parents=True, exist_ok=True)
