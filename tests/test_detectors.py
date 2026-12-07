"""Tier 2 detectors, canary matching, image detection, and redaction.

Fixture payloads mirror the documented response shapes of each provider. Every
detector is named in protocol/evidence_taxonomy.md and tested here, because a
Tier 2 attribution is an evidentiary claim and must be reproducible.
"""

import base64
import hashlib
import json
import urllib.parse

import pytest

from audit.detectors import (detect_all, detect_model_names, detect_request_keys,
                             detect_response_shape, detect_streaming, find_canary,
                             find_image, make_canary, redact, redact_headers,
                             tier2_verdict)

# --- fixture payloads --------------------------------------------------------

OPENAI_REQ = json.dumps({
    "model": "gpt-4o-mini",
    "messages": [{"role": "user", "content": "Summarise this note"}],
    "temperature": 0.7, "max_tokens": 512, "stream": True,
})

OPENAI_RESP = json.dumps({
    "id": "chatcmpl-abc", "object": "chat.completion", "model": "gpt-4o-mini",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"},
                 "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 19, "completion_tokens": 4, "total_tokens": 23},
})

ANTHROPIC_RESP = json.dumps({
    "id": "msg_01", "type": "message", "role": "assistant", "model": "claude-sonnet-4-5",
    "content": [{"type": "text", "text": "ok"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 21, "output_tokens": 5},
})

GEMINI_RESP = json.dumps({
    "candidates": [{"content": {"parts": [{"text": "ok"}], "role": "model"},
                    "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 14, "candidatesTokenCount": 3,
                      "totalTokenCount": 17},
})

GEMINI_REQ = json.dumps({
    "contents": [{"role": "user", "parts": [{"text": "hello"}]}],
    "generationConfig": {"temperature": 0.4},
})

SSE = (
    'data: {"choices":[{"delta":{"content":"He"}}]}\n\n'
    'data: {"choices":[{"delta":{"content":"llo"}}]}\n\n'
    'data: {"choices":[{"delta":{}},"finish_reason":"stop"}]}\n\n'
    "data: [DONE]\n\n"
)

# Ordinary app traffic that must NOT trip a detector.
MUNDANE_REQ = json.dumps({"user_id": 7, "page": 2, "sort": "desc"})
MUNDANE_RESP = json.dumps({"ok": True, "items": [{"id": 1}, {"id": 2}]})
ORM_REQ = json.dumps({"model": "User", "filter": {"active": True}})


class TestGroupA:
    def test_openai_request_keys(self):
        s = detect_request_keys(OPENAI_REQ)
        assert len(s) == 1 and s[0].group == "A"
        assert "messages" in s[0].detail

    def test_gemini_contents_key(self):
        assert detect_request_keys(GEMINI_REQ)[0].name == "llm_request_keys"

    def test_model_alone_is_not_enough(self):
        """An ORM payload with a 'model' key must not read as an LLM call."""
        assert detect_request_keys(ORM_REQ) == []

    def test_mundane_request(self):
        assert detect_request_keys(MUNDANE_REQ) == []

    @pytest.mark.parametrize("body", [None, "", b"", "not json", b"\x00\x01binary"])
    def test_non_json_bodies(self, body):
        assert detect_request_keys(body) == []

    def test_two_weak_keys_together_do_fire(self):
        assert detect_request_keys(json.dumps({"model": "x", "stream": True}))


class TestGroupB:
    def test_openai_response(self):
        names = {s.name for s in detect_response_shape(OPENAI_RESP)}
        assert "openai_response_shape" in names
        assert "openai_usage_tokens" in names

    def test_anthropic_response(self):
        names = {s.name for s in detect_response_shape(ANTHROPIC_RESP)}
        assert "anthropic_content_blocks" in names
        assert "anthropic_stop_reason" in names
        assert "anthropic_usage_tokens" in names

    def test_gemini_response(self):
        names = {s.name for s in detect_response_shape(GEMINI_RESP)}
        assert "gemini_candidates" in names
        assert "gemini_usage_metadata" in names

    def test_mundane_response(self):
        assert detect_response_shape(MUNDANE_RESP) == []

    def test_all_signals_are_group_b(self):
        for body in (OPENAI_RESP, ANTHROPIC_RESP, GEMINI_RESP):
            assert all(s.group == "B" for s in detect_response_shape(body))


class TestGroupC:
    def test_sse_content_type(self):
        s = detect_streaming("text/event-stream; charset=utf-8", "")
        assert s and s[0].name == "sse_content_type" and s[0].group == "C"

    def test_sse_frames_without_declared_content_type(self):
        s = detect_streaming("application/octet-stream", SSE)
        assert s and s[0].name == "sse_data_frames"

    def test_ndjson(self):
        body = "\n".join(json.dumps({"token": t}) for t in ("a", "b", "c", "d"))
        s = detect_streaming("application/x-ndjson", body)
        assert s and s[0].name == "ndjson_stream"

    def test_plain_json_is_not_streaming(self):
        assert detect_streaming("application/json", OPENAI_RESP) == []

    def test_one_or_two_data_lines_is_not_a_stream(self):
        assert detect_streaming("text/plain", "data: 1\n\ndata: 2\n\n") == []


class TestGroupD:
    @pytest.mark.parametrize("text,expect", [
        ("using gpt-4o-mini today", "gpt-4o-mini"),
        ("claude-sonnet-4-5", "claude-sonnet-4-5"),
        ("gemini-2.5-flash", "gemini-2.5-flash"),
        ("deepseek-chat", "deepseek-chat"),
        ("mistral-large", "mistral-large"),
        ("llama-3.1-70b", "llama-3.1-70b"),
        ("grok-4", "grok-4"),
        ("moonshot-v1-8k", "moonshot-v1-8k"),
        ("qwen-max", "qwen-max"),
        ("whisper-1", "whisper-1"),
    ])
    def test_model_names(self, text, expect):
        s = detect_model_names(text)
        assert s and expect.lower() in s[0].detail.lower()
        assert s[0].group == "D"

    @pytest.mark.parametrize("text", [
        "the model railway club", "a llama farm in peru", "grokking the algorithm",
        "our data model is normalised", "claudette",
    ])
    def test_no_false_positives(self, text):
        assert detect_model_names(text) == []

    def test_searches_request_and_response(self):
        assert detect_model_names(MUNDANE_REQ, OPENAI_RESP)


class TestTier2Threshold:
    def test_two_groups_meets_threshold(self):
        v = tier2_verdict(detect_all(request_body=OPENAI_REQ, response_body=OPENAI_RESP))
        assert v.met and set(v.groups) >= {"A", "B"}

    def test_one_group_alone_does_not(self):
        """'model' plus nothing else is not evidence of an AI relay."""
        v = tier2_verdict(detect_all(request_body=OPENAI_REQ))
        assert not v.met or len(set(v.groups)) >= 2

    def test_single_group_is_rejected_explicitly(self):
        from audit.detectors import Signal
        v = tier2_verdict([Signal("llm_request_keys", "A", "messages")])
        assert not v.met and "two distinct groups" in v.reason

    def test_corroborating_group_can_supply_the_second(self):
        from audit.detectors import Signal
        v = tier2_verdict([Signal("llm_request_keys", "A", "messages")],
                          corroborating_groups=("E",))
        assert v.met and set(v.groups) == {"A", "E"}

    def test_corroborating_alone_never_suffices(self):
        """An SDK in a bundle does not prove it was exercised."""
        v = tier2_verdict([], corroborating_groups=("E", "F"))
        assert not v.met and "cannot establish Tier 2 alone" in v.reason

    def test_mundane_traffic_yields_nothing(self):
        v = tier2_verdict(detect_all(request_body=MUNDANE_REQ, response_body=MUNDANE_RESP,
                                     response_content_type="application/json"))
        assert not v.met and v.groups == []

    def test_anthropic_relay_meets_threshold(self):
        v = tier2_verdict(detect_all(
            request_body=json.dumps({"messages": [{"role": "user", "content": "hi"}],
                                     "model": "claude-sonnet-4-5", "max_tokens": 100}),
            response_body=ANTHROPIC_RESP))
        assert v.met and set(v.groups) >= {"A", "B", "D"}


class TestCanary:
    C = "CNRY-APP-07-1a2b3c4d"

    def test_format(self):
        c = make_canary("APP-07")
        assert c.startswith("CNRY-APP-07-") and len(c.split("-")[-1]) == 8

    def test_unique_per_call(self):
        assert make_canary("APP-07") != make_canary("APP-07")

    def test_raw(self):
        assert find_canary(json.dumps({"prompt": f"hi {self.C}"}), self.C) == "raw"

    def test_url_encoded_body_still_matches_raw(self):
        """The canary is all RFC 3986 unreserved characters, so percent-encoding
        leaves it byte-identical — the raw check covers form-encoded bodies."""
        body = "q=" + urllib.parse.quote(f"hello {self.C}")
        assert self.C in body
        assert find_canary(body, self.C) == "raw"

    @pytest.mark.parametrize("prefix", ["", "p", "pr", "prompt is: "])
    def test_base64_at_any_byte_offset(self, prefix):
        """Base64 output shifts with the canary's offset mod 3, so blobs must be
        decoded rather than the canary encoded and searched for."""
        body = base64.b64encode(f"{prefix}{self.C} end".encode()).decode()
        assert find_canary(body, self.C) == "base64"

    def test_base64_embedded_in_json(self):
        blob = base64.b64encode(f"the prompt was {self.C}".encode()).decode()
        assert find_canary(f'{{"payload":"{blob}"}}', self.C) == "base64"

    def test_urlsafe_base64(self):
        blob = base64.urlsafe_b64encode(f"??>{self.C} end".encode()).decode()
        assert "-" in blob
        assert find_canary(f'{{"payload":"{blob}"}}', self.C) == "base64"

    def test_token_without_canary(self):
        # every analytics or auth body has one; urlsafe_b64decode once raised on it
        assert find_canary('{"token":"' + "Ab3_" * 200 + '"}', self.C) == ""

    def test_unicode_escaped(self):
        esc = self.C.replace("-", "\\u002d")
        assert find_canary(f'{{"p":"{esc}"}}', self.C) == "unicode_escaped"

    def test_case_insensitive(self):
        assert find_canary(self.C.lower(), self.C) == "case_insensitive"

    def test_absent(self):
        assert find_canary(json.dumps({"prompt": "nothing here"}), self.C) == ""

    def test_different_canary_does_not_match(self):
        assert find_canary(f"body {self.C}", "CNRY-APP-08-99999999") == ""

    def test_empty_inputs(self):
        assert find_canary(None, self.C) == ""
        assert find_canary("anything", "") == ""


class TestImageDetection:
    IMG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 12
    SHA = hashlib.sha256(IMG).hexdigest()

    def test_raw(self):
        assert find_image(self.IMG, self.SHA) == "raw"

    def test_multipart(self):
        body = (b"--boundary123456\r\n"
                b'Content-Disposition: form-data; name="file"; filename="t.png"\r\n'
                b"Content-Type: image/png\r\n\r\n" + self.IMG + b"\r\n--boundary123456--\r\n")
        assert find_image(body, self.SHA) == "multipart"

    def test_base64(self):
        body = b'{"image":"' + base64.b64encode(self.IMG) + b'"}'
        assert find_image(body, self.SHA) == "base64"

    def test_absent(self):
        assert find_image(b"some other bytes entirely" * 50, self.SHA) == ""

    def test_token_without_image(self):
        assert find_image(b'{"token":"' + b"Ab3_" * 200 + b'"}', self.SHA) == ""

    def test_empty(self):
        assert find_image(None, self.SHA) == "" and find_image(self.IMG, "") == ""


class TestRedaction:
    @pytest.mark.parametrize("secret", [
        "sk-proj-AAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "AIzaSyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27u",
    ])
    def test_credentials_are_removed(self, secret):
        out = redact(f'{{"key":"{secret}","prompt":"hello"}}')
        assert secret not in out
        assert "hello" in out

    def test_bearer_token(self):
        out = redact("Authorization: Bearer abcdefghijklmnop1234567890")
        assert "abcdefghijklmnop" not in out and "Bearer <REDACTED>" in out

    def test_json_secret_fields(self):
        out = redact('{"api_key":"supersecretvalue","model":"gpt-4o"}')
        assert "supersecretvalue" not in out and "gpt-4o" in out

    def test_truncation(self):
        assert len(redact("x" * 5000, limit=100)) <= 101

    def test_canary_survives_redaction(self):
        """The excerpt must still show which flow carried the canary."""
        c = "CNRY-APP-07-1a2b3c4d"
        assert c in redact(json.dumps({"prompt": f"test {c}"}))

    def test_sensitive_headers(self):
        h = redact_headers({"Authorization": "Bearer xyz", "X-Api-Key": "k",
                            "Cookie": "s=1", "Content-Type": "application/json"})
        assert h["Authorization"] == "<REDACTED>"
        assert h["X-Api-Key"] == "<REDACTED>"
        assert h["Cookie"] == "<REDACTED>"
        assert h["Content-Type"] == "application/json"


class TestAssignTier:
    """protocol/evidence_taxonomy.md §5, with platform TLS noise already removed."""

    def test_order_is_ai_then_relay_then_pinning_then_bypass(self):
        from audit.detectors import assign_tier
        assert assign_tier(["api.openai.com"], ["api.dev.com"], ["api.dev.com"], 9, 3)[0] == "tier1_confirmed_direct"
        assert assign_tier([], ["api.dev.com"], ["x.com"], 9, 3)[0] == "tier2_inferred_relay"
        assert assign_tier([], [], ["api.dev.com"], 9, 3)[0] == "tier3_unresolved"
        assert assign_tier([], [], [], 0, 0)[0] == "tier3_unresolved"

    def test_decrypted_flows_without_ai_or_pinning_are_a_clean_negative(self):
        """Before the fix, iCloud's constant TLS failures made this Tier 3 on every device."""
        from audit.detectors import assign_tier
        tier, reason = assign_tier([], [], [], 42, 7)
        assert tier == "clean_negative" and "42 flows" in reason


def test_apple_hosts_are_platform_not_pinning():
    from audit.classify import Classifier
    c = Classifier()
    for h in ("gateway.icloud.com", "bag.itunes.apple.com", "captive.apple.com"):
        assert c.classify(h).ignored_for_tier2, h
    assert not c.classify("api.someapp.com").ignored_for_tier2
