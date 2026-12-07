"""mitmproxy addon that records one capture session.

    mitmdump -s src/audit/mitm_addon.py --set app_id=APP-07 --set session_dir=captures/APP-07

or just `make capture APP=APP-07`, which fills in the canary and image hash.

Writes flows.jsonl (one record per flow or WebSocket message, bodies redacted),
full bodies for the flows that matter, and session_summary.json.

A session with zero flows is recorded as proxy_bypass_suspected rather than a
clean negative - an app can ignore the system proxy entirely, and that looks
like silence rather than an error.
"""

from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# mitmdump loads this file as a script, not as a package module, so the package
# root has to be on sys.path before the audit imports below.
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from audit.classify import Classifier  # noqa: E402
from audit.detectors import (assign_tier, detect_all, find_canary, find_image,  # noqa: E402
                             redact, redact_headers, tier2_verdict)

from mitmproxy import ctx, http  # noqa: E402  (provided by the mitmproxy runtime)

MAX_BODY_BYTES = 8 * 1024 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class AuditAddon:
    def __init__(self) -> None:
        self.app_id = "UNKNOWN"
        self.session_dir = Path("captures/UNKNOWN")
        self.canary = ""
        self.image_sha256 = ""
        self.classifier: Classifier | None = None

        self.started = time.time()
        self.n_flows = 0
        self.hosts: dict[str, dict] = {}
        self.tls_failures: list[dict] = []
        self.canary_hits: list[dict] = []
        self.image_hits: list[dict] = []
        self.first_ai_flow: str | None = None
        self.first_canary_flow: str | None = None
        self.signals_by_host: dict[str, set[str]] = defaultdict(set)
        self._fh = None

    # --- lifecycle -----------------------------------------------------------

    def load(self, loader) -> None:
        loader.add_option("app_id", str, "UNKNOWN", "Pseudonymous app id, e.g. APP-07")
        loader.add_option("session_dir", str, "", "Capture directory for this session")
        loader.add_option("canary", str, "", "Canary string for this session")
        loader.add_option("image_sha256", str, "", "SHA-256 of the fixed test image")

    def configure(self, updated) -> None:
        self.app_id = ctx.options.app_id or "UNKNOWN"
        self.session_dir = Path(ctx.options.session_dir or f"captures/{self.app_id}")
        self.canary = ctx.options.canary or ""
        self.image_sha256 = (ctx.options.image_sha256 or "").lower()

    def running(self) -> None:
        (self.session_dir / "bodies").mkdir(parents=True, exist_ok=True)
        self._fh = open(self.session_dir / "flows.jsonl", "a", encoding="utf-8")
        self.classifier = Classifier()
        ctx.log.info(f"[audit] {self.app_id} -> {self.session_dir}")
        ctx.log.info(f"[audit] canary: {self.canary or '(none — run `make canary APP=' + self.app_id + '`)'}")
        if not self.canary:
            ctx.log.warn("[audit] NO CANARY SET: flows can show the app contacted a "
                         "provider, but not that YOUR content was in them. "
                         "Rules R2 and R4 require a canary-backed flow.")

    def done(self) -> None:
        self._write_summary()
        if self._fh:
            self._fh.close()

    # --- TLS -----------------------------------------------------------------

    def tls_failed_client(self, data) -> None:
        """The app rejected our certificate - a Tier 3 (T3a) pinning signal."""
        host = ""
        try:
            host = data.context.server.address[0] if data.context.server.address else ""
            host = data.client_hello.sni or host
        except Exception:
            pass
        self.tls_failures.append({
            "ts": _now(), "host": host or "(unknown)",
            "error": str(getattr(data, "conn", None) and getattr(data.conn, "error", "")) or "client rejected certificate",
        })
        ctx.log.warn(f"[audit] TLS rejected by client for {host or '(unknown)'} "
                     f"— pinning candidate (T3a)")

    # --- flows ---------------------------------------------------------------

    def response(self, flow: http.HTTPFlow) -> None:
        self._record(flow)

    def error(self, flow: http.HTTPFlow) -> None:
        if isinstance(flow, http.HTTPFlow) and flow.response is None:
            self._record(flow, errored=True)

    def websocket_message(self, flow: http.HTTPFlow) -> None:
        """Each WebSocket message is recorded as its own flow: chat and speech
        features stream over a socket the HTTP hooks never see past the upgrade."""
        msg = flow.websocket.messages[-1]
        body = msg.content or b""
        self._inspect(flow, method="WS-SEND" if msg.from_client else "WS-RECV",
                      req_body=body if msg.from_client else b"",
                      resp_body=b"" if msg.from_client else body,
                      status=101, req_ct="", resp_ct="", url="", headers={})

    def _record(self, flow: http.HTTPFlow, errored: bool = False) -> None:
        resp = flow.response
        self._inspect(flow, method=flow.request.method,
                      req_body=flow.request.raw_content or b"",
                      resp_body=(resp.raw_content or b"") if resp is not None else b"",
                      status=resp.status_code if resp is not None else None,
                      req_ct=flow.request.headers.get("content-type", ""),
                      resp_ct=resp.headers.get("content-type", "") if resp is not None else "",
                      url=flow.request.url, headers=dict(flow.request.headers),
                      errored=errored)

    def _inspect(self, flow: http.HTTPFlow, *, method: str, req_body: bytes, resp_body: bytes,
                 status: int | None, req_ct: str, resp_ct: str, url: str, headers: dict,
                 errored: bool = False) -> None:
        assert self.classifier is not None
        self.n_flows += 1
        ts = _now()
        host = flow.request.pretty_host
        cl = self.classifier.classify(host)

        # Tier 2 signals: never evaluated for platform plumbing.
        signals = [] if cl.ignored_for_tier2 else detect_all(
            request_body=req_body[:MAX_BODY_BYTES],
            response_body=resp_body[:MAX_BODY_BYTES],
            response_content_type=resp_ct,
            request_content_type=req_ct,
        )
        verdict = tier2_verdict(signals)

        canary_where = find_canary(req_body, self.canary) if self.canary else ""
        # search-style features put the user's text in the query string
        if self.canary and not canary_where and url and find_canary(url, self.canary):
            canary_where = "url"
        image_where = find_image(req_body, self.image_sha256) if self.image_sha256 else ""

        rec = {
            "ts": ts,
            "app_id": self.app_id,
            "host": host,
            "path": flow.request.path.split("?", 1)[0][:200],
            "method": method,
            "status": status,
            "errored": errored,
            "request_content_type": req_ct[:80],
            "response_content_type": resp_ct[:80],
            "request_bytes": len(req_body),
            "response_bytes": len(resp_body),
            "bucket": cl.bucket,
            "bucket_subtag": cl.subtag,
            "tier1_match": cl.provider if cl.is_ai else "",
            "tier1_aggregator": cl.aggregator if cl.is_ai else False,
            "fingerprint_verified": cl.verified if cl.is_ai else None,
            "tier2_signals": [s.as_str() for s in signals],
            "tier2_groups": verdict.groups,
            "tier2_threshold_met": verdict.met,
            "canary_hit": bool(canary_where),
            "canary_encoding": canary_where,
            "image_hit": bool(image_where),
            "image_encoding": image_where,
            "ignored_for_tier2": cl.ignored_for_tier2,
            "request_excerpt": redact(req_body[:4000]),
            "response_excerpt": redact(resp_body[:4000]),
            "request_headers": redact_headers(headers),
        }
        self._fh.write(json.dumps(rec) + "\n")
        self._fh.flush()

        h = self.hosts.setdefault(host, {
            "bucket": cl.bucket, "subtag": cl.subtag, "provider": cl.provider,
            "aggregator": cl.aggregator, "verified": cl.verified,
            "flows": 0, "canary_hits": 0, "image_hits": 0,
            "tier2_threshold_met": False, "first_seen": ts,
        })
        h["flows"] += 1
        h["tier2_threshold_met"] = h["tier2_threshold_met"] or verdict.met
        for s in signals:
            self.signals_by_host[host].add(s.as_str())

        if cl.is_ai and self.first_ai_flow is None:
            self.first_ai_flow = ts

        if canary_where:
            h["canary_hits"] += 1
            self.canary_hits.append({"ts": ts, "host": host, "bucket": cl.bucket,
                                     "encoding": canary_where, "path": rec["path"]})
            if self.first_canary_flow is None:
                self.first_canary_flow = ts
            ctx.log.info(f"[audit] CANARY -> {host} ({canary_where})")
        if image_where:
            h["image_hits"] += 1
            self.image_hits.append({"ts": ts, "host": host, "encoding": image_where})

        # Full bodies only for flows that matter, to keep sessions manageable.
        if cl.is_ai or canary_where or image_where or verdict.met:
            self._dump_bodies(rec, req_body, resp_body)

    def _dump_bodies(self, rec: dict, req: bytes, resp: bytes) -> None:
        d = self.session_dir / "bodies"
        stem = f"{self.n_flows:05d}-{rec['host'].replace(':', '_')}"
        try:
            if req:
                (d / f"{stem}.request").write_bytes(req[:MAX_BODY_BYTES])
            if resp:
                (d / f"{stem}.response").write_bytes(resp[:MAX_BODY_BYTES])
        except OSError as e:
            ctx.log.warn(f"[audit] could not write bodies for {stem}: {e}")

    # --- summary -------------------------------------------------------------

    def _write_summary(self) -> None:
        by_bucket: dict[str, list[str]] = defaultdict(list)
        for host, h in self.hosts.items():
            by_bucket[h["bucket"]].append(host)

        tier1 = sorted({h["provider"] for h in self.hosts.values()
                        if h["bucket"] == "ai_inference" and h["provider"]})
        relay = sorted(h for h, v in self.hosts.items()
                       if v["bucket"] == "first_party_infra" and v["tier2_threshold_met"])

        # Apple's own services reject the proxy on every device; their failures
        # are kept, but never count as the app pinning
        platform = [f for f in self.tls_failures if self.classifier is not None
                    and self.classifier.classify(f["host"]).ignored_for_tier2]
        pinning = [f for f in self.tls_failures if f not in platform]
        tier, reason = assign_tier(by_bucket.get("ai_inference", []), relay,
                                   sorted({f["host"] for f in pinning}), self.n_flows, len(self.hosts))

        summary = {
            "app_id": self.app_id,
            "session_dir": str(self.session_dir),
            "generated_at": _now(),
            "duration_seconds": round(time.time() - self.started, 1),
            "canary": self.canary,
            "image_sha256": self.image_sha256,
            "n_flows": self.n_flows,
            "n_hosts": len(self.hosts),
            "tier": tier,
            "tier_reason": reason,
            "proxy_bypass_suspected": self.n_flows == 0,
            "hosts_by_bucket": {k: sorted(v) for k, v in sorted(by_bucket.items())},
            "tier1_providers": tier1,
            "tier1_aggregators": sorted({h["provider"] for h in self.hosts.values()
                                         if h["bucket"] == "ai_inference" and h["aggregator"]}),
            "tier2_relay_hosts": relay,
            "tier2_signals_by_host": {h: sorted(s) for h, s in sorted(self.signals_by_host.items()) if s},
            "canary_hits": self.canary_hits,
            "n_canary_hits": len(self.canary_hits),
            "image_hits": self.image_hits,
            "tls_failures": pinning,
            "tls_failure_hosts": sorted({f["host"] for f in pinning}),
            "tls_failures_platform_hosts": sorted({f["host"] for f in platform}),
            "first_ai_flow_timestamp": self.first_ai_flow,
            "first_canary_flow_timestamp": self.first_canary_flow,
            "hosts": {h: v for h, v in sorted(self.hosts.items())},
        }
        out = self.session_dir / "session_summary.json"
        out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        try:
            ctx.log.info(f"[audit] {self.app_id}: {self.n_flows} flows, "
                         f"{len(self.hosts)} hosts, tier={tier}, "
                         f"canary hits={len(self.canary_hits)}, "
                         f"pinning candidates={len(pinning)}")
        except Exception:
            pass


addons = [AuditAddon()]
