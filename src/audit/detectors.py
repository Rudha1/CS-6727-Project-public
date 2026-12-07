"""Tier 2 signal detection, canary matching, and body redaction.

Stdlib only, because mitm_addon imports this and needs to keep working if
mitmproxy ever moves to its own install.

Signals are grouped: A request keys, B response shapes, C streaming, D model
names. Tier 2 needs two different groups with at least one from the traffic -
E (bundle artefacts) and F (named subprocessors) can only ever be the second.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field

# =============================================================================
# Signals
# =============================================================================


@dataclass(frozen=True)
class Signal:
    name: str
    group: str
    detail: str = ""

    def as_str(self) -> str:
        return f"{self.group}:{self.name}" + (f"({self.detail})" if self.detail else "")


# Group A - request keys characteristic of an LLM chat/completion call.
LLM_REQUEST_KEYS = ("messages", "model", "temperature", "max_tokens", "stream",
                    "prompt", "system", "contents", "max_completion_tokens",
                    "top_p", "stop", "tools", "response_format")

# Common enough in ordinary APIs that one alone means nothing, so group A needs
# either a strong key or two of these.
_WEAK_REQUEST_KEYS = frozenset({"model", "stream", "system", "stop", "tools",
                                "top_p", "response_format"})

# Group D - model-family name fragments.
MODEL_NAME_RE = re.compile(
    r"\b("
    r"gpt-[0-9a-z.\-]+|gpt[45]|"
    r"o[134]-(?:mini|preview|pro)|o[134]\b|"
    r"claude-[0-9a-z.\-]+|"
    r"gemini-[0-9a-z.\-]+|"
    r"deepseek[-a-z0-9.]*|"
    r"mistral[-a-z0-9.]*|mixtral[-a-z0-9.]*|"
    r"llama-?[0-9][0-9a-z.\-]*|"
    r"grok-[0-9a-z.\-]+|"
    r"kimi[-a-z0-9.]*|moonshot[-a-z0-9.]*|"
    r"qwen[-a-z0-9.]*|"
    r"text-embedding-[0-9a-z.\-]+|"
    r"whisper-[0-9a-z.\-]+|"
    r"dall-e-[0-9]"
    r")\b",
    re.IGNORECASE,
)


def _as_json(body: bytes | str | None) -> object | None:
    if not body:
        return None
    if isinstance(body, bytes):
        try:
            body = body.decode("utf-8", errors="replace")
        except Exception:
            return None
    body = body.strip()
    if not body or body[0] not in "{[":
        return None
    try:
        return json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return None


def detect_request_keys(body: bytes | str | None) -> list[Signal]:
    """Group A: LLM-typical top-level request keys."""
    obj = _as_json(body)
    if not isinstance(obj, dict):
        return []
    present = [k for k in LLM_REQUEST_KEYS if k in obj]
    if not present:
        return []
    strong = [k for k in present if k not in _WEAK_REQUEST_KEYS]
    # `model` on its own is a database model as often as an LLM one
    if not strong and len(present) < 2:
        return []
    return [Signal("llm_request_keys", "A", ",".join(present))]


def detect_response_shape(body: bytes | str | None) -> list[Signal]:
    """Group B: provider-specific response structures."""
    obj = _as_json(body)
    if not isinstance(obj, dict):
        return []
    out: list[Signal] = []

    # --- OpenAI-compatible ---
    choices = obj.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0] if isinstance(choices[0], dict) else {}
        bits = [k for k in ("delta", "message", "finish_reason", "index") if k in first]
        if bits:
            out.append(Signal("openai_response_shape", "B", "choices[]." + ",".join(bits)))
    usage = obj.get("usage")
    if isinstance(usage, dict):
        if {"prompt_tokens", "completion_tokens"} & set(usage):
            out.append(Signal("openai_usage_tokens", "B",
                              ",".join(sorted(set(usage) & {"prompt_tokens", "completion_tokens", "total_tokens"}))))
        if {"input_tokens", "output_tokens"} & set(usage):
            out.append(Signal("anthropic_usage_tokens", "B",
                              ",".join(sorted(set(usage) & {"input_tokens", "output_tokens"}))))

    # --- Anthropic ---
    content = obj.get("content")
    if isinstance(content, list) and any(
        isinstance(c, dict) and c.get("type") in {"text", "thinking", "tool_use"} for c in content
    ):
        out.append(Signal("anthropic_content_blocks", "B", "content[].type"))
    if "stop_reason" in obj:
        out.append(Signal("anthropic_stop_reason", "B", str(obj.get("stop_reason"))[:24]))

    # --- Gemini ---
    if isinstance(obj.get("candidates"), list) and obj["candidates"]:
        out.append(Signal("gemini_candidates", "B", "candidates[]"))
    if isinstance(obj.get("usageMetadata"), dict):
        out.append(Signal("gemini_usage_metadata", "B",
                          ",".join(sorted(obj["usageMetadata"]))[:60]))
    return out


def detect_streaming(content_type: str | None, body: bytes | str | None) -> list[Signal]:
    """Group C: server-sent events, or token-by-token chunk delivery."""
    out: list[Signal] = []
    ct = (content_type or "").lower()
    if "text/event-stream" in ct:
        out.append(Signal("sse_content_type", "C", "text/event-stream"))
        return out

    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else (body or "")
    if not text:
        return out
    data_lines = re.findall(r"^data:\s*(.*)$", text[:20000], re.MULTILINE)
    if len(data_lines) >= 3:
        out.append(Signal("sse_data_frames", "C", f"{len(data_lines)} data: frames"))
    elif "application/x-ndjson" in ct or "application/jsonl" in ct:
        lines = [l for l in text.splitlines() if l.strip()]
        if len(lines) >= 3 and all(_as_json(l) is not None for l in lines[:3]):
            out.append(Signal("ndjson_stream", "C", f"{len(lines)} json lines"))
    return out


def detect_model_names(*texts: bytes | str | None) -> list[Signal]:
    """Group D: model-family names anywhere in the request or response."""
    found: list[str] = []
    for t in texts:
        if not t:
            continue
        s = t.decode("utf-8", errors="replace") if isinstance(t, bytes) else t
        for m in MODEL_NAME_RE.finditer(s[:40000]):
            v = m.group(1)
            if v.lower() not in {x.lower() for x in found}:
                found.append(v)
    if not found:
        return []
    return [Signal("model_name", "D", ",".join(found[:5]))]


def detect_all(request_body: bytes | str | None = None,
               response_body: bytes | str | None = None,
               response_content_type: str | None = None,
               request_content_type: str | None = None) -> list[Signal]:
    """Every traffic-side (A-D) signal for one flow."""
    sigs: list[Signal] = []
    sigs += detect_request_keys(request_body)
    sigs += detect_response_shape(response_body)
    sigs += detect_streaming(response_content_type, response_body)
    sigs += detect_model_names(request_body, response_body)
    return sigs


@dataclass
class Tier2Verdict:
    met: bool
    groups: list[str] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)
    reason: str = ""


def tier2_verdict(signals: list[Signal],
                  corroborating_groups: tuple[str, ...] = ()) -> Tier2Verdict:
    """Apply the Tier 2 threshold: two signals from different groups.

    At least one has to come from the traffic (A-D). `corroborating_groups` carries
    E and F, which can be the second group but never the first.
    """
    traffic = sorted({s.group for s in signals})
    groups = sorted(set(traffic) | set(corroborating_groups))
    names = [s.as_str() for s in signals]

    if not traffic:
        return Tier2Verdict(False, groups, names,
                            "no traffic-side signal; groups E/F cannot establish Tier 2 alone")
    if len(groups) < 2:
        return Tier2Verdict(False, groups, names,
                            f"only one signal group ({traffic[0]}); threshold is two distinct groups")
    return Tier2Verdict(True, groups, names,
                        f"{len(groups)} signal groups: {'+'.join(groups)}")


# =============================================================================
# Canary
# =============================================================================

CANARY_RE = re.compile(r"CNRY-[A-Z0-9\-]+-[0-9a-f]{8}")

# Base64-ish runs long enough to plausibly contain an encoded prompt.
_B64_CANARY_RE = re.compile(rb"[A-Za-z0-9+/_\-]{24,}={0,2}")


def assign_tier(ai_hosts: list[str], relay_hosts: list[str], pinning_hosts: list[str],
                n_flows: int, n_hosts: int) -> tuple[str, str]:
    """An app's tier from what one capture saw (protocol/evidence_taxonomy.md §5).

    `pinning_hosts` must already exclude platform hosts: Apple's own services
    reject the proxy on every device, trusted or not, and counting them made
    every session without an AI flow look pinned.
    """
    if ai_hosts:
        return "tier1_confirmed_direct", f"flow(s) to known AI host(s): {', '.join(sorted(ai_hosts))}"
    if relay_hosts:
        return "tier2_inferred_relay", f"Tier 2 threshold met at: {', '.join(sorted(relay_hosts))}"
    if pinning_hosts:
        return ("tier3_unresolved",
                f"T3a pinning: client rejected our certificate for {', '.join(sorted(pinning_hosts))}")
    if n_flows == 0:
        return ("tier3_unresolved",
                "T3c proxy bypass suspected: the session captured NO flows at all. "
                "This is not a clean negative — an app using low-level networking "
                "APIs ignores the system proxy and produces silence. Retest with "
                "VPN-based transparent interception before recording T3c.")
    return ("clean_negative",
            f"interception demonstrably worked ({n_flows} flows decrypted across {n_hosts} "
            f"hosts) and no AI-bound flow was observed")


def make_canary(app_id: str) -> str:
    """`CNRY-APP-07-1a2b3c4d` - one per app, logged before the session."""
    return f"CNRY-{app_id}-{secrets.token_hex(4)}"


def find_canary(body: bytes | str | None, canary: str) -> str:
    """Look for the canary raw, case-folded, unicode-escaped, or base64.

    Two things worth knowing. Percent-encoding leaves the canary byte-identical
    since it's all unreserved characters, so the raw check already covers
    form-encoded bodies. And base64 has to be found by decoding blobs, not by
    encoding the canary and searching - the output shifts with the canary's offset
    in the payload.
    """
    if not body or not canary:
        return ""
    raw = body if isinstance(body, bytes) else body.encode("utf-8", "replace")
    text = raw.decode("utf-8", errors="replace")
    c = canary

    if c in text:
        return "raw"
    if c.lower() in text.lower():
        return "case_insensitive"

    # JSON \uXXXX escapes - some clients apply these to every non-alphanumeric
    if "\\u" in text:
        try:
            unescaped = text.encode().decode("unicode_escape")
            if c in unescaped or c.lower() in unescaped.lower():
                return "unicode_escaped"
        except (UnicodeDecodeError, UnicodeEncodeError):
            pass

    for m in _B64_CANARY_RE.finditer(raw[:4_000_000]):
        blob = m.group(0)
        pad = blob + b"=" * (-len(blob) % 4)
        for dec in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                out = dec(pad).decode("utf-8", errors="replace")
            except (binascii.Error, ValueError):
                continue
            if c in out or c.lower() in out.lower():
                return "base64"

    # last resort: canary split across whitespace or markup
    compact = re.sub(r"[^A-Za-z0-9\-]", "", text)
    if c in compact:
        return "whitespace_split"
    return ""


# =============================================================================
# Fixed test image
# =============================================================================

_B64_BLOB_RE = re.compile(rb"[A-Za-z0-9+/_\-]{512,}={0,2}")


def find_image(body: bytes | None, sha256_hex: str) -> str:
    """Detect the fixed test image raw, inside multipart, or base64-encoded."""
    if not body or not sha256_hex:
        return ""
    target = sha256_hex.lower()

    if hashlib.sha256(body).hexdigest() == target:
        return "raw"

    # multipart: hash each part's payload
    for part in re.split(rb"--[-A-Za-z0-9]{8,}", body):
        idx = part.find(b"\r\n\r\n")
        if idx == -1:
            continue
        payload = part[idx + 4:].rstrip(b"\r\n-")
        if payload and hashlib.sha256(payload).hexdigest() == target:
            return "multipart"

    for m in _B64_BLOB_RE.finditer(body[:8_000_000]):
        blob = m.group(0)
        pad = blob + b"=" * (-len(blob) % 4)
        for dec in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                if hashlib.sha256(dec(pad)).hexdigest() == target:
                    return "base64"
            except (binascii.Error, ValueError):
                continue
    return ""


# =============================================================================
# Redaction
# =============================================================================

_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), "sk-<REDACTED>"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}"), "sk-ant-<REDACTED>"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "AIza<REDACTED>"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}", re.I), "Bearer <REDACTED>"),
    (re.compile(r"\bey[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{6,}"), "<JWT_REDACTED>"),
    (re.compile(r'("(?:api[_\-]?key|apikey|access[_\-]?token|refresh[_\-]?token|'
                r'authorization|password|secret)"\s*:\s*")[^"]{4,}(")', re.I), r"\1<REDACTED>\2"),
)

SENSITIVE_HEADERS = frozenset({
    "authorization", "x-api-key", "api-key", "cookie", "set-cookie",
    "proxy-authorization", "x-goog-api-key", "x-auth-token", "x-session-token",
})


def redact(text: str | bytes | None, limit: int = 600) -> str:
    """Strip credentials and truncate, for the flow excerpt.

    Full bodies only go under captures/, which is gitignored. The excerpt is there
    so a flow is recognisable without opening the raw capture, and it mustn't carry
    a key that's still live.
    """
    if not text:
        return ""
    s = text.decode("utf-8", errors="replace") if isinstance(text, bytes) else text
    for pat, sub in _REDACTIONS:
        s = pat.sub(sub, s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit] + ("…" if len(s) > limit else "")


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    return {k: ("<REDACTED>" if k.lower() in SENSITIVE_HEADERS else v)
            for k, v in headers.items()}
