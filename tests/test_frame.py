"""Keyword screening and the screening-sheet validator."""

import pytest

from audit.frame import (CONFIRM_COLS, compute_flags, draw_screening_subsample,
                         match_keywords)


class TestMatchKeywords:
    """Word boundaries, not naive substrings.

    An earlier version matched the padded strings "ai " and " ai", which hit
    "Thai", "aid", "air" and "aim" and pulled ~65 non-AI apps into the pool.
    """

    @pytest.mark.parametrize("text", [
        "Thai food delivery", "First aid kit", "Air quality monitor",
        "Take aim and shoot", "Repair your photos", "Detailed reports",
    ])
    def test_does_not_match_ai_inside_words(self, text):
        assert match_keywords(text, ["ai"]) == []

    @pytest.mark.parametrize("text", [
        "AI assistant", "Powered by AI", "ai-powered editor", "The A.I. future",
        "(AI)", "AI, simply",
    ])
    def test_matches_ai_as_a_word(self, text):
        assert match_keywords(text, ["ai"]) or match_keywords(text, ["a.i."])

    def test_case_insensitive(self):
        assert match_keywords("ChatGPT and GPT-4", ["gpt", "chatgpt"]) == ["gpt", "chatgpt"]

    def test_preserves_config_order_and_dedupes(self):
        got = match_keywords("ai ai gpt", ["gpt", "ai", "gpt"])
        assert got == ["gpt", "ai"]

    def test_punctuation_keywords_still_match(self):
        assert match_keywords("only $9/month", ["/month"]) == ["/month"]

    def test_empty_text(self):
        assert match_keywords("", ["ai"]) == []


KW = {
    "ai_feature_keywords": ["ai", "gpt"],
    "on_device_claim_keywords": ["on-device", "offline"],
    "ambiguous_processing_keywords": ["privacy-first", "private cloud compute"],
    "subscription_keywords": ["subscription"],
    "provider_mention_keywords": ["openai"],
    "english_language_codes": ["EN"],
    "young_content_ratings": ["4+", "9+"],
}


def rec(**kw):
    base = dict(trackName="Thing", description="", price=0.0, formattedPrice="Free",
                languageCodesISO2A=["EN"], contentAdvisoryRating="12+")
    base.update(kw)
    return base


class TestComputeFlags:
    def test_auto_screen_pass_requires_free_english_and_ai(self):
        assert compute_flags(rec(description="An AI assistant"), KW).auto_screen_pass

    def test_paid_app_fails(self):
        f = compute_flags(rec(description="An AI assistant", price=4.99,
                              formattedPrice="$4.99"), KW)
        assert not f.is_free and not f.auto_screen_pass

    def test_non_english_fails(self):
        f = compute_flags(rec(description="An AI assistant", languageCodesISO2A=["JA"]), KW)
        assert not f.has_english and not f.auto_screen_pass

    def test_no_ai_mention_fails(self):
        assert not compute_flags(rec(description="A calculator"), KW).auto_screen_pass

    def test_subscription_is_recorded_not_excluding(self):
        """I4 has no metadata answer, so a paywall hint must never auto-exclude."""
        f = compute_flags(rec(description="AI tools, subscription required"), KW)
        assert f.subscription_gated_candidate
        assert f.auto_screen_pass

    def test_ambiguous_claim_is_separate_from_on_device(self):
        """'Privacy-first' and PCC must not land an app in the on_device stratum."""
        f = compute_flags(rec(description="AI notes, privacy-first design"), KW)
        assert f.ambiguous_processing_claim
        assert not f.on_device_claim_candidate

    def test_on_device_claim_detected(self):
        f = compute_flags(rec(description="AI runs on-device"), KW)
        assert f.on_device_claim_candidate and not f.ambiguous_processing_claim

    def test_matches_are_recorded_as_evidence(self):
        f = compute_flags(rec(description="AI and GPT inside"), KW)
        assert f.ai_feature_matches == ["ai", "gpt"]

    @pytest.mark.parametrize("rating,expected", [("4+", True), ("9+", True),
                                                 ("12+", False), ("17+", False)])
    def test_coppa_candidate_flag(self, rating, expected):
        assert compute_flags(rec(description="AI", contentAdvisoryRating=rating),
                             KW).kids_or_young_rating is expected


class TestScreeningSubsample:
    @staticmethod
    def pool(n_per_cell=40):
        rows, i = [], 0
        for cat in ("Productivity", "Utilities", "Lifestyle"):
            for scale in ("large", "small"):
                for _ in range(n_per_cell):
                    i += 1
                    rows.append({"frame_id": f"FRAME-{i:04d}", "primary_genre": cat,
                                 "dev_scale": scale, "auto_screen_pass": True})
        return rows

    def test_draws_requested_size(self):
        assert len(draw_screening_subsample(self.pool(), 100, 20260915)) == 100

    def test_deterministic(self):
        p = self.pool()
        assert draw_screening_subsample(p, 100, 1) == draw_screening_subsample(p, 100, 1)

    def test_seed_changes_draw(self):
        p = self.pool()
        assert draw_screening_subsample(p, 100, 1) != draw_screening_subsample(p, 100, 2)

    def test_covers_every_category(self):
        p = self.pool()
        picked = draw_screening_subsample(p, 30, 20260915)
        cats = {r["primary_genre"] for r in p if r["frame_id"] in picked}
        assert cats == {"Productivity", "Utilities", "Lifestyle"}

    def test_returns_whole_pool_when_smaller_than_n(self):
        p = self.pool(2)
        assert len(draw_screening_subsample(p, 1000, 1)) == len(p)

    def test_ignores_non_passing_rows(self):
        p = self.pool(5)
        p.append({"frame_id": "FRAME-9999", "primary_genre": "Utilities",
                  "dev_scale": "small", "auto_screen_pass": False})
        assert "FRAME-9999" not in draw_screening_subsample(p, 1000, 1)


def test_subsample_size_is_derived_from_the_sample_target():
    from audit.frame import MIN_YIELD, SCREEN_N
    from audit.schemas import N_RESERVE, N_SAMPLE
    assert (N_SAMPLE, N_RESERVE) == (40, 15)
    assert SCREEN_N == 200
    assert SCREEN_N * MIN_YIELD >= N_SAMPLE + N_RESERVE


def test_confirm_columns_are_the_documented_six():
    assert set(CONFIRM_COLS) == {
        "confirm_free", "confirm_english", "confirm_ai_feature",
        "confirm_ai_usable_unpaid", "confirm_on_device_claim", "confirm_include",
    }


class TestDeterminism:
    """A rebuild has to produce the same bytes, or the frame isn't reproducible.

    Skipped when there's no local cache, since the cache lives in private/ and
    isn't committed.
    """

    @pytest.fixture(autouse=True)
    def _needs_cache(self):
        from audit import paths
        if not paths.FRAME_CSV.exists() or not list(paths.CACHE_ITUNES.rglob("*.json")):
            pytest.skip("no cached frame build on this machine")

    def test_collected_at_comes_from_the_cache_not_the_clock(self):
        """collected_at used to fall back to now(), which broke byte-equality."""
        from audit.util import read_csv
        from audit import paths
        rows = read_csv(paths.FRAME_CSV)
        stamps = {r["collected_at"] for r in rows if r["collected_at"]}
        assert stamps, "no collected_at values recorded"
        # one timestamp per fetch, so far fewer distinct stamps than rows
        assert len(stamps) < len(rows) / 10

    def test_rebuild_is_byte_identical(self, tmp_path, monkeypatch):
        """Rebuilds into a temp dir from the real cache, never over the real files.

        An earlier version rebuilt in place, which would have erased any screening
        decisions and the private worksheet on every test run.
        """
        from audit import paths
        from audit.frame import IMPORT_COLS, build
        from audit.util import read_csv
        real = {"frame": paths.FRAME_CSV, "screening": paths.SCREENING_CSV,
                "subsample": paths.FRAME_DIR / "subsample.json"}
        for name in ("FRAME_DIR", "PRIVATE", "DESCRIPTIONS"):
            monkeypatch.setattr(paths, name, tmp_path / name.lower())
        monkeypatch.setattr(paths, "FRAME_CSV", tmp_path / "frame_dir" / "frame.csv")
        monkeypatch.setattr(paths, "SCREENING_CSV", tmp_path / "frame_dir" / "screening.csv")
        monkeypatch.setattr(paths, "ID_MAP", tmp_path / "private" / "id_map.csv")
        monkeypatch.setattr(paths, "ENUMERATION_PROCEDURE_MD", tmp_path / "procedure.md")
        assert build(offline=True) == 0
        assert paths.FRAME_CSV.read_bytes() == real["frame"].read_bytes()
        # subsample membership comes from the recorded draws (subsample.json),
        # not from today's keywords, once a revision has added a supplement
        later = set(IMPORT_COLS) | {"prefilter_tier", "prefilter_reason",
                                    "decision_source", "decision_confidence",
                                    "screening_subsample"}
        strip = lambda rows: [{k: v for k, v in r.items() if k not in later} for r in rows]
        assert strip(read_csv(paths.SCREENING_CSV)) == strip(read_csv(real["screening"]))


def test_build_refuses_to_overwrite_screening_decisions(tmp_path, monkeypatch):
    from audit import paths
    from audit.frame import build
    from audit.schemas import COLUMNS
    from audit.util import write_csv
    monkeypatch.setattr(paths, "PRIVATE", tmp_path)
    monkeypatch.setattr(paths, "SCREENING_CSV", tmp_path / "screening.csv")
    write_csv(paths.SCREENING_CSV, [{"frame_id": "FRAME-001", "confirm_include": "true"}],
              COLUMNS["screening"])
    before = paths.SCREENING_CSV.read_bytes()
    assert build(offline=True) == 1
    assert paths.SCREENING_CSV.read_bytes() == before


class TestDelisted:
    """X8 leaves the criteria blank: nobody can judge an app that is gone."""

    def test_x8_with_blank_criteria_is_complete(self):
        from audit.frame import _is_complete, row_problems
        r = {"confirm_include": "false", "screening_notes": "X8 delisted (App Store 404)"}
        assert row_problems(r) == [] and _is_complete(r)

    def test_blank_criteria_without_x8_are_still_unscreened(self):
        from audit.frame import _is_complete, row_problems
        r = {"confirm_include": "false", "screening_notes": "X4"}
        assert row_problems(r) and not _is_complete(r)

    def test_x8_rows_never_enter_the_sample(self):
        from audit.frame import INCLUSION_CONFIRM_COLS
        r = {"confirm_include": "false", "screening_notes": "X8"}
        assert not all(r.get(c) == "true" for c in INCLUSION_CONFIRM_COLS)


class TestStemKeywords:
    @pytest.mark.parametrize("text", ["Transcribe meetings", "it transcribes audio",
                                      "live transcription", "transcripts in seconds"])
    def test_trailing_star_matches_any_ending(self, text):
        assert match_keywords(text, ["transcri*"]) == ["transcri*"]

    def test_still_anchored_at_the_start(self):
        assert match_keywords("untranscribed", ["transcri*"]) == []

    def test_plain_keywords_keep_their_closing_boundary(self):
        assert match_keywords("live transcription", ["transcribe"]) == []


def test_reflag_keeps_decisions_and_supplements_at_the_same_rate(tmp_path, monkeypatch):
    import json
    from audit import frame, paths
    from audit.schemas import COLUMNS
    from audit.util import read_csv, write_csv
    monkeypatch.setattr(paths, "SCREENING_CSV", tmp_path / "screening.csv")
    monkeypatch.setattr(paths, "ID_MAP", tmp_path / "id_map.csv")
    monkeypatch.setattr(paths, "FRAME_DIR", tmp_path)
    monkeypatch.setattr(paths, "DESCRIPTIONS", tmp_path)
    kw = dict(KW, ai_feature_keywords=["ai", "ocr"])
    monkeypatch.setattr(frame, "load_configs", lambda: ({}, kw))
    descs = {1: "An AI assistant", 2: "Scan receipts with OCR", 3: "A calculator",
             4: "OCR for notes", 5: "AI chat"}
    monkeypatch.setattr(frame, "enumerate_apps",
                        lambda *a, **k: {t: rec(description=d) for t, d in descs.items()})
    rows = [{"frame_id": f"FRAME-00{t}", "primary_genre": "Utilities", "dev_scale": "small",
             "auto_screen_pass": "true" if t in (1, 5) else "false",
             "screening_subsample": "true" if t == 1 else "false"} for t in descs]
    rows[0].update(confirm_include="true", decision_source="human")
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"])
    write_csv(paths.ID_MAP, [{"frame_id": f"FRAME-00{t}", "trackId": t} for t in descs],
              ("frame_id", "trackId"))

    assert frame.reflag(seed=5, keywords_commit="abc123") == 0
    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by["FRAME-001"]["decision_source"] == "human" and by["FRAME-001"]["confirm_include"] == "true"
    assert by["FRAME-002"]["auto_screen_pass"] == "true" and by["FRAME-002"]["ai_feature_matches"] == "ocr"
    assert by["FRAME-003"]["auto_screen_pass"] == "false"
    meta = json.loads((tmp_path / "subsample.json").read_text())["supplement"]
    # 2 newly passing, original rate 1 of 2 -> 1 drawn
    assert meta["newly_passing"] == 2 and meta["n"] == 1 and meta["sampling_rate"] == "1/2"
    assert meta["frame_ids"][0] in ("FRAME-002", "FRAME-004")
    assert by[meta["frame_ids"][0]]["screening_subsample"] == "true"
    assert (tmp_path / "FRAME-002.txt").read_text() == "Scan receipts with OCR"


def test_reflag_refuses_a_revision_that_drops_apps(tmp_path, monkeypatch):
    from audit import frame, paths
    from audit.schemas import COLUMNS
    from audit.util import write_csv
    monkeypatch.setattr(paths, "SCREENING_CSV", tmp_path / "screening.csv")
    monkeypatch.setattr(paths, "ID_MAP", tmp_path / "id_map.csv")
    monkeypatch.setattr(frame, "load_configs", lambda: ({}, dict(KW, ai_feature_keywords=["gpt"])))
    monkeypatch.setattr(frame, "enumerate_apps", lambda *a, **k: {1: rec(description="An AI assistant")})
    write_csv(paths.SCREENING_CSV, [{"frame_id": "FRAME-001", "auto_screen_pass": "true"}],
              COLUMNS["screening"])
    write_csv(paths.ID_MAP, [{"frame_id": "FRAME-001", "trackId": 1}], ("frame_id", "trackId"))
    before = paths.SCREENING_CSV.read_bytes()
    assert frame.reflag(seed=5, keywords_commit="abc") == 1
    assert paths.SCREENING_CSV.read_bytes() == before
