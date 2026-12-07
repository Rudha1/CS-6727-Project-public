"""Privacy Label parsing.

Fixtures are SYNTHETIC HTML replicating the structure verified against real
App Store pages on 2026-09-20. Real page HTML is deliberately not committed:
it carries app names, and the study's pseudonymity rule applies to fixtures
too. The Svelte class hashes below are invented on purpose - the parser must
ignore them, since Apple changes them on every redeploy.
"""

import pytest

from audit.labels import parse_privacy_label
from audit.schemas import LabelRow

H = "svelte-zz99xx"   # a deliberately wrong hash


def section(label, inner, detail=True):
    cls = f"container {H}" + (" is-detail-view" if detail else "")
    return f'<div aria-label="{label}" class="{cls}"><h3 class="{H}">{label}</h3>{inner}</div>'


def purpose(name, categories):
    body = "".join(
        f'<li class="purpose-category {H}">'
        f'<span class="category-icon-container {H}"><svg viewBox="0 0 1 1"><path d="M0 0"/></svg></span>'
        f'<span class="category-title {H}">{cat}</span>'
        f'<ul class="privacy-data-types {H}">' + "".join(f'<li class="{H}">{t}</li>' for t in types)
        + "</ul></li>"
        for cat, types in categories
    )
    return f'<section class="purpose-section {H}"><h4>{name}</h4>{body}</section>'


FULL = section("Data Linked to You",
               purpose("App Functionality", [("User Content", ["Photos or Videos", "Audio Data"]),
                                             ("Identifiers", ["User ID"])])
               + purpose("Analytics", [("Diagnostics", ["Crash Data"])]))

TRACK = section("Data Used to Track You",
                f'<ul class="{H}"><li class="{H}">'
                f'<span class="category-icon-container {H}"><svg><path d="M0 0"/></svg></span>'
                f' Identifiers </li><li class="{H}"> Usage Data </li></ul>')

NOT_COLLECTED = section("Data Not Collected",
                        f'<p class="{H}">The developer does not collect any data from this app.</p>')


class TestStructure:
    def test_parses_section_purpose_category_type(self):
        p = parse_privacy_label(FULL)
        assert p.found_privacy_section
        assert not p.warnings
        assert {(r["section"], r["purpose"], r["data_category"], r["data_type"]) for r in p.rows} == {
            ("data_linked_to_you", "App Functionality", "User Content", "Photos or Videos"),
            ("data_linked_to_you", "App Functionality", "User Content", "Audio Data"),
            ("data_linked_to_you", "App Functionality", "Identifiers", "User ID"),
            ("data_linked_to_you", "Analytics", "Diagnostics", "Crash Data"),
        }

    def test_ignores_svelte_class_hashes(self):
        """Apple changes these on every redeploy; matching on them would rot."""
        mutated = FULL.replace(H, "svelte-deadbeef")
        assert len(parse_privacy_label(mutated).rows) == len(parse_privacy_label(FULL).rows)

    def test_track_you_lists_categories_only(self):
        """Apple's tracking section has no purposes and no data types."""
        p = parse_privacy_label(TRACK)
        assert not p.warnings
        assert {(r["data_category"], r["data_type"], r["purpose"]) for r in p.rows} == {
            ("Identifiers", "", ""), ("Usage Data", "", ""),
        }

    def test_data_not_collected(self):
        p = parse_privacy_label(NOT_COLLECTED)
        assert len(p.rows) == 1
        r = p.rows[0]
        assert r["section"] == "data_not_collected"
        assert not (r["data_category"] or r["data_type"] or r["purpose"])

    def test_multiple_sections(self):
        p = parse_privacy_label(f"<html><body>{TRACK}{FULL}</body></html>")
        assert {r["section"] for r in p.rows} == {"data_used_to_track_you", "data_linked_to_you"}

    def test_prefers_detail_view_over_summary(self):
        """Apple renders each section twice; the summary lacks purposes."""
        summary = section("Data Linked to You",
                          f'<li class="purpose-category {H}">'
                          f'<span class="category-title {H}">User Content</span>'
                          f'<ul class="privacy-data-types {H}"><li>Photos or Videos</li></ul></li>',
                          detail=False)
        p = parse_privacy_label(summary + FULL)
        assert all(r["purpose"] for r in p.rows), "detail view should supply purposes"

    def test_deduplicates(self):
        p = parse_privacy_label(FULL + FULL)
        assert len(p.rows) == len(parse_privacy_label(FULL).rows)


class TestVocabulary:
    def test_typographic_apostrophe_is_normalised(self):
        """Apple renders Developer’s with U+2019; the vocabulary uses U+0027."""
        html = section("Data Linked to You",
                       purpose("Developer’s Advertising or Marketing",
                               [("Identifiers", ["Device ID"])]))
        p = parse_privacy_label(html)
        assert not p.warnings
        assert p.rows[0]["purpose"] == "Developer's Advertising or Marketing"

    def test_out_of_vocabulary_type_is_rejected_with_a_warning(self):
        html = section("Data Linked to You",
                       purpose("App Functionality", [("User Content", ["Telepathic Data"])]))
        p = parse_privacy_label(html)
        assert p.rows == []
        assert any("out-of-vocabulary" in w for w in p.warnings)

    def test_unknown_purpose_is_rejected(self):
        html = section("Data Linked to You",
                       purpose("Vibes", [("User Content", ["Audio Data"])]))
        p = parse_privacy_label(html)
        assert p.rows == []
        assert any("unknown purpose" in w for w in p.warnings)

    def test_category_is_corrected_to_apples_mapping(self):
        """If the page mislabels a type's category, Apple's mapping wins."""
        html = section("Data Linked to You",
                       purpose("App Functionality", [("Identifiers", ["Photos or Videos"])]))
        p = parse_privacy_label(html)
        assert p.rows[0]["data_category"] == "User Content"
        assert any("Apple places it in" in w for w in p.warnings)

    def test_every_parsed_row_validates(self):
        for html in (FULL, TRACK, NOT_COLLECTED):
            for r in parse_privacy_label(html).rows:
                LabelRow(app_id="APP-01", **r).check_consistent()


class TestAbsentAndFailure:
    def test_label_absent_is_distinct_from_not_collected(self):
        """An app with no label made no claim; it cannot be a contrary disclosure."""
        html = '<section aria-label="App Privacy"><h2>App Privacy</h2></section>'
        p = parse_privacy_label(html)
        assert p.label_absent is True
        assert p.found_privacy_section is False
        assert p.rows == []

    def test_unrelated_page_is_not_label_absent(self):
        p = parse_privacy_label("<html><body><p>nothing here</p></body></html>")
        assert p.label_absent is False
        assert any("no privacy-label section" in w for w in p.warnings)

    def test_not_collected_alongside_other_sections_warns(self):
        p = parse_privacy_label(NOT_COLLECTED + FULL)
        assert any("alongside" in w for w in p.warnings)

    def test_empty_input(self):
        p = parse_privacy_label("")
        assert p.rows == [] and not p.found_privacy_section


class TestPolicyUrl:
    def test_finds_external_privacy_policy_link(self):
        html = FULL + '<a href="https://example.com/privacy" aria-label="Privacy Policy">Privacy Policy</a>'
        assert parse_privacy_label(html).privacy_policy_url == "https://example.com/privacy"

    def test_ignores_apple_owned_links(self):
        html = FULL + '<a href="https://www.apple.com/legal/privacy/">Privacy Policy</a>'
        assert parse_privacy_label(html).privacy_policy_url == ""


def test_scrape_finds_a_provider_named_only_in_the_listing(tmp_path, monkeypatch):
    """The listing is saved as FRAME-xxx.txt; looking it up by APP-xx found nothing,
    so ai_mention_in_listing was false for every app."""
    from audit import labels, paths
    from audit.util import read_csv, write_csv
    for name in ("SAMPLE_CSV", "PRIVACY_LABELS_CSV", "LABEL_META_CSV"):
        monkeypatch.setattr(paths, name, tmp_path / f"{name}.csv")
    monkeypatch.setattr(paths, "ID_MAP", tmp_path / "id_map.csv")
    monkeypatch.setattr(paths, "DESCRIPTIONS", tmp_path / "descriptions")
    paths.DESCRIPTIONS.mkdir()
    write_csv(paths.SAMPLE_CSV, [{"app_id": "APP-01", "frame_id": "FRAME-123"}],
              ("app_id", "frame_id"))
    write_csv(paths.ID_MAP, [{"frame_id": "FRAME-123", "trackId": "42"}], ("frame_id", "trackId"))
    (paths.DESCRIPTIONS / "FRAME-123.txt").write_text("Chat with an assistant powered by OpenAI.")

    class Client:
        n_network = n_cached = 0

        def fetched_at(self, tid):
            return "2026-10-20T21:00:00Z"

        def product_page(self, tid):
            assert tid == "42"
            return '<div aria-label="App Privacy">App Privacy</div>', 200, True

    assert labels.scrape(client=Client()) == 0
    meta = read_csv(paths.LABEL_META_CSV)[0]
    assert meta["ai_mention_in_listing"] == "true"
    assert meta["ai_mention_matches"] == "openai"
    assert meta["retrieved_at"] == "2026-10-20T21:00:00Z", "the page's fetch time, not the scrape's"
