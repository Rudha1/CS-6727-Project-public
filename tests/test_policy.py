import pytest

from audit import paths, policy
from audit.util import read_csv, write_csv


def _j(value, quote=""):
    return {"value": value, "quote": quote, "justification": ""}


def _decision(app=True, ai=True, third=True, providers=(), confidence="high"):
    return {"is_app_policy": _j(app, "This Privacy Policy explains"),
            "mentions_ai": _j(ai, "we use AI models"),
            "ai_third_party": _j(third, "your prompts are sent to OpenAI"),
            "ai_providers": [{"provider": p, "name_as_written": p, "quote": "sent to OpenAI"}
                             for p in providers],
            "confidence": confidence}


TEXT = "This Privacy Policy explains. We use AI models. Your prompts are sent to OpenAI."


class TestUrls:
    @pytest.mark.parametrize("url", [
        "https://app.notion.com/p/Privacy-Policy-26ecbb8bf16880f791c4c13868ea89bc?source=copy_link",
        "https://some-name.notion.site/Privacy-Policy-26ecbb8bf16880f791c4c13868ea89bc",
        "https://www.notion.so/26ecbb8bf16880f791c4c13868ea89bc",
    ])
    def test_notion_page_id(self, url):
        assert policy.NOTION.search(url).group(1) == "26ecbb8bf16880f791c4c13868ea89bc"

    def test_google_doc_id(self):
        m = policy.GDOC.match("https://docs.google.com/document/d/1R-TXb_yjf/edit?usp=sharing")
        assert m.group(1) == "1R-TXb_yjf"


def test_notion_text_follows_page_order_and_skips_subpages():
    def block(title, content=(), kind="text"):
        return {"value": {"value": {"type": kind, "properties": {"title": [[title]]},
                                    "content": list(content)}}}
    raw = {"recordMap": {"block": {
        "p": block("Privacy Policy", ["b", "a", "sub"], "page"),
        "a": block("Second", ["c"]),
        "b": block("First"),
        "c": block("Nested"),
        "sub": block("Other page", ["d"], "page"),
        "d": block("Inside the other page"),
    }}}
    assert policy.notion_text(raw, "p").split("\n") == [
        "Privacy Policy", "First", "Second", "Nested", "Other page"]


class TestQuotes:
    def test_all_on_page(self):
        assert policy.quote_failures(_decision(providers=["openai"]), TEXT) == []

    def test_quote_not_in_text(self):
        d = _decision(providers=["openai"])
        d["mentions_ai"]["quote"] = "we never use AI"
        d["ai_providers"][0]["quote"] = "sent to Anthropic"
        assert policy.quote_failures(d, TEXT) == ["mentions_ai", "ai_providers:openai"]

    def test_empty_quote_is_silence_not_a_failure(self):
        d = _decision(ai=False)
        d["mentions_ai"]["quote"] = ""
        assert policy.quote_failures(d, TEXT) == []


def test_draft_values():
    assert policy.draft_values(_decision(providers=["openai", "google", "openai"])) == {
        "is_app_policy": "true", "mentions_ai": "true", "ai_third_party": "true",
        "ai_providers": "google|openai"}
    assert policy.draft_values(None)["is_app_policy"] == "false"


def test_row_problems():
    ok = {"is_app_policy": "true", "mentions_ai": "False", "ai_third_party": "false",
          "ai_providers": "openai|other"}
    assert policy.row_problems(ok) == []
    bad = dict(ok, mentions_ai="maybe", ai_providers="openai|acme")
    assert len(policy.row_problems(bad)) == 2


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "PRIVATE", tmp_path / "private")
    monkeypatch.setattr(paths, "SAMPLE_CSV", tmp_path / "sample.csv")
    monkeypatch.setattr(paths, "POLICY_FETCH_CSV", tmp_path / "policy_fetch.csv")
    monkeypatch.setattr(paths, "POLICY_CODES_CSV", tmp_path / "policy_codes.csv")
    write_csv(paths.SAMPLE_CSV, [{"app_id": a} for a in ("APP-01", "APP-02", "APP-03")], ("app_id",))
    write_csv(paths.POLICY_FETCH_CSV, [{"app_id": "APP-01", "n_words": 900},
                                       {"app_id": "APP-02", "n_words": 900},
                                       {"app_id": "APP-03", "n_words": 0}], ("app_id", "n_words"))
    policy.llm_dir().mkdir(parents=True)
    for a, d in (("APP-01", _decision(providers=["openai"])), ("APP-02", _decision(third=False))):
        (policy.llm_dir() / f"{a}.json").write_text(policy.json.dumps(
            {"decision": d, "model": "m", "prompt_sha": "p", "coded_at": "t", "quote_failures": []}))
    return tmp_path


def _sheet(rows):
    write_csv(policy.worksheet_path(), rows, policy.WORKSHEET_COLS)


class TestWriteCodes:
    def test_unconfirmed_rows_stay_llm(self, store):
        policy.write_codes()
        rows = {r["app_id"]: r for r in read_csv(paths.POLICY_CODES_CSV)}
        assert rows["APP-01"]["decision_source"] == "llm"
        assert rows["APP-01"]["ai_providers"] == "openai"
        assert rows["APP-03"]["decision_source"] == "fetch"
        assert rows["APP-03"]["is_app_policy"] == "false"

    def test_confirmed_unchanged_is_llm_plus_human(self, store):
        _sheet([{"app_id": "APP-01", "is_app_policy": "true", "mentions_ai": "true",
                 "ai_third_party": "true", "ai_providers": "openai", "confirmed": "yes"}])
        policy.write_codes()
        assert read_csv(paths.POLICY_CODES_CSV)[0]["decision_source"] == "llm+human"

    def test_confirmed_changed_is_human(self, store):
        _sheet([{"app_id": "APP-02", "is_app_policy": "true", "mentions_ai": "true",
                 "ai_third_party": "true", "ai_providers": "google", "confirmed": "yes"}])
        policy.write_codes()
        r = {r["app_id"]: r for r in read_csv(paths.POLICY_CODES_CSV)}["APP-02"]
        assert (r["decision_source"], r["ai_third_party"], r["ai_providers"]) == ("human", "true", "google")

    def test_invalid_confirmation_is_not_imported(self, store):
        _sheet([{"app_id": "APP-01", "is_app_policy": "yes", "mentions_ai": "true",
                 "ai_third_party": "true", "ai_providers": "openai", "confirmed": "yes"}])
        assert policy.write_codes() == 1
        assert read_csv(paths.POLICY_CODES_CSV)[0]["decision_source"] == "llm"
