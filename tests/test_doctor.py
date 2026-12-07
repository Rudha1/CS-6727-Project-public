"""The API-key check fails loudly rather than letting screening start keyless."""

from audit.doctor import FAIL, PASS, Report, check_llm_key


def test_missing_key_fails(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    rep = Report()
    check_llm_key(rep)
    assert rep.checks[-1].status == FAIL


def test_blank_key_fails(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "  ")
    rep = Report()
    check_llm_key(rep)
    assert rep.checks[-1].status == FAIL


def test_present_key_passes_without_printing_it(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    rep = Report()
    check_llm_key(rep)
    assert rep.checks[-1].status == PASS
    assert "sk-ant" not in rep.checks[-1].detail
