"""Endpoint bucketing: one unit test per bucket, plus the matching rules."""

import pytest

from audit.classify import Classifier, load_fingerprints


@pytest.fixture(scope="module")
def clf():
    return Classifier()


class TestAiInference:
    @pytest.mark.parametrize("host,provider", [
        ("api.openai.com", "openai"),
        ("api.anthropic.com", "anthropic"),
        ("generativelanguage.googleapis.com", "google_gemini"),
        ("firebasevertexai.googleapis.com", "google_firebase_ai_logic"),
        ("api.deepseek.com", "deepseek"),
        ("api.mistral.ai", "mistral"),
        ("api.x.ai", "xai"),
        ("api.perplexity.ai", "perplexity"),
        ("api.cohere.com", "cohere"),
        ("api.elevenlabs.io", "elevenlabs"),
    ])
    def test_providers_bucket_as_ai(self, clf, host, provider):
        c = clf.classify(host)
        assert c.bucket == "ai_inference"
        assert c.provider == provider
        assert c.is_ai and not c.is_tracking

    @pytest.mark.parametrize("host", [
        "openrouter.ai", "api.groq.com", "api.together.xyz", "api.replicate.com",
    ])
    def test_aggregators_are_flagged(self, clf, host):
        """Aggregators hide the underlying provider; the flag drives that result."""
        c = clf.classify(host)
        assert c.bucket == "ai_inference"
        assert c.aggregator is True

    def test_azure_wildcard_matches_any_resource(self, clf):
        c = clf.classify("my-company-resource.openai.azure.com")
        assert c.bucket == "ai_inference"
        assert c.provider == "azure_openai"


class TestAdAttributionBroker:
    @pytest.mark.parametrize("host,subtag", [
        ("t.appsflyer.com", "attribution"),
        ("app.adjust.com", "attribution"),
        ("api.branch.io", "attribution"),
        ("control.kochava.com", "attribution"),
        ("graph.facebook.com", "ad_network"),
        ("googleads.g.doubleclick.net", "ad_network"),
        ("d.applovin.com", "ad_network"),
        ("ads.api.vungle.com", "ad_network"),
    ])
    def test_tracking_hosts(self, clf, host, subtag):
        c = clf.classify(host)
        assert c.bucket == "ad_attribution_broker"
        assert c.subtag == subtag
        assert c.is_tracking is True

    @pytest.mark.parametrize("host", [
        "app-measurement.com", "firebaselogging-pa.googleapis.com",
        "api.amplitude.com", "api.mixpanel.com", "api.segment.io",
        "settings.crashlytics.com",
    ])
    def test_analytics_is_not_tracking(self, clf, host):
        """Apple's definition: analytics alone is not tracking. Never conflate."""
        c = clf.classify(host)
        assert c.bucket == "ad_attribution_broker"
        assert c.subtag == "analytics"
        assert c.is_tracking is False


class TestFirstPartyInfra:
    @pytest.mark.parametrize("host", [
        "api.mycoolapp.io", "backend.example-notes.com", "cdn.somerandomapp.net",
        "ai.developerbackend.dev",
    ])
    def test_unknown_hosts_are_relay_candidates(self, clf, host):
        c = clf.classify(host)
        assert c.bucket == "first_party_infra"
        assert not c.is_ai and not c.is_tracking

    def test_ai_sounding_name_is_not_enough(self, clf):
        """A developer backend called 'ai.' something must NOT bucket as Tier 1."""
        assert clf.classify("ai.myapp.com").bucket == "first_party_infra"

    @pytest.mark.parametrize("host", [
        "gsp-ssl.ls.apple.com", "p50-buy.itunes.apple.com", "ocsp.digicert.com",
    ])
    def test_platform_plumbing_is_ignored_for_tier2(self, clf, host):
        assert clf.classify(host).ignored_for_tier2 is True


class TestMatching:
    def test_longest_suffix_wins(self, clf):
        """A specific host must beat a broader wildcard for the same domain."""
        specific = clf.classify("staging-firebasevertexai.sandbox.googleapis.com")
        assert specific.pattern == "staging-firebasevertexai.sandbox.googleapis.com"
        assert specific.provider == "google_firebase_ai_logic"

    def test_exact_beats_wildcard(self, clf):
        assert clf.classify("graph.facebook.com").pattern == "graph.facebook.com"

    def test_wildcard_matches_base_domain(self, clf):
        assert clf.classify("appsflyer.com").bucket == "ad_attribution_broker"

    @pytest.mark.parametrize("raw", [
        "API.OpenAI.Com", "api.openai.com.", "api.openai.com:443", " api.openai.com ",
    ])
    def test_normalisation(self, clf, raw):
        assert clf.classify(raw).bucket == "ai_inference"

    def test_substring_does_not_match(self, clf):
        """notapi.openai.com.evil.com must not be read as OpenAI."""
        assert clf.classify("api.openai.com.evil.com").bucket == "first_party_infra"
        assert clf.classify("fakeapi.openai.com.attacker.net").bucket == "first_party_infra"

    def test_empty_host(self, clf):
        assert clf.classify("").bucket == "first_party_infra"


class TestConfigIntegrity:
    def test_every_entry_declares_required_fields(self):
        cfg = load_fingerprints()
        for e in cfg["ai_inference"]:
            assert {"host", "provider", "aggregator", "verified"} <= set(e), e
        for e in cfg["ad_attribution_broker"]:
            assert {"host", "vendor", "subtag", "verified"} <= set(e), e
            assert e["subtag"] in {"attribution", "ad_network", "analytics"}

    def test_no_host_appears_in_both_buckets(self):
        cfg = load_fingerprints()
        ai = {e["host"] for e in cfg["ai_inference"]}
        ad = {e["host"] for e in cfg["ad_attribution_broker"]}
        assert not (ai & ad)

    def test_unverified_entries_carry_a_note(self):
        """An unverified fingerprint must say why, so it can be chased later."""
        cfg = load_fingerprints()
        for e in cfg["ai_inference"] + cfg["ad_attribution_broker"]:
            if not e.get("verified"):
                assert e.get("note") or e.get("source"), f"{e['host']} unverified with no note"

    def test_verified_entries_cite_evidence(self):
        cfg = load_fingerprints()
        for e in cfg["ai_inference"]:
            if e.get("verified"):
                assert e.get("evidence"), f"{e['host']} marked verified with no evidence"
