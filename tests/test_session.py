"""Canary lifecycle, the fixed test image, and consent ordering.

`consent_before_first_ai_call` decides rule R10 — the study's central
5.1.2(i) finding — so its edge cases are tested explicitly. In particular it
must distinguish "we observed the call happen before consent" (a violation)
from "we could not measure it" (not a finding), and never collapse the second
into the first.
"""

import json

import pytest

from audit import paths, session


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "PRIVATE", tmp_path / "private")
    monkeypatch.setattr(paths, "CAPTURES", tmp_path / "captures")
    monkeypatch.setattr(paths, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(paths, "SESSION_LOG_CSV", tmp_path / "sessions" / "session_log.csv")
    monkeypatch.setattr(session, "CANARY_LOG", tmp_path / "private" / "canaries.json")
    monkeypatch.setattr(session, "TEST_IMAGE", tmp_path / "assets" / "test_image.png")
    monkeypatch.setattr(paths, "ensure_dirs", lambda: (tmp_path / "private").mkdir(exist_ok=True))
    monkeypatch.setattr(paths, "session_dir", lambda a: tmp_path / "captures" / a)
    return tmp_path


class TestCanary:
    def test_generated_and_logged(self, workspace):
        c = session.generate_canary("APP-07")
        assert c.startswith("CNRY-APP-07-")
        assert json.loads(session.CANARY_LOG.read_text())["APP-07"]["canary"] == c

    def test_idempotent(self, workspace):
        """Re-generating mid-study would orphan an already-captured session."""
        assert session.generate_canary("APP-07") == session.generate_canary("APP-07")

    def test_force_regenerates(self, workspace):
        a = session.generate_canary("APP-07")
        assert session.generate_canary("APP-07", force=True) != a

    def test_distinct_per_app(self, workspace):
        assert session.generate_canary("APP-07") != session.generate_canary("APP-08")

    def test_get_returns_none_when_absent(self, workspace):
        assert session.get_canary("APP-99") is None


class TestTestImage:
    def test_is_a_valid_png(self, workspace):
        p, _ = session.ensure_test_image()
        assert p.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    def test_hash_is_stable_across_regeneration(self, workspace):
        """The addon matches on this hash; an unstable image stops matching."""
        _, a = session.ensure_test_image()
        session.TEST_IMAGE.unlink()
        _, b = session.ensure_test_image()
        assert a == b

    def test_detectable_by_the_addon(self, workspace):
        from audit.detectors import find_image
        p, sha = session.ensure_test_image()
        assert find_image(p.read_bytes(), sha) == "raw"


def summary(**kw):
    base = {"first_canary_flow_timestamp": None, "first_ai_flow_timestamp": None}
    base.update(kw)
    return base


class TestConsentOrdering:
    def test_consent_before_call_is_compliant_ordering(self):
        r = session.consent_ordering(
            "APP-07", "2026-09-20T10:00:00.000Z",
            summary(first_canary_flow_timestamp="2026-09-20T10:00:06.000Z"))
        assert r["value"] == "true"
        assert r["delta_seconds"] == 6.0

    def test_call_before_consent_is_the_violation(self):
        r = session.consent_ordering(
            "APP-07", "2026-09-20T10:00:30.000Z",
            summary(first_canary_flow_timestamp="2026-09-20T10:00:05.000Z"))
        assert r["value"] == "false"
        assert r["delta_seconds"] == -25.0
        assert "AFTER" in r["reason"]

    def test_canary_flow_is_preferred_over_first_ai_flow(self):
        """A handshake before the consent screen is not the sharing 5.1.2(i) means."""
        r = session.consent_ordering(
            "APP-07", "2026-09-20T10:00:10.000Z",
            summary(first_ai_flow_timestamp="2026-09-20T10:00:01.000Z",
                    first_canary_flow_timestamp="2026-09-20T10:00:20.000Z"))
        assert r["value"] == "true"
        assert "canary" in r["reason"]

    def test_falls_back_to_first_ai_flow(self):
        r = session.consent_ordering(
            "APP-07", "2026-09-20T10:00:10.000Z",
            summary(first_ai_flow_timestamp="2026-09-20T10:00:20.000Z"))
        assert r["value"] == "true"
        assert "known AI host" in r["reason"]

    def test_no_consent_screen_is_not_false(self):
        """An app that never asked is silent, not caught lying about ordering."""
        r = session.consent_ordering(
            "APP-07", None, summary(first_canary_flow_timestamp="2026-09-20T10:00:05.000Z"))
        assert r["value"] == "no_consent_screen"

    def test_no_ai_flow_is_unknown_not_true(self):
        """Nothing to order against must never read as compliant ordering."""
        r = session.consent_ordering("APP-07", "2026-09-20T10:00:00.000Z", summary())
        assert r["value"] == "unknown"

    def test_missing_summary_is_unknown(self, workspace):
        assert session.consent_ordering("APP-99")["value"] == "unknown"

    def test_unparseable_timestamp_is_unknown(self):
        r = session.consent_ordering(
            "APP-07", "not a timestamp",
            summary(first_canary_flow_timestamp="2026-09-20T10:00:05.000Z"))
        assert r["value"] == "unknown"

    def test_accepts_second_precision_timestamps(self):
        r = session.consent_ordering(
            "APP-07", "2026-09-20T10:00:00Z",
            summary(first_canary_flow_timestamp="2026-09-20T10:00:05.000Z"))
        assert r["value"] == "true"

    @pytest.mark.parametrize("flow,value", [
        ("2026-09-20T10:00:00.000Z", "unknown"),   # simultaneous
        ("2026-09-20T10:00:02.900Z", "unknown"),   # inside the 3 s keypress margin
        ("2026-09-20T09:59:58.000Z", "unknown"),
        ("2026-09-20T10:00:03.000Z", "true"),      # at the margin
        ("2026-09-20T09:59:56.500Z", "false"),
    ])
    def test_keypress_margin(self, flow, value):
        """The consent stamp is a human keypress; a gap under 3 s can't order the two."""
        r = session.consent_ordering(
            "APP-07", "2026-09-20T10:00:00.000Z", summary(first_canary_flow_timestamp=flow))
        assert r["value"] == value
        if value == "unknown":
            assert "margin" in r["reason"]

    @pytest.mark.parametrize("value", ["true", "false", "no_consent_screen", "unknown"])
    def test_values_match_the_codebook_vocabulary(self, value):
        import yaml
        cb = yaml.safe_load(paths.CODEBOOK_YAML.read_text())
        allowed = cb["variables"]["consent_before_first_ai_call"]["values"]
        assert value in allowed


class TestSessionLog:
    def test_upsert_replaces_by_app_id(self, workspace):
        (workspace / "sessions").mkdir(parents=True, exist_ok=True)
        session.upsert_session({"app_id": "APP-01", "minutes": "30"})
        session.upsert_session({"app_id": "APP-01", "minutes": "45"})
        session.upsert_session({"app_id": "APP-02", "minutes": "20"})
        rows = session.load_sessions()
        assert len(rows) == 2
        assert next(r for r in rows if r["app_id"] == "APP-01")["minutes"] == "45"


class TestResume:
    def _summary(self, app, **kw):
        d = paths.session_dir(app)
        d.mkdir(parents=True, exist_ok=True)
        (d / "flows.jsonl").write_text("{}\n")
        (d / "session_summary.json").write_text(json.dumps({"tier": 1, **kw}))

    def _log(self, app, end="2026-10-20T10:00:00Z", minutes="30"):
        session.upsert_session({"app_id": app, "end": end, "minutes": minutes})

    def test_not_started(self, workspace):
        assert session.session_status("APP-01")[0] == session.NOT_STARTED

    def test_flows_without_summary_is_partial(self, workspace):
        d = paths.session_dir("APP-01")
        d.mkdir(parents=True)
        (d / "flows.jsonl").write_text("{}\n")
        assert session.session_status("APP-01")[0] == session.PARTIAL

    def test_summary_without_log_row_is_partial(self, workspace):
        self._summary("APP-01")
        assert session.session_status("APP-01")[0] == session.PARTIAL

    def test_zero_flows_is_partial(self, workspace):
        self._summary("APP-01", proxy_bypass_suspected=True)
        self._log("APP-01")
        assert session.session_status("APP-01")[0] == session.PARTIAL

    def test_done(self, workspace):
        self._summary("APP-01")
        self._log("APP-01")
        assert session.session_status("APP-01")[0] == session.DONE

    def test_prepare_archives_partial(self, workspace):
        self._summary("APP-01")
        assert session.prepare("APP-01") == 0
        assert not paths.session_dir("APP-01").exists()
        archived = list((workspace / "captures").glob("APP-01.partial-*"))
        assert len(archived) == 1 and (archived[0] / "flows.jsonl").exists()
        assert session.session_status("APP-01")[0] == session.NOT_STARTED

    def test_prepare_refuses_done_unless_forced(self, workspace):
        self._summary("APP-01")
        self._log("APP-01")
        assert session.prepare("APP-01") == 1
        assert paths.session_dir("APP-01").exists()
        assert session.prepare("APP-01", force=True) == 0
        assert not paths.session_dir("APP-01").exists()


class TestPreflight:
    def test_host_checks(self, workspace, monkeypatch):
        from audit import preflight
        from audit.doctor import FAIL, PASS, WARN, Report
        from audit.util import write_csv
        monkeypatch.setattr(paths, "SAMPLE_CSV", workspace / "sample.csv")
        write_csv(paths.SAMPLE_CSV, [{"app_id": "APP-01"}], ("app_id",))
        rep = Report()
        preflight.check_in_sample(rep, "APP-01")
        preflight.check_in_sample(rep, "APP-99")
        preflight.check_canary(rep, "APP-01")
        preflight.check_writable(rep)
        TestResume()._summary("APP-01")
        preflight.check_status(rep, "APP-01")
        assert [c.status for c in rep.checks] == [PASS, FAIL, PASS, PASS, WARN]
        assert not list((workspace / "captures").glob("tmp*"))


class TestDeviceVerdict:
    """Apple's own hosts refuse interception even when the CA is trusted."""

    def test_icloud_failures_alone_keep_waiting(self):
        from audit.preflight import device_verdict
        recs = [{"kind": "tls_fail", "client": "10.0.0.69", "host": "gateway.icloud.com"}] * 5
        assert device_verdict(recs) == (None, "")

    def test_decrypted_https_passes_despite_icloud_noise(self):
        from audit.preflight import PASS, device_verdict
        recs = [{"kind": "tls_fail", "client": "10.0.0.69", "host": "gateway.icloud.com"},
                {"kind": "ok", "client": "10.0.0.69", "host": "example.com", "scheme": "https"}]
        assert device_verdict(recs)[0] == PASS

    def test_a_non_apple_failure_means_untrusted(self):
        from audit.preflight import FAIL, device_verdict
        recs = [{"kind": "tls_fail", "client": "10.0.0.69", "host": "www.google.com"}]
        status, detail = device_verdict(recs)
        assert status == FAIL and "www.google.com" in detail

    def test_loopback_is_ignored(self):
        from audit.preflight import device_verdict
        assert device_verdict([{"kind": "tls_fail", "client": "127.0.0.1", "host": "x.com"}]) == (None, "")


@pytest.mark.parametrize("host,passed", [
    ("gateway.icloud.com:443", True), ("bag.itunes.apple.com:443", True), ("apple.com:443", True),
    ("is1-ssl.mzstatic.com:443", True), ("notapple.com:443", False), ("api.openai.com:443", False),
    ("apple.com.evil.example:443", False),
])
def test_only_apple_hosts_pass_through_uninspected(host, passed):
    import re
    from audit.preflight import passthrough_regex
    assert bool(re.match(passthrough_regex(), host)) is passed
