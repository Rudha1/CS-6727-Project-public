"""Session log, canary, and the fixed test image.

The canary is what separates "this app talks to OpenAI" from "my content went
to OpenAI". Only the second supports R2 or R4.

consent_ordering decides R10, so both timestamps have to come off the same
clock - the consent moment gets stamped by a keypress during the session, never
typed in afterwards.
"""

from __future__ import annotations

import argparse
import json
import struct
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from . import paths
from .detectors import make_canary
from .schemas import COLUMNS
from .util import atomic_write_json, read_csv, rel, sha256_file, utc_now_iso, write_csv

CANARY_LOG = paths.PRIVATE / "canaries.json"
TEST_IMAGE = paths.ROOT / "assets" / "test_image.png"

ISO_MS = "%Y-%m-%dT%H:%M:%S.%fZ"


# =============================================================================
# Fixed test image
# =============================================================================

def _png(width: int = 64, height: int = 64) -> bytes:
    """A deterministic 64x64 RGB PNG, no image library needed.

    Deterministic so the SHA-256 is stable across machines and runs - that hash is
    what the capture addon matches against, and an image that changed between runs
    would just quietly stop matching.
    """
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # filter type 0 (None)
        for x in range(width):
            rows += bytes(((x * 4) % 256, (y * 4) % 256, ((x ^ y) * 4) % 256))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
            + chunk(b"IEND", b""))


def ensure_test_image() -> tuple[Path, str]:
    """Create the fixed test image if absent; return its path and SHA-256."""
    if not TEST_IMAGE.exists():
        TEST_IMAGE.parent.mkdir(parents=True, exist_ok=True)
        TEST_IMAGE.write_bytes(_png())
    return TEST_IMAGE, sha256_file(TEST_IMAGE)


# =============================================================================
# Canary
# =============================================================================

def _load_canaries() -> dict[str, Any]:
    if CANARY_LOG.exists():
        try:
            return json.loads(CANARY_LOG.read_text())
        except json.JSONDecodeError:
            return {}
    return {}


def get_canary(app_id: str) -> str | None:
    return (_load_canaries().get(app_id) or {}).get("canary")


def generate_canary(app_id: str, force: bool = False) -> str:
    """Generate and log this app's canary. Idempotent unless `force`.

    Re-generating mid-study would orphan an already-captured session, so an
    existing canary is returned rather than replaced.
    """
    paths.ensure_dirs()
    log = _load_canaries()
    if app_id in log and not force:
        return log[app_id]["canary"]
    c = make_canary(app_id)
    log[app_id] = {"canary": c, "generated_at": utc_now_iso()}
    atomic_write_json(CANARY_LOG, log)
    return c


# =============================================================================
# Session log
# =============================================================================

def load_sessions() -> list[dict[str, str]]:
    return read_csv(paths.SESSION_LOG_CSV)


def upsert_session(row: dict[str, Any]) -> None:
    rows = [r for r in load_sessions() if r.get("app_id") != row.get("app_id")]
    rows.append({k: row.get(k, "") for k in COLUMNS["session_log"]})
    write_csv(paths.SESSION_LOG_CSV, rows, COLUMNS["session_log"],
              sort_key=lambda r: r["app_id"])


def read_summary(app_id: str) -> dict[str, Any] | None:
    p = paths.session_dir(app_id) / "session_summary.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError:
        return None


DONE, PARTIAL, NOT_STARTED = "done", "partial", "not_started"


def session_status(app_id: str, sessions: list[dict[str, str]] | None = None
                   ) -> tuple[str, str]:
    """done / partial / not_started, with the reason for anything not done.

    A session only counts as done with a summary from mitmdump, a logged row with
    an end time, and at least one flow. Anything less is partial, so an
    interrupted run can't pass for a finished one.
    """
    d = paths.session_dir(app_id)
    sessions = sessions if sessions is not None else load_sessions()
    row = next((r for r in sessions if r.get("app_id") == app_id), None)
    summary = read_summary(app_id)
    if summary is None and row is None and not (d / "flows.jsonl").exists():
        return NOT_STARTED, ""
    if summary is None:
        return PARTIAL, "no session_summary.json (capture stopped before mitmdump exited cleanly)"
    if row is None or not row.get("end") or not row.get("minutes"):
        return PARTIAL, "no completed session log row (interrupted before logging)"
    if summary.get("proxy_bypass_suspected"):
        return PARTIAL, "zero flows captured (proxy bypass suspected), retest"
    return DONE, f"tier {summary.get('tier', '?')}"


def archive_partial(app_id: str) -> Path | None:
    """Move a partial capture aside so a re-run starts clean.

    mitmdump appends to flows.jsonl, so re-running into the same directory would
    mix two attempts under one summary.
    """
    d = paths.session_dir(app_id)
    if not d.exists() or not any(d.iterdir()):
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = d.with_name(f"{d.name}.partial-{stamp}")
    d.rename(dest)
    return dest


def prepare(app_id: str, force: bool = False) -> int:
    """Ready the capture directory: refuse a done app, archive a partial one."""
    status, why = session_status(app_id)
    if status == DONE and not force:
        print(f"{app_id} is already done ({why}). Use FORCE=1 to capture again.")
        return 1
    if status != NOT_STARTED or force:
        dest = archive_partial(app_id)
        if dest:
            print(f"{app_id}: previous attempt moved to {rel(dest)}")
    return 0


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    for fmt in (ISO_MS, "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(ts, fmt).replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
    return None


def consent_ordering(app_id: str, consent_timestamp: str | None = None,
                     summary: dict[str, Any] | None = None) -> dict[str, Any]:
    """Work out consent_before_first_ai_call, which decides R10.

    Compares the stamped consent moment against the first AI-bound flow. The
    canary-bearing flow wins over the first flow to an AI host: a handshake or
    model-list call before the consent screen isn't the sharing the guideline is
    about.

    Returns no_consent_screen and unknown as distinct values, never false - false
    would assert a violation we didn't observe.
    """
    summary = summary if summary is not None else read_summary(app_id)
    if summary is None:
        return {"value": "unknown", "reason": "no session summary captured",
                "consent_timestamp": consent_timestamp or "",
                "first_ai_flow_timestamp": ""}

    first_canary = summary.get("first_canary_flow_timestamp")
    first_ai = summary.get("first_ai_flow_timestamp")
    chosen = first_canary or first_ai
    basis = ("first canary-bearing flow" if first_canary
             else "first flow to a known AI host" if first_ai else "")

    if not chosen:
        return {"value": "unknown",
                "reason": "no AI-bound flow was observed, so there is nothing to order against",
                "consent_timestamp": consent_timestamp or "",
                "first_ai_flow_timestamp": ""}

    if not consent_timestamp:
        return {"value": "no_consent_screen",
                "reason": f"no consent screen was stamped; {basis} at {chosen}",
                "consent_timestamp": "", "first_ai_flow_timestamp": chosen}

    c, f = _parse(consent_timestamp), _parse(chosen)
    if c is None or f is None:
        return {"value": "unknown", "reason": "unparseable timestamp",
                "consent_timestamp": consent_timestamp,
                "first_ai_flow_timestamp": chosen}

    delta = (f - c).total_seconds()
    # the consent stamp is a keypress, so a gap shorter than a human reaction
    # can't say which came first
    margin = float(yaml.safe_load(paths.CAPTURE_YAML.read_text())["consent_margin_seconds"])
    if abs(delta) < margin:
        return {"value": "unknown",
                "reason": (f"consent stamped {abs(delta):.1f}s from the {basis}, inside "
                           f"the {margin:g}s keypress margin"),
                "consent_timestamp": consent_timestamp, "first_ai_flow_timestamp": chosen,
                "delta_seconds": round(delta, 1)}
    return {
        "value": "true" if delta >= 0 else "false",
        "reason": (f"consent stamped {abs(delta):.1f}s "
                   f"{'before' if delta >= 0 else 'AFTER'} the {basis}"),
        "consent_timestamp": consent_timestamp,
        "first_ai_flow_timestamp": chosen,
        "delta_seconds": round(delta, 1),
    }


# =============================================================================
# CLI
# =============================================================================

def cmd_canary(app_id: str, force: bool = False) -> int:
    if not app_id:
        print("Usage: make canary APP=APP-07")
        return 2
    c = generate_canary(app_id, force=force)
    img, sha = ensure_test_image()
    print(f"{app_id}")
    print("=" * 72)
    print(f"  canary:      {c}")
    print(f"  logged to:   {rel(CANARY_LOG)}  (gitignored)")
    print(f"  test image:  {rel(img)}")
    print(f"  image sha256:{sha}")
    print("=" * 72)
    print("  Type the canary VERBATIM into the app's AI feature, inside the")
    print("  fixed prompt from protocol/interaction_script.md step 4.")
    print()
    print("  Start the capture with:")
    print(f"    make capture APP={app_id}")
    return 0


def cmd_status() -> int:
    """Done / partial / not started for every sampled app."""
    ids = [r["app_id"] for r in read_csv(paths.SAMPLE_CSV)]
    sessions = load_sessions()
    ids += sorted({r["app_id"] for r in sessions} - set(ids))
    if not ids:
        print("No sample yet. Run: make sample")
        return 1
    groups: dict[str, list[tuple[str, str]]] = {DONE: [], PARTIAL: [], NOT_STARTED: []}
    for a in ids:
        st, why = session_status(a, sessions)
        groups[st].append((a, why))
    print(f"Sessions — {len(ids)} apps")
    print("=" * 72)
    for st in (DONE, PARTIAL, NOT_STARTED):
        print(f"  {st:<12} {len(groups[st])}")
    print("=" * 72)
    for a, why in groups[PARTIAL]:
        print(f"  PARTIAL {a}: {why}")
    if groups[NOT_STARTED]:
        print(f"  not started: {' '.join(a for a, _ in groups[NOT_STARTED])}")
    if groups[PARTIAL]:
        print()
        print("  Partial sessions are not counted. Re-running one archives the old")
        print("  attempt first: make capture APP=<id>  or  make capture-batch")
    return 0


def cmd_check(app_id: str) -> int:
    """Report what a finished session produced, and the consent ordering."""
    if not app_id:
        return cmd_status()
    s = read_summary(app_id)
    if s is None:
        print(f"No session summary for {app_id} at "
              f"{rel(paths.session_dir(app_id) / 'session_summary.json')}")
        status, why = session_status(app_id)
        print(f"  status: {status.upper()}{' — ' + why if why else ''}")
        return 1
    row = next((r for r in load_sessions() if r["app_id"] == app_id), {})
    order = consent_ordering(app_id, row.get("consent_timestamp") or None, s)

    print(f"{app_id} — session summary")
    print("=" * 72)
    print(f"  tier:              {s['tier']}")
    print(f"  reason:            {s['tier_reason'][:100]}")
    print(f"  flows / hosts:     {s['n_flows']} / {s['n_hosts']}")
    print(f"  canary hits:       {s['n_canary_hits']}")
    print(f"  TLS failures:      {len(s.get('tls_failures', []))} "
          f"{s.get('tls_failure_hosts', [])}")
    for bucket, hosts in (s.get("hosts_by_bucket") or {}).items():
        print(f"  {bucket:<22} {len(hosts)} host(s)")
    if s.get("tier1_providers"):
        print(f"  tier 1 providers:  {', '.join(s['tier1_providers'])}")
    if s.get("tier2_relay_hosts"):
        print(f"  tier 2 relays:     {', '.join(s['tier2_relay_hosts'])}")
    print("=" * 72)
    status, why = session_status(app_id)
    print(f"  status:            {status.upper()}{' — ' + why if status != DONE else ''}")
    print("=" * 72)
    print(f"  consent_before_first_ai_call = {order['value'].upper()}")
    print(f"    {order['reason']}")
    if order["value"] == "false":
        print("    -> R10 candidate: permission solicited after the transmission.")
    if s.get("proxy_bypass_suspected"):
        print()
        print("  WARNING: no flows captured. Do NOT record this as a clean negative.")
        print("  Retest with VPN-based transparent interception (evidence_taxonomy T3c).")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.session")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("canary")
    c.add_argument("--app", required=True)
    c.add_argument("--force", action="store_true")
    k = sub.add_parser("check")
    k.add_argument("--app", default="")
    pr = sub.add_parser("prepare", help="archive a partial capture before re-running")
    pr.add_argument("--app", required=True)
    pr.add_argument("--force", action="store_true")
    sub.add_parser("image", help="create/show the fixed test image")
    a = ap.parse_args(argv)

    if a.cmd == "canary":
        return cmd_canary(a.app, a.force)
    if a.cmd == "check":
        return cmd_check(a.app)
    if a.cmd == "prepare":
        return prepare(a.app, a.force)
    img, sha = ensure_test_image()
    print(f"{rel(img)}\nsha256 {sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
