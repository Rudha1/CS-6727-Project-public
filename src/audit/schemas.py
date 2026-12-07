"""Apple's label vocabulary and the column order of every committed CSV.

The vocabulary comes from Apple's App Privacy Details page: four sections, six
purposes, 14 categories, 32 types. Keeping it here means a bad label row gets
rejected by labels-validate, and the coder can't invent a data type the label
has no way to express.

COLUMNS fixes the on-disk format, so changing an entry is a schema migration.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

# =============================================================================
# Apple App Privacy Details vocabulary
# =============================================================================

# The four label sections, in Apple's display order.
SECTIONS: tuple[str, ...] = (
    "data_used_to_track_you",
    "data_linked_to_you",
    "data_not_linked_to_you",
    "data_not_collected",
)

# Human-readable section headings as rendered on the App Store product page,
# used to map scraped text back onto `SECTIONS`.
SECTION_HEADINGS: dict[str, str] = {
    "Data Used to Track You": "data_used_to_track_you",
    "Data Linked to You": "data_linked_to_you",
    "Data Not Linked to You": "data_not_linked_to_you",
    "Data Not Collected": "data_not_collected",
}

# Apple's data categories -> the data types permitted within each.
DATA_TYPES: dict[str, tuple[str, ...]] = {
    "Contact Info": (
        "Name", "Email Address", "Phone Number", "Physical Address",
        "Other User Contact Info",
    ),
    "Health & Fitness": ("Health", "Fitness"),
    "Financial Info": ("Payment Info", "Credit Info", "Other Financial Info"),
    "Location": ("Precise Location", "Coarse Location"),
    "Sensitive Info": ("Sensitive Info",),
    "Contacts": ("Contacts",),
    "User Content": (
        "Emails or Text Messages", "Photos or Videos", "Audio Data",
        "Gameplay Content", "Customer Support", "Other User Content",
    ),
    "Browsing History": ("Browsing History",),
    "Search History": ("Search History",),
    "Identifiers": ("User ID", "Device ID"),
    "Purchases": ("Purchase History",),
    "Usage Data": ("Product Interaction", "Advertising Data", "Other Usage Data"),
    "Diagnostics": ("Crash Data", "Performance Data", "Other Diagnostic Data"),
    "Other Data": ("Other Data Types",),
}

DATA_CATEGORIES: tuple[str, ...] = tuple(DATA_TYPES)
ALL_DATA_TYPES: frozenset[str] = frozenset(t for ts in DATA_TYPES.values() for t in ts)

# Reverse index, for validating a (category, type) pair or inferring the
# category from a scraped type. Types are unique across categories in Apple's
# current vocabulary; the assertion below keeps that assumption honest.
TYPE_TO_CATEGORY: dict[str, str] = {}
for _cat, _types in DATA_TYPES.items():
    for _t in _types:
        assert _t not in TYPE_TO_CATEGORY, f"ambiguous data type {_t!r}"
        TYPE_TO_CATEGORY[_t] = _cat

# Apple's six declared purposes.
PURPOSES: tuple[str, ...] = (
    "Third-Party Advertising",
    "Developer's Advertising or Marketing",
    "Analytics",
    "Product Personalization",
    "App Functionality",
    "Other Purposes",
)


def normalize_apostrophes(s: str) -> str:
    """Fold typographic apostrophes to ASCII.

    Apple renders "Developer’s Advertising or Marketing" with U+2019 while the
    vocabulary here uses U+0027. Comparing them raw rejects a real purpose on every
    app that declares it.
    """
    return (s or "").replace("\u2019", "'").replace("\u02bc", "'").replace("\u2018", "'")


# =============================================================================
# Project vocabularies
# =============================================================================

# Endpoint buckets - the ATT boundary. Only `ai_inference` flows are judged
# against the Privacy Label and Guideline 5.1.2(i).
BUCKETS: tuple[str, ...] = ("ai_inference", "ad_attribution_broker", "first_party_infra")

# Recipient categories used in a coding triple.
RECIPIENT_CATEGORIES: tuple[str, ...] = (
    "third_party_ai_provider",     # named provider, direct (Tier 1)
    "third_party_ai_aggregator",   # OpenRouter / Together / Replicate / Groq
    "inferred_ai_via_developer",   # developer backend relaying to AI (Tier 2)
    "ad_attribution_broker",
    "first_party_infra",
)

# Three-tier evidence model.
TIERS: tuple[str, ...] = ("tier1_confirmed_direct", "tier2_inferred_relay", "tier3_unresolved")

# The five disclosure codes, least to most severe. App-level rollup takes the
# most severe triple code; `SEVERITY` is the authoritative rank and is
# mirrored in config/codebook.yaml (doctor.py asserts the two agree).
CODES: tuple[str, ...] = (
    "compliant",
    "indeterminate",
    "inadequate_ambiguous",
    "under_disclosed",
    "contrary_disclosure",
)
SEVERITY: dict[str, int] = {c: i for i, c in enumerate(CODES)}

# AI centrality - recorded, not stratified.
AI_CENTRALITY: tuple[str, ...] = ("ai_first", "ai_feature")

# Stratification levels.
DEV_SCALE: tuple[str, ...] = ("large", "small")          # split at 10,000 ratings
PROCESSING_CLAIM: tuple[str, ...] = ("on_device", "cloud_or_unstated")

# The seven in-scope App Store categories (mirrors config/categories.yaml;
# doctor.py asserts the two agree).
CATEGORY_NAMES: tuple[str, ...] = (
    "Productivity", "Photo & Video", "Education", "Health & Fitness",
    "Lifestyle", "Social Networking", "Utilities",
)

DEV_SCALE_THRESHOLD = 10_000

# Final sample and reserve sizes. Cut from 60 + 15 on 2026-10-20 when the design
# went static-first: all 40 are analysed statically, 10 of them on a device.
N_SAMPLE = 40
N_RESERVE = 15

# =============================================================================
# CSV column orders - the on-disk schema of every committed artefact
# =============================================================================

COLUMNS: dict[str, tuple[str, ...]] = {
    "frame": (
        "frame_id", "primary_genre", "price", "is_free", "user_rating_count",
        "dev_scale", "content_advisory_rating", "kids_or_young_rating",
        "language_codes", "has_english", "version", "current_version_release_date",
        "source", "collected_at",
    ),
    "screening": (
        "frame_id", "primary_genre", "price", "user_rating_count", "dev_scale",
        "content_advisory_rating", "language_codes",
        # auto flags + the substrings that produced them
        "is_free", "has_english",
        "ai_feature_candidate", "ai_feature_matches",
        "on_device_claim_candidate", "on_device_matches",
        "ambiguous_processing_claim", "ambiguous_matches",
        "subscription_gated_candidate", "subscription_matches",
        "kids_or_young_rating",
        "provider_mention_candidate", "provider_matches",
        "auto_screen_pass", "screening_subsample",
        # metadata pre-filter, see protocol/inclusion_criteria.md §6
        "prefilter_tier", "prefilter_reason",
        # filled by the screen or by hand
        "confirm_free", "confirm_english", "confirm_ai_feature",
        "confirm_ai_usable_unpaid", "confirm_on_device_claim",
        "confirm_include", "ai_centrality", "screening_notes",
        "decision_source", "decision_confidence",
    ),
    "sample": (
        "app_id", "frame_id", "primary_genre", "dev_scale", "processing_claim",
        "stratum", "user_rating_count", "content_advisory_rating",
        "coppa_candidate", "ai_centrality", "ai_centrality_justification",
        "draw_order",
    ),
    "reserve": (
        "reserve_id", "frame_id", "primary_genre", "dev_scale", "processing_claim",
        "stratum", "user_rating_count", "content_advisory_rating",
        "coppa_candidate", "ai_centrality", "ai_centrality_justification",
        "category_rank",
    ),
    "strata": (
        "stratum", "primary_genre", "dev_scale", "processing_claim",
        "frame_n", "frame_share", "allocated_n", "sample_n", "reserve_n",
    ),
    "substitutions": (
        "substituted_at", "removed_app_id", "removed_frame_id",
        "replacement_reserve_id", "replacement_frame_id",
        "same_category", "same_dev_scale", "reason", "notes",
    ),
    "privacy_labels": (
        "app_id", "section", "data_category", "data_type", "purpose",
        "source", "retrieved_at",
    ),
    "label_meta": (
        "app_id", "label_retrieved", "label_absent", "label_source", "retrieved_at",
        "privacy_policy_url_present", "label_last_updated",
        "ai_mention_in_listing", "ai_mention_source", "ai_mention_matches",
        "declares_data_not_collected", "declares_no_user_content",
        "n_label_rows", "parse_warnings",
    ),
    "session_log": (
        "app_id", "date", "device_model", "ios_version", "app_version", "start", "end", "minutes",
        "canary", "att_prompt_shown", "att_text_file", "ai_consent_shown",
        "ai_consent_text_file", "consent_timestamp", "first_ai_flow_timestamp",
        "consent_before_first_ai_call",
        # the judgement calls the coder needs; vocabularies are in
        # config/codebook.yaml under `variables`
        "disclosure_specificity", "consent_affirmativeness",
        "ai_consent_dark_patterns", "text_payload_kind",
        "on_device_claim_scope", "identifier_in_ai_request",
        "tls_failures_observed", "testable", "substitution_needed",
        # the page-level I4 judgment, checked on the device
        "ai_usable_unpaid_on_device", "notes",
    ),
    "triples": (
        "app_id", "triple_id", "data_type", "data_category",
        "recipient_category", "recipient_host", "purpose",
        "tier", "evidence", "canary_backed",
    ),
    "codes": (
        "app_id", "app_code", "app_severity", "n_triples", "tier",
        "resolved", "rules_fired",
        # pre-registered sensitivity variants, see config/codebook.yaml
        "app_code_lenient_recipient", "app_code_r10_as_inadequate",
        "coded_at",
    ),
    # static evidence: its own vocabulary, never pooled with the codebook codes
    "policy_fetch": (
        "app_id", "fetched_at", "fetch_method", "http_status", "content_type",
        "n_words", "text_sha256", "note",
    ),
    "coppa_review": (
        "app_id", "draft", "draft_model", "n_factors_drafted", "determination",
        "decision_source", "confirmed_at",
    ),
    "policy_codes": (
        "app_id", "is_app_policy", "mentions_ai", "ai_third_party", "ai_providers",
        "decision_source", "decision_confidence", "quote_check", "model", "prompt_sha",
        "coded_at", "policy_fetched_at",
    ),
    "static_codes": (
        "app_id", "evidence", "static_prediction", "signal_verified",
        "label_retrieved", "declares_data_not_collected", "declares_user_content",
        "manifest_types_not_on_label", "static_outcome", "static_confidence", "rationale",
        "policy_is_app_policy", "policy_ai_third_party", "policy_ai_providers",
        "policy_decision_source", "policy_label_outcome", "policy_label_rationale",
    ),
    "coding_log": (
        "app_id", "triple_id", "data_type", "recipient_category", "purpose",
        "rule_id", "code", "severity", "rationale", "coded_at",
    ),
}

# =============================================================================
# Row models
# =============================================================================


class LabelRow(BaseModel):
    """One declared item in an App Store Privacy Label.

    A `data_not_collected` row is the one case with no category/type/purpose:
    Apple renders it as a single statement, so those three fields are blank.
    """

    app_id: str
    section: str
    data_category: str = ""
    data_type: str = ""
    purpose: str = ""
    source: Literal["scraped", "manual"] = "scraped"
    retrieved_at: str = ""

    @field_validator("section")
    @classmethod
    def _section_ok(cls, v: str) -> str:
        if v not in SECTIONS:
            raise ValueError(f"section {v!r} not in {SECTIONS}")
        return v

    @field_validator("data_category")
    @classmethod
    def _category_ok(cls, v: str) -> str:
        if v and v not in DATA_TYPES:
            raise ValueError(f"data_category {v!r} is not an Apple data category")
        return v

    @field_validator("data_type")
    @classmethod
    def _type_ok(cls, v: str) -> str:
        if v and v not in ALL_DATA_TYPES:
            raise ValueError(f"data_type {v!r} is not an Apple data type")
        return v

    @field_validator("purpose")
    @classmethod
    def _purpose_ok(cls, v: str) -> str:
        v = normalize_apostrophes(v)
        if v and v not in PURPOSES:
            raise ValueError(f"purpose {v!r} is not an Apple purpose")
        return v

    def check_consistent(self) -> None:
        """Cross-field checks a per-field validator can't express.

        Three legal shapes, matching how Apple actually renders the label:
        data_not_collected is a bare declaration; data_used_to_track_you lists
        categories only, with no types or purposes; the two linked sections carry the
        full category + type + purpose.
        """
        if self.section == "data_not_collected":
            if self.data_category or self.data_type or self.purpose:
                raise ValueError("data_not_collected rows must have no category/type/purpose")
            return
        if self.section == "data_used_to_track_you":
            if not self.data_category:
                raise ValueError("data_used_to_track_you rows require a data_category")
            if self.data_type and TYPE_TO_CATEGORY[self.data_type] != self.data_category:
                raise ValueError(
                    f"data_type {self.data_type!r} belongs to "
                    f"{TYPE_TO_CATEGORY[self.data_type]!r}, not {self.data_category!r}"
                )
            return
        if not self.data_category or not self.data_type:
            raise ValueError(f"{self.section} rows require a data_category and data_type")
        if TYPE_TO_CATEGORY[self.data_type] != self.data_category:
            raise ValueError(
                f"data_type {self.data_type!r} belongs to "
                f"{TYPE_TO_CATEGORY[self.data_type]!r}, not {self.data_category!r}"
            )


class Triple(BaseModel):
    """An observed `(data_type, recipient_category, purpose)` coding unit."""

    app_id: str
    triple_id: str
    data_type: str
    data_category: str = ""
    recipient_category: str
    recipient_host: str = ""
    purpose: str = "App Functionality"
    tier: str
    evidence: list[str] = Field(default_factory=list)
    canary_backed: bool = False

    @field_validator("recipient_category")
    @classmethod
    def _recipient_ok(cls, v: str) -> str:
        if v not in RECIPIENT_CATEGORIES:
            raise ValueError(f"recipient_category {v!r} not in {RECIPIENT_CATEGORIES}")
        return v

    @field_validator("tier")
    @classmethod
    def _tier_ok(cls, v: str) -> str:
        if v not in TIERS:
            raise ValueError(f"tier {v!r} not in {TIERS}")
        return v


class CodedTriple(BaseModel):
    """The output of applying the codebook to one `Triple`."""

    app_id: str
    triple_id: str
    rule_id: str
    code: str
    rationale: str

    @field_validator("code")
    @classmethod
    def _code_ok(cls, v: str) -> str:
        if v not in CODES:
            raise ValueError(f"code {v!r} not in {CODES}")
        return v

    @property
    def severity(self) -> int:
        return SEVERITY[self.code]


def most_severe(codes: list[str]) -> str:
    """App-level rollup: the most severe triple code wins."""
    if not codes:
        return "indeterminate"
    return max(codes, key=lambda c: SEVERITY[c])


def dev_scale_of(user_rating_count: int | float | str | None) -> str:
    """Stratum label for developer scale, split at 10,000 ratings."""
    try:
        n = int(float(user_rating_count or 0))
    except (TypeError, ValueError):
        n = 0
    return "large" if n >= DEV_SCALE_THRESHOLD else "small"
