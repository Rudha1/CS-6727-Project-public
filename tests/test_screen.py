"""Automated screening: pre-filter tiers, the quote check, routing, replay, validation."""

from types import SimpleNamespace

import pytest

from audit import paths, screen
from audit.frame import row_problems
from audit.schemas import COLUMNS
from audit.util import read_csv, write_csv

PREFILTER = {"include_min_ai_keywords": 3, "exclude_max_ai_keywords": 1,
             "weak_ai_keywords": ["ai", "a.i."]}

PAGE_HTML = """<html><body><main>
<section class="shelf"><h1>Notes Helper</h1>
<p>Summarize your notes with AI powered by OpenAI.</p>
<p>Free to download. Three free AI summaries every day; Pro removes the limit.</p>
<p>Languages: English, Spanish</p></section>
<section class="shelf"><h2>More by Example Corp</h2><p>Kids Drawing Pad with AI stickers</p></section>
<section class="shelf"><h2>You Might Also Like</h2><p>Offline AI Journal</p></section>
<script>var hidden = "never shown";</script>
</main></body></html>"""


def j(value, quote="", why="because"):
    return {"value": value, "quote": quote, "justification": why}


def decision(**over):
    d = {
        "free": j(True, "Free to download."),
        "english": j(True, "Languages: English"),
        "ai_feature": j(True, "Summarize your notes with AI"),
        "ai_usable_unpaid": j(True, "Three free AI summaries every day"),
        "on_device_claim": j(False),
        "include": j(True),
        "exclusion_code": "none",
        "ai_centrality": {"value": "ai_feature", "quote": "Summarize your notes", "justification": "x"},
        "child_directed": {"indicators": [], "draft": "not_child_directed", "reasoning": "x"},
        "confidence": "high",
    }
    d.update(over)
    return d


# --- pre-filter --------------------------------------------------------------

@pytest.mark.parametrize("row,tier", [
    ({"ai_feature_matches": "ai|gpt|chatgpt", "provider_matches": "chatgpt"}, "auto_include"),
    ({"ai_feature_matches": "ai|gpt|chatgpt", "provider_matches": "chatgpt",
      "on_device_matches": "offline"}, "ambiguous"),
    ({"ai_feature_matches": "ai|gpt", "provider_matches": "chatgpt"}, "ambiguous"),
    ({"ai_feature_matches": "ai", "provider_matches": ""}, "auto_exclude"),
    ({"ai_feature_matches": "a.i.", "provider_matches": ""}, "auto_exclude"),
    ({"ai_feature_matches": "summarize", "provider_matches": ""}, "ambiguous"),
    ({"ai_feature_matches": "ai|prompt", "provider_matches": ""}, "ambiguous"),
])
def test_prefilter_tiers(row, tier):
    assert screen.prefilter_tier(row, PREFILTER)[0] == tier


def test_prefilter_reason_never_carries_listing_terms():
    """The reason goes into a committed CSV; the matched terms already have columns."""
    _, reason = screen.prefilter_tier(
        {"ai_feature_matches": "ai|gpt|chatgpt", "provider_matches": "chatgpt"}, PREFILTER)
    assert "chatgpt" not in reason


# --- what the model sees -----------------------------------------------------

def test_criteria_are_loaded_verbatim_from_the_protocol():
    text = screen.load_criteria()
    md = paths.INCLUSION_CRITERIA_MD.read_text()
    for head in ("## 2. Inclusion criteria", "## 3. Exclusion rules",
                 "### 4.3 Declared processing location", "### 5.1 AI centrality",
                 "### 5.2 COPPA candidate flag"):
        assert head in text
    for block in text.split("\n\n"):
        assert block in md
    assert "## 6." not in text and "## 1. Population" not in text


def test_missing_criteria_section_is_an_error():
    with pytest.raises(KeyError):
        screen.load_criteria("## 2. Inclusion criteria\nonly this\n")


def test_page_text_drops_shelves_about_other_apps():
    text = screen.page_text(PAGE_HTML)
    assert "Summarize your notes with AI" in text
    assert "Kids Drawing Pad" not in text and "Offline AI Journal" not in text
    assert "never shown" not in text


# --- the hallucination check -------------------------------------------------

class TestQuoteCheck:
    page = screen.page_text(PAGE_HTML)

    def test_verbatim_quote_passes(self):
        assert screen.quote_on_page("Three free AI summaries every day", self.page)

    def test_whitespace_case_and_typographic_quotes_are_normalised(self):
        assert screen.quote_on_page("three   FREE ai summaries\nevery day", self.page)
        page = "We don’t upload your notes"
        assert screen.quote_on_page("We don't upload your notes", page)

    def test_fabricated_quote_fails(self):
        assert not screen.quote_on_page("All processing happens on your device", self.page)

    def test_stitched_quote_fails(self):
        assert not screen.quote_on_page("Summarize your notes ... every day", self.page)

    def test_quote_from_another_apps_shelf_fails(self):
        assert not screen.quote_on_page("Kids Drawing Pad", self.page)

    def test_every_field_is_checked(self):
        d = decision(on_device_claim=j(True, "runs entirely offline"))
        d["child_directed"]["indicators"] = [{"factor": "animated characters",
                                              "quote": "cartoon friends"}]
        assert screen.quote_failures(d, self.page) == ["on_device_claim", "child_directed[0]"]

    def test_empty_quote_is_not_a_failure(self):
        assert screen.quote_failures(decision(), self.page) == []


# --- routing -------------------------------------------------------------------

def test_consistent_decision_stands_and_passes_the_validator():
    rec = {"decision": decision(), "quote_failures": []}
    assert screen.route_reasons(rec, "ambiguous") == []
    assert row_problems(screen.to_row(decision())) == []


def test_exclusion_row_is_valid_and_carries_no_model_text():
    d = decision(include=j(False), ai_usable_unpaid=j(False, "Pro removes the limit"),
                 exclusion_code="X3")
    row = screen.to_row(d)
    assert row["screening_notes"] == "X3 (llm)" and row["ai_centrality"] == ""
    assert row_problems(row) == []


@pytest.mark.parametrize("rec,tier,needle", [
    ({"decision": decision(confidence="low"), "quote_failures": []}, "ambiguous", "low confidence"),
    ({"decision": decision(), "quote_failures": ["ai_feature"]}, "ambiguous", "quote not on page"),
    ({"decision": decision(ai_usable_unpaid=j(False)), "quote_failures": []}, "ambiguous",
     "confirm_include=true but"),
    ({"decision": decision(include=j(False)), "quote_failures": []}, "ambiguous",
     "no exclusion code"),
    ({"decision": decision(ai_feature=j(False), include=j(False), exclusion_code="X4"),
      "quote_failures": []}, "auto_include", "disagrees with the pre-filter"),
    ({"decision": None, "error": "stop_reason=max_tokens"}, "ambiguous", "no usable decision"),
    ({"decision": decision(include=j(False), on_device_claim=j(True, "runs on your device"),
                           exclusion_code="X5"), "quote_failures": []}, "ambiguous",
     "X5 needs on-device verification"),
])
def test_routing(rec, tier, needle):
    reasons = screen.route_reasons(rec, tier)
    assert any(needle in r for r in reasons), reasons


# --- make screen-auto end to end ----------------------------------------------

class FakeClient:
    def __init__(self, answers):
        self.answers = answers
        self.calls = 0
        self.messages = self

    def parse(self, **kw):
        self.calls += 1
        assert kw["output_format"] is screen.Decision
        assert "<criteria>" in kw["messages"][0]["content"]
        assert "## 2. Inclusion criteria" in kw["messages"][0]["content"]
        d = self.answers[self.calls - 1]
        return SimpleNamespace(parsed_output=screen.Decision(**d), stop_reason="end_turn",
                               model=kw["model"], _request_id=f"req_{self.calls}",
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=200))


class FakeStore:
    n_network, n_cached = 0, 0

    def product_page(self, tid):
        return PAGE_HTML, 200, True


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    import yaml
    cfg = yaml.safe_load(paths.SCREENING_YAML.read_text())
    cfg["prefilter"] = dict(PREFILTER)  # pinned: the study's thresholds can change
    monkeypatch.setattr(screen, "load_config", lambda: cfg)
    monkeypatch.setattr(paths, "FRAME_DIR", tmp_path / "frame")
    monkeypatch.setattr(paths, "SCREENING_CSV", tmp_path / "frame" / "screening.csv")
    monkeypatch.setattr(paths, "PRIVATE", tmp_path / "private")
    monkeypatch.setattr(paths, "ID_MAP", tmp_path / "private" / "id_map.csv")
    monkeypatch.setattr(paths, "DESCRIPTIONS", tmp_path / "private" / "descriptions")
    rows = []
    specs = [("FRAME-001", "ai|gpt|chatgpt", "chatgpt"), ("FRAME-002", "ai|summarize", ""),
             ("FRAME-003", "ai", ""), ("FRAME-004", "ai|prompt", "")]
    for fid, ai, prov in specs:
        rows.append({"frame_id": fid, "primary_genre": "Productivity", "is_free": "true",
                     "has_english": "true", "ai_feature_matches": ai, "provider_matches": prov,
                     "auto_screen_pass": "true", "screening_subsample": "true"})
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])
    write_csv(paths.ID_MAP, [{"frame_id": f, "trackId": str(i)} for i, (f, _, _) in enumerate(specs)],
              ("frame_id", "trackId", "trackName", "bundleId", "sellerName", "trackViewUrl"))
    return tmp_path


def test_screen_auto_decides_routes_and_replays(workspace, monkeypatch):
    assert screen.run_prefilter() == 0
    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by["FRAME-003"]["decision_source"] == "prefilter"
    assert by["FRAME-003"]["confirm_include"] == "false"

    answers = [decision(), decision(confidence="low"), decision()]
    client = FakeClient(answers)
    assert screen.run_auto(client=client, store=FakeStore()) == 0
    assert client.calls == 3

    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by["FRAME-001"]["decision_source"] == "prefilter+llm"
    assert by["FRAME-002"]["decision_source"] == "routed"
    assert by["FRAME-002"]["confirm_include"] == ""
    assert by["FRAME-004"]["decision_source"] == "llm"
    assert by["FRAME-004"]["decision_confidence"] == "high"

    ws = read_csv(screen.worksheet_path())
    assert [w["frame_id"] for w in ws] == ["FRAME-002"]
    assert "low confidence" in ws[0]["routed_because"]

    import json
    run = json.loads(screen.run_json().read_text())
    assert run["model"] == "claude-haiku-5-5" and run["prompt_version"] == screen.PROMPT_VERSION
    assert run["prompt_sha"] == screen.prompt_sha(screen.load_criteria())
    assert run["n_classified"] == 3 and run["input_tokens"] == 3000
    first = screen.run_json().read_bytes()

    again = FakeClient([])
    assert screen.run_auto(client=again, store=FakeStore()) == 0
    assert again.calls == 0, "a re-run must replay stored decisions, not ask again"
    assert screen.run_json().read_bytes() == first


@pytest.mark.parametrize("source", ["human", "draft+human"])
def test_human_decisions_are_never_overwritten(workspace, source):
    assert screen.run_prefilter() == 0
    rows = read_csv(paths.SCREENING_CSV)
    for r in rows:
        if r["frame_id"] == "FRAME-004":
            r.update(screen.to_row(decision(include=j(False), exclusion_code="X6")))
            r["decision_source"] = source
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])
    client = FakeClient([decision(), decision()])
    assert screen.run_auto(client=client, store=FakeStore()) == 0
    assert client.calls == 2
    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by["FRAME-004"]["decision_source"] == source
    assert by["FRAME-004"]["screening_notes"] == "X6 (llm)"
    assert screen.run_prefilter() == 0
    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by["FRAME-004"]["decision_source"] == source


def test_missing_key_fetches_but_does_not_classify(workspace, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert screen.run_prefilter() == 0
    assert screen.run_auto(store=FakeStore()) == 1
    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by["FRAME-001"]["decision_source"] == ""


# --- validation ----------------------------------------------------------------

def pairs(n_agree, n_llm_inc_human_exc, n_llm_exc_human_inc=0):
    inc = {"confirm_free": "true", "confirm_english": "true", "confirm_ai_feature": "true",
           "confirm_ai_usable_unpaid": "true", "confirm_on_device_claim": "false",
           "confirm_include": "true", "ai_centrality": "ai_feature"}
    exc = dict(inc, confirm_ai_usable_unpaid="false", confirm_include="false", ai_centrality="")
    return ([(inc, dict(inc))] * n_agree + [(inc, exc)] * n_llm_inc_human_exc
            + [(exc, inc)] * n_llm_exc_human_inc)


@pytest.mark.parametrize("agree,bad,branch", [
    (36, 4, "stands"),     # 90.0%: exactly at the threshold stands
    (35, 5, "revise"),     # 87.5%
    (32, 8, "revise"),     # 80.0%: exactly at the lower threshold revises
    (31, 9, "abandon"),    # 77.5%
])
def test_validation_branches(agree, bad, branch):
    res = screen.score(pairs(agree, bad), 0.90, 0.80)
    assert res["branch"] == branch
    assert res["n"] == 40


def test_validation_reports_intervals_and_confusion():
    res = screen.score(pairs(34, 4, 2), 0.90, 0.80)
    f = res["per_field"]["confirm_include"]
    assert (f["agree"], f["n"]) == (34, 40)
    assert f["ci95"][0] < 34 / 40 < f["ci95"][1]
    m = res["confusion_confirm_include"]
    assert m == {"llm_true_human_true": 34, "llm_true_human_false": 4,
                 "llm_false_human_true": 2, "llm_false_human_false": 0}
    # centrality is only compared where both sides include the app
    assert res["per_field"]["ai_centrality"]["n"] == 34


def test_validation_draw_is_stratified_and_seeded():
    rows = []
    for i in range(120):
        rows.append({"frame_id": f"FRAME-{i:03d}", "screening_subsample": "true",
                     "decision_source": "llm" if i < 100 else "prefilter",
                     "primary_genre": "Productivity" if i % 2 else "Utilities",
                     "confirm_include": "true" if i % 5 else "false"})
    a = screen.draw_validation(rows, 40, 20261020)
    b = screen.draw_validation(rows, 40, 20261020)
    assert [r["frame_id"] for r in a] == [r["frame_id"] for r in b]
    assert len(a) == 40
    assert all(r["decision_source"] == "llm" for r in a)
    assert 6 <= sum(1 for r in a if r["confirm_include"] == "false") <= 10
    assert [r["frame_id"] for r in screen.draw_validation(rows, 40, 1)] != [r["frame_id"] for r in a]


class FlakyStore(FakeStore):
    def product_page(self, tid):
        if tid == "1":
            raise ConnectionError("network down")
        return super().product_page(tid)


def test_fetch_failure_is_retried_not_routed(workspace):
    assert screen.run_prefilter() == 0
    client = FakeClient([decision(), decision()])
    assert screen.run_auto(client=client, store=FlakyStore()) == 1
    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by["FRAME-002"]["decision_source"] == ""
    assert not read_csv(screen.worksheet_path())


def test_dev_set_is_outside_the_subsample_and_never_touches_screening(workspace):
    rows = read_csv(paths.SCREENING_CSV)
    for i in range(5, 25):
        rows.append({"frame_id": f"FRAME-{i:03d}", "primary_genre": "Utilities",
                     "is_free": "true", "has_english": "true",
                     "ai_feature_matches": "ai" if i % 4 == 0 else "ai|summarize",
                     "provider_matches": "", "auto_screen_pass": "true",
                     "screening_subsample": "false"})
    write_csv(paths.SCREENING_CSV, rows, COLUMNS["screening"], sort_key=lambda r: r["frame_id"])
    write_csv(paths.ID_MAP, [{"frame_id": r["frame_id"], "trackId": str(i)}
                             for i, r in enumerate(rows)],
              ("frame_id", "trackId", "trackName", "bundleId", "sellerName", "trackViewUrl"))
    picked = screen.draw_dev(rows, 10, 7, PREFILTER)
    assert len(picked) == 10
    assert all(r["screening_subsample"] == "false" for r in picked)
    assert all(r["ai_feature_matches"] != "ai" for r in picked), "auto_exclude rows never reach the LLM"
    assert picked == screen.draw_dev(rows, 10, 7, PREFILTER)

    before = paths.SCREENING_CSV.read_bytes()
    client = FakeClient([decision(confidence="low")] + [decision()] * 9)
    assert screen.run_dev(n=10, client=client, store=FakeStore()) == 0
    assert paths.SCREENING_CSV.read_bytes() == before
    import json
    effort = screen.load_config()["classifier"]["effort"]
    run = json.loads(screen.dev_json().read_text())["runs"][f"v{screen.PROMPT_VERSION}-{effort}"]
    assert run["routed"] == 1 and run["routed_by_reason"] == {"low confidence": 1}
    again = FakeClient([])
    screen.run_dev(n=10, client=again, store=FakeStore())
    assert again.calls == 0


def test_drafts_wait_for_confirmation_and_are_never_recorded_as_human(workspace):
    from audit.frame import IMPORT_COLS, changed_from_draft, import_worksheet
    assert screen.run_prefilter() == 0
    write_csv(screen.worksheet_path(), [{"frame_id": "FRAME-002"}, {"frame_id": "FRAME-004"}],
              ("frame_id",) + IMPORT_COLS)
    client = FakeClient([decision(),
                         decision(include=j(False), exclusion_code="X3",
                                  ai_usable_unpaid=j(False, "Pro removes the limit"))])
    assert screen.run_draft(client=client, store=FakeStore()) == 0
    ws = {w["frame_id"]: w for w in read_csv(screen.worksheet_path())}
    assert ws["FRAME-002"]["confirm_include"] == "true" and ws["FRAME-002"]["confirmed"] == ""
    assert "claude-sonnet-5-5" in ws["FRAME-002"]["draft_source"]
    assert "Summarize your notes with AI" in ws["FRAME-002"]["draft_evidence"]
    assert ws["FRAME-004"]["screening_notes"] == "X3 (draft)"

    assert import_worksheet() == 1, "an unconfirmed draft is not my decision"
    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by["FRAME-002"]["decision_source"] == ""

    rows = read_csv(screen.worksheet_path())
    for w in rows:
        w["confirmed"] = "yes"
        if w["frame_id"] == "FRAME-004":
            w.update(confirm_ai_usable_unpaid="true", confirm_include="true",
                     ai_centrality="ai_feature", screening_notes="")
    write_csv(screen.worksheet_path(), rows, tuple(rows[0]))
    assert import_worksheet() == 0
    by = {r["frame_id"]: r for r in read_csv(paths.SCREENING_CSV)}
    assert by["FRAME-002"]["decision_source"] == by["FRAME-004"]["decision_source"] == "draft+human"
    ws = {w["frame_id"]: w for w in read_csv(screen.worksheet_path())}
    assert not changed_from_draft(ws["FRAME-002"]) and changed_from_draft(ws["FRAME-004"])

    again = FakeClient([])
    assert screen.run_draft(client=again, store=FakeStore()) == 0
    assert again.calls == 0, "confirmed rows are never re-drafted"


def test_rows_i_filled_by_hand_are_not_drafted_over(workspace):
    from audit.frame import IMPORT_COLS
    mine = screen.to_row(decision(include=j(False), exclusion_code="X6"))
    write_csv(screen.worksheet_path(), [dict(mine, frame_id="FRAME-002")], ("frame_id",) + IMPORT_COLS)
    client = FakeClient([])
    assert screen.run_draft(client=client, store=FakeStore()) == 0
    assert client.calls == 0
    assert read_csv(screen.worksheet_path())[0]["screening_notes"] == "X6 (llm)"


def test_rerouting_keeps_the_draft_columns_of_rows_already_confirmed(workspace):
    from audit.frame import IMPORT_COLS, label_source
    assert screen.run_prefilter() == 0
    write_csv(screen.worksheet_path(), [dict(screen.to_row(decision()), frame_id="FRAME-002",
                                             draft_source="claude-sonnet-5-5 prompt v2 x",
                                             draft_values="true|true|true|true|false|true|ai_feature",
                                             confirmed="yes")],
              ("frame_id",) + IMPORT_COLS + ("draft_source", "draft_values", "confirmed"))
    assert screen.run_auto(client=FakeClient([decision(), decision(confidence="low"), decision()]),
                           store=FakeStore()) == 0
    kept = {w["frame_id"]: w for w in read_csv(screen.worksheet_path())}["FRAME-002"]
    assert kept["confirmed"] == "yes" and label_source(kept) == "draft+human"
