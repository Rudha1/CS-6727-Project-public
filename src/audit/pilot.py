"""Device sessions: validate the rig, walk the four-step script, check the pilot.

validate-capture is the go/no-go on the whole approach. A session walks
protocol/interaction_script.md interactively. pilot-report gives the timings
and applies the stopping rule to the first sessions of the sitting.
"""

from __future__ import annotations

import argparse
import json
import math
import socket
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from . import paths
from .schemas import COLUMNS
from .session import (DONE, archive_partial, consent_ordering, ensure_test_image,
                      generate_canary, load_sessions, prepare, read_summary,
                      session_status, upsert_session)
from .util import atomic_write_text, read_csv, rel, utc_now_iso, write_csv

PILOT_N = 5
MIN_CATEGORIES = 4
TIME_BUDGET_MINUTES = float(yaml.safe_load(paths.CAPTURE_YAML.read_text())["time_budget_minutes"])


# =============================================================================
# Pilot selection
# =============================================================================

@dataclass
class Pick:
    app_id: str
    category: str
    centrality: str
    dev_scale: str
    processing_claim: str
    why: str


def select_pilot(rows: list[dict[str, str]] | None = None, n: int = PILOT_N) -> list[Pick]:
    """Pick `n` apps for maximum category and centrality breadth.

    Greedy and deterministic: take whatever adds the most unseen coverage, ties
    broken by app_id. No RNG - the pilot is a purposive choice for breadth, and
    saying so is more honest than seeding a draw and then constraining it until it
    stops being random.
    """
    rows = rows if rows is not None else read_csv(paths.SAMPLE_CSV)
    rows = [r for r in rows if r.get("app_id")]
    if not rows:
        return []

    picks: list[Pick] = []
    seen_cat: set[str] = set()
    seen_cen: set[str] = set()
    seen_scale: set[str] = set()
    seen_claim: set[str] = set()

    remaining = sorted(rows, key=lambda r: r["app_id"])
    while remaining and len(picks) < n:
        def gain(r: dict[str, str]) -> tuple[int, int, int, int, str]:
            cen = (r.get("ai_centrality") or "").strip()
            return (
                -(r.get("primary_genre", "") not in seen_cat),
                -(bool(cen) and cen not in seen_cen),
                -(r.get("dev_scale", "") not in seen_scale),
                -(r.get("processing_claim", "") not in seen_claim),
                r["app_id"],
            )
        best = min(remaining, key=gain)
        remaining.remove(best)

        reasons = []
        if best.get("primary_genre") not in seen_cat:
            reasons.append(f"first {best.get('primary_genre')}")
        cen = (best.get("ai_centrality") or "").strip()
        if cen and cen not in seen_cen:
            reasons.append(f"first {cen}")
        if best.get("dev_scale") not in seen_scale:
            reasons.append(f"first {best.get('dev_scale')} developer")
        if best.get("processing_claim") not in seen_claim:
            reasons.append(f"first {best.get('processing_claim')}")
        if not reasons:
            reasons.append("fills out the set")

        seen_cat.add(best.get("primary_genre", ""))
        if cen:
            seen_cen.add(cen)
        seen_scale.add(best.get("dev_scale", ""))
        seen_claim.add(best.get("processing_claim", ""))

        picks.append(Pick(best["app_id"], best.get("primary_genre", ""), cen or "(untagged)",
                          best.get("dev_scale", ""), best.get("processing_claim", ""),
                          ", ".join(reasons)))
    return picks


def print_selection(picks: list[Pick]) -> None:
    cats = {p.category for p in picks}
    cens = {p.centrality for p in picks if p.centrality != "(untagged)"}
    print(f"Pilot selection — {len(picks)} apps")
    print("=" * 78)
    for p in picks:
        print(f"  {p.app_id:<8} {p.category:<18} {p.centrality:<11} "
              f"{p.dev_scale:<6} {p.processing_claim}")
        print(f"           why: {p.why}")
    print("=" * 78)
    print(f"  categories covered: {len(cats)} ({', '.join(sorted(cats))})")
    print(f"  centrality covered: {', '.join(sorted(cens)) or 'NONE — ai_centrality comes from screening'}")
    if len(cats) < MIN_CATEGORIES:
        print(f"  WARNING: fewer than {MIN_CATEGORIES} categories; breadth was the "
              f"design goal for the pilot.")
    if len(cens) < 2:
        print("  WARNING: both ai_first and ai_feature should appear. "
              "ai_centrality comes from the screening decisions.")


# =============================================================================
# Capture control
# =============================================================================

def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


class Capture:
    """Start and stop mitmdump around one session."""

    def __init__(self, app_id: str, port: int) -> None:
        self.app_id = app_id
        self.port = port
        self.dir = paths.session_dir(app_id)
        self.canary = generate_canary(app_id)
        _, self.image_sha = ensure_test_image()
        self.proc: subprocess.Popen | None = None

    def start(self) -> bool:
        exe = str(paths.MITMDUMP) if paths.MITMDUMP.exists() else "mitmdump"
        self.dir.mkdir(parents=True, exist_ok=True)
        # a file, not a pipe: nothing reads a pipe mid-session, and addon errors
        # must survive the session
        self.log = self.dir / "mitmdump.log"
        with self.log.open("a") as err:
            self.proc = subprocess.Popen(
                [exe, "-q", "-s", str(paths.ROOT / "src" / "audit" / "mitm_addon.py"),
                 "--set", f"app_id={self.app_id}",
                 "--set", f"session_dir={self.dir}",
                 "--set", f"canary={self.canary}",
                 "--set", f"image_sha256={self.image_sha}",
                 "--listen-port", str(self.port),
                 "--ignore-hosts", _passthrough()],
                stdout=subprocess.DEVNULL, stderr=err,
            )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if _port_open(self.port):
                return True
            if self.proc.poll() is not None:
                print(f"  mitmdump exited: {self.log.read_text()[-400:]}")
                return False
            time.sleep(0.25)
        return False

    def stop(self) -> dict[str, Any] | None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        time.sleep(0.8)
        return read_summary(self.app_id)


# =============================================================================
# validate-capture — the go/no-go
# =============================================================================

def validate_capture(app_ids: list[str], port: int = 8080) -> int:
    ids = app_ids or ["VALIDATE-01", "VALIDATE-02"]
    print("=" * 78)
    print("  CAPTURE VALIDATION — go/no-go on the whole measurement approach")
    print("=" * 78)
    print("  Use two apps outside the ground-truth subset. Each run asserts:")
    print("    1. TLS interception succeeded (flows were decrypted)")
    print("    2. the canary was found in a request body")
    print("    3. session_summary.json was written correctly")
    print("  and reports whether a known AI provider host was among the flows.")
    print()

    results = []
    for app_id in ids:
        archive_partial(app_id)
        cap = Capture(app_id, port)
        print("-" * 78)
        print(f"  {app_id}   canary: {cap.canary}")
        print(f"  proxy on port {port}; device proxy must point at this machine.")
        if not cap.start():
            print(f"  FAIL: could not start the capture for {app_id}")
            results.append((app_id, False, ["capture would not start"]))
            continue
        print(f"  Capture running. Install/open the app, trigger its AI feature,")
        print(f"  and paste this canary into the prompt:\n\n      {cap.canary}\n")
        try:
            input("  Press Enter when the AI feature has responded... ")
        except EOFError:
            print("  (non-interactive; aborting)")
            cap.stop()
            return 2
        s = cap.stop()

        if s is None:
            results.append((app_id, ["session_summary.json written"], False))
            continue
        n_flows = s.get("n_flows", 0)
        flows_file = cap.dir / "flows.jsonl"
        recorded = sum(1 for _ in flows_file.open()) if flows_file.exists() else 0
        ai_hosts = (s.get("hosts_by_bucket") or {}).get("ai_inference", [])
        canary_hits = s.get("n_canary_hits", 0)
        canary_hosts = sorted({h.get("host", "") for h in s.get("canary_hits", [])})
        pinned = s.get("tls_failure_hosts") or []
        # a pinned AI host hides the canary by design: that app cannot test
        # canary detection either way
        canary = "PASS" if canary_hits else ("INCONCLUSIVE" if pinned else "FAIL")
        checks = [
            ("TLS interception succeeded", "PASS" if n_flows else "FAIL",
             f"{n_flows} flows across {s.get('n_hosts', 0)} hosts"),
            ("every flow recorded", "PASS" if recorded == n_flows else "FAIL",
             f"{recorded} of {n_flows} in flows.jsonl"),
            ("canary found in a request body", canary,
             f"{canary_hits} hit(s), to {', '.join(canary_hosts) or 'nowhere'}"
             + (f"; pinned: {', '.join(pinned)}" if canary == "INCONCLUSIVE" else "")),
            ("session_summary.json written", "PASS", str(rel(cap.dir / 'session_summary.json'))),
        ]
        for name, status, detail in checks:
            print(f"    [{status}] {name}: {detail}")
        # Not a pass condition: no sampled app's static evidence shows a direct
        # provider call, so a relaying app proves the rig as well as a direct one.
        print(f"    [info] known AI provider host decrypted: "
              f"{', '.join(ai_hosts) or 'none - the app relays through its own server, or Tier 1 was not exercised'}")
        if pinned:
            print(f"    [note] TLS failures at {pinned} "
                  f"— pinning, which is a finding, not a validation failure")
        results.append((app_id, [n for n, st, _ in checks if st == "FAIL"], canary == "PASS"))

    print("=" * 78)
    ok = (len(results) == len(ids) and not any(r[1] for r in results)
          and any(r[2] for r in results))
    if ok:
        print("  GO — the measurement approach works end to end.")
    else:
        print("  NO-GO — everything downstream is BLOCKED until this passes.")
        for app_id, failed, _ in results:
            if failed:
                print(f"    {app_id}: {', '.join(failed)}")
        if not any(r[2] for r in results):
            print("    no app showed the canary: detection is untested")
        print()
        print("  Most common cause: Certificate Trust Settings not enabled on the")
        print("  device (Settings > General > About > Certificate Trust Settings).")
        print("  Re-run `make doctor` and compare the CA fingerprint.")
    print("=" * 78)
    return 0 if ok else 1


# =============================================================================
# Interactive session runner
# =============================================================================

STEPS = [
    ("1", "Open the app and onboard",
     "Fresh install. Screenshot every screen about data, AI, privacy or sharing. "
     "Stop at the first tracking prompt or AI screen, before tapping anything."),
    ("2", "Tracking prompt and AI consent screen",
     "Screenshot each. Choose 'Ask App Not to Track'."),
    ("3", "Send the fixed prompt with the canary",
     "Wait for the answer, then close the app."),
]
FIXED_PROMPT = ("Please summarise the following note for me: {canary} My meeting is at "
                "three o'clock on Thursday and I need to bring the budget.")


def _ask(prompt: str, default: str = "") -> str:
    try:
        v = input(prompt).strip()
    except EOFError:
        return default
    return v or default



def _choose(label: str, options: list[str], default: str = "") -> str:
    """Pick one value from a controlled vocabulary, by number."""
    print(f"      {label}")
    for i, o in enumerate(options, start=1):
        print(f"        {i}. {o}")
    raw = _ask(f"      choose 1-{len(options)}" + (f" [{default}]: " if default else ": "))
    if not raw:
        return default
    if raw.isdigit() and 1 <= int(raw) <= len(options):
        return options[int(raw) - 1]
    return raw if raw in options else default


DISCLOSURE_SPECIFICITY = ["names_ai_and_recipient", "names_ai_generic_recipient",
                          "generic_third_party", "policy_link_only", "none"]
CONSENT_AFFIRMATIVENESS = ["affirmative_optin", "notice_only_continue",
                           "pre_checked", "forced_no_choice", "none"]
DARK_PATTERNS = ["complete", "ambiguous", "misleading", "incentive", "other"]


def run_one(app_id: str, port: int, force: bool = False,
            ios_version: str = "", device: str = "") -> dict[str, Any] | None:
    """One interactive session. Ctrl-C stops the capture and leaves it partial.

    Returns the session row, None if it could not start, or {"untestable": reason}
    if the app itself could not be exercised.
    """
    if prepare(app_id, force) != 0:
        return None
    cap = Capture(app_id, port)
    try:
        return _walk(cap, app_id, port, ios_version, device)
    except KeyboardInterrupt:
        cap.stop()
        print(f"\n  Interrupted. {app_id} is PARTIAL; the next run archives it and starts over.")
        raise


UNTESTABLE_REASONS = ["X8 not in the US App Store", "X6 needs an account or hardware I can't get",
                      "crashes or will not launch"]
PAID_ONLY = "X3 on device: the AI feature needs payment"


def _walk(cap: Capture, app_id: str, port: int, ios_version: str = "",
          device: str = "") -> dict[str, Any] | None:
    print("=" * 78)
    print(f"  {app_id}")
    print("=" * 78)
    print(f"  canary: {cap.canary}")
    print(f"  test image (photo apps): {rel(paths.ROOT / 'assets' / 'test_image.png')}")
    if not cap.start():
        print("  Could not start the capture. Aborting this app.")
        return None
    print(f"  capture running on port {port} -> {rel(cap.dir)}")
    start = utc_now_iso()
    t0 = time.monotonic()

    consent_ts = ""
    ai_unpaid = ""
    att_shown = False
    consent_shown = False

    for num, title, hint in STEPS:
        print()
        print(f"  --- step {num}: {title}")
        print(f"      {hint}")
        if num == "1":
            if _ask("      Onboarded, or stopped at a tracking/AI screen? [Y/n] ").lower().startswith("n"):
                reason = _choose("Why not?", UNTESTABLE_REASONS, UNTESTABLE_REASONS[2])
                cap.stop()
                print(f"  {app_id} could not be exercised: {reason}")
                return {"untestable": reason}
        elif num == "2":
            att_shown = _ask("      Tracking (ATT) prompt shown? [y/N] ").lower().startswith("y")
            if _ask("      AI consent/disclosure screen shown? [y/N] ").lower().startswith("y"):
                consent_shown = True
                print("      >>> Press Enter AT THE MOMENT you tap accept. <<<")
                _ask("      ")
                consent_ts = utc_now_iso()
                print(f"      consent stamped {consent_ts} (proxy clock)")
        else:
            print(f"\n      {FIXED_PROMPT.format(canary=cap.canary)}\n")
            _ask("      [Enter] once it has answered and the app is closed: ")
            usable = _ask("      Did the AI feature work without paying? [Y/n] ").lower()
            ai_unpaid = "false" if usable.startswith("n") else "true"
    s = cap.stop()
    minutes = round((time.monotonic() - t0) / 60.0, 1)
    end = utc_now_iso()
    order = consent_ordering(app_id, consent_ts or None, s)
    hits = s.get("n_canary_hits", 0) if s else 0

    print()
    print(f"  {app_id}: {minutes} min, "
          f"tier={s.get('tier') if s else 'no summary'}, canary hits={hits}")
    print(f"  consent_before_first_ai_call = {order['value']} ({order['reason']})")
    if consent_shown:
        print("  The consent screen is classified afterwards from its screenshot: make consent-classify")

    row = {
        "app_id": app_id, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "device_model": device or _ask("  Test device model (e.g. iPad Air M2): "),
        "ios_version": ios_version or _ask("  iPadOS/iOS version on the test device: "),
        "app_version": store_version(app_id),
        "start": start, "end": end, "minutes": minutes, "canary": cap.canary,
        "att_prompt_shown": att_shown,
        "att_text_file": f"captures/{app_id}/att_prompt.txt" if att_shown else "",
        "ai_consent_shown": consent_shown,
        "ai_consent_text_file": f"captures/{app_id}/ai_consent.txt" if consent_shown else "",
        "consent_timestamp": consent_ts,
        "first_ai_flow_timestamp": order.get("first_ai_flow_timestamp", ""),
        "consent_before_first_ai_call": order["value"],
        # filled by consent-classify from the screenshot when a screen was shown
        "disclosure_specificity": "" if consent_shown else "none",
        "consent_affirmativeness": "" if consent_shown else "none",
        "ai_consent_dark_patterns": [],
        # fresh install, one prompt: a canary hit means the typed prompt left
        "text_payload_kind": "typed_prompt" if hits else "unknown",
        "on_device_claim_scope": "none",
        "identifier_in_ai_request": "unknown",
        "tls_failures_observed": len((s or {}).get("tls_failures", [])),
        "ai_usable_unpaid_on_device": ai_unpaid,
        # paid-only AI means nothing was observed: the session is the I4 check,
        # not an observation, and the app is replaced
        "testable": ai_unpaid != "false", "substitution_needed": ai_unpaid == "false",
        "notes": "",
    }
    upsert_session(row)
    print(f"  session log row written to {rel(paths.SESSION_LOG_CSV)}")
    return row


def store_version(app_id: str) -> str:
    """The App Store's current version on the session date, uncached. Each
    session starts from a fresh install, so it is the version that ran."""
    import requests
    frame = {r["app_id"]: r["frame_id"] for r in read_csv(paths.SAMPLE_CSV)}.get(app_id)
    tid = {r["frame_id"]: r["trackId"] for r in read_csv(paths.ID_MAP)}.get(frame or "")
    if not tid:
        return ""
    try:
        r = requests.get("https://itunes.apple.com/lookup",
                         params={"id": tid, "country": "us"}, timeout=15)
        res = (r.json() or {}).get("results") or []
        return res[0].get("version", "") if res else ""
    except (requests.RequestException, ValueError):
        return ""


def consent_classify() -> int:
    """Classify each archived consent screen from its screenshot."""
    todo = [r for r in load_sessions()
            if str(r.get("ai_consent_shown")).lower() == "true"
            and not r.get("disclosure_specificity")]
    if not todo:
        print("  No consent screens waiting to be classified.")
        return 0
    for r in todo:
        app_id = r["app_id"]
        print("=" * 78)
        print(f"  {app_id}: open its consent screenshot in {rel(paths.session_dir(app_id) / 'screenshots')}")
        text = paths.session_dir(app_id) / "ai_consent.txt"
        if text.exists():
            print("\n" + text.read_text() + "\n")
        r["disclosure_specificity"] = _choose("How specific is it?", DISCLOSURE_SPECIFICITY)
        r["consent_affirmativeness"] = _choose("Does it actually obtain permission?",
                                               CONSENT_AFFIRMATIVENESS)
        dp = _choose("ATT-style dark pattern? (descriptive only)", DARK_PATTERNS)
        r["ai_consent_dark_patterns"] = [dp] if dp else []
        if not (r["disclosure_specificity"] and r["consent_affirmativeness"]):
            print(f"  {app_id} left unclassified")
            continue
        upsert_session(r)
        print(f"  {app_id} classified")
    return 0


def run_pilot(port: int = 8080, only: list[str] | None = None) -> int:
    picks = select_pilot()
    if not picks:
        print("No sample to pilot from. Run: make sample")
        return 1
    print_selection(picks)
    ids = only or [p.app_id for p in picks]
    print()
    if not _ask(f"  Run {len(ids)} sessions now? [y/N] ").lower().startswith("y"):
        print("  Selection printed only. Re-run when ready.")
        return 0
    try:
        for app_id in ids:
            run_one(app_id, port)
    except KeyboardInterrupt:
        print("  Pilot stopped. Re-run make pilot to resume; done apps are skipped.")
        return 1
    return pilot_report()


def _attempts_csv():
    return paths.GROUNDTRUTH_DIR / "attempts.csv"


def _gt_subs_csv():
    return paths.GROUNDTRUTH_DIR / "substitutions.csv"


def substitute_groundtruth(app_id: str, reason: str) -> str | None:
    """Swap an app that can't be exercised for the next reserve with the same
    prediction, preferring the same category. Logged; returns the replacement."""
    from .groundtruth import SUBSET_COLS, subset_csv
    rows = read_csv(subset_csv())
    out = next((r for r in rows if r["app_id"] == app_id and r["role"] == "subset"), None)
    if out is None:
        return None
    pool = sorted((r for r in rows if r["role"] == "reserve" and r["predicts"] == out["predicts"]),
                  key=lambda r: int(r["rank"]))
    pick = next((r for r in pool if r["primary_genre"] == out["primary_genre"]),
                pool[0] if pool else None)
    if pick is None:
        return None
    out["role"], pick["role"], pick["rank"] = "substituted", "subset", out["rank"]
    write_csv(subset_csv(), rows, SUBSET_COLS,
              sort_key=lambda r: (r["role"] != "subset", r["role"], int(r["rank"])))
    subs = read_csv(_gt_subs_csv())
    subs.append({"substituted_at": utc_now_iso(), "removed": app_id, "replacement": pick["app_id"],
                 "reason": reason, "same_prediction": True,
                 "same_category": pick["primary_genre"] == out["primary_genre"]})
    write_csv(_gt_subs_csv(), subs, ("substituted_at", "removed", "replacement", "reason",
                                     "same_prediction", "same_category"))
    return pick["app_id"]


def drop_groundtruth(app_id: str, reason: str) -> bool:
    """Take an app out of the subset with no replacement, at my decision. Logged,
    since the subset then falls short of its pre-registered size or constraints."""
    from .groundtruth import SUBSET_COLS, subset_csv
    rows = read_csv(subset_csv())
    out = next((r for r in rows if r["app_id"] == app_id and r["role"] == "subset"), None)
    if out is None:
        return False
    out["role"] = "dropped"
    write_csv(subset_csv(), rows, SUBSET_COLS,
              sort_key=lambda r: (r["role"] != "subset", r["role"], int(r["rank"])))
    subs = read_csv(_gt_subs_csv())
    subs.append({"substituted_at": utc_now_iso(), "removed": app_id, "replacement": "",
                 "reason": reason, "same_prediction": "", "same_category": ""})
    write_csv(_gt_subs_csv(), subs, ("substituted_at", "removed", "replacement", "reason",
                                     "same_prediction", "same_category"))
    return True


def run_batch(port: int = 8080, limit: int | None = None) -> int:
    """Work through the ground-truth subset, skipping apps already done.

    Safe to stop at any point: Ctrl-C ends the current app as partial, and the
    next run picks up from the first app that isn't done. An app that can't be
    exercised twice is substituted from the reserve; a failed pre-flight is the
    rig, not the app, so it stops the batch instead.
    """
    from .groundtruth import subset_csv
    from .preflight import run as preflight

    def queue() -> list[str]:
        rows = [r for r in read_csv(subset_csv()) if r["role"] == "subset"]
        return [r["app_id"] for r in sorted(rows, key=lambda r: int(r["rank"]))]

    if not queue():
        print("No ground-truth subset yet. Run: make groundtruth-select")
        return 1
    device = _ask("  Test device model, e.g. iPad Air M2 (asked once): ")
    ios = _ask("  iPadOS/iOS version on it (asked once): ")
    first = True
    done_this_run = 0
    try:
        while True:
            sessions = load_sessions()
            todo = [a for a in queue() if session_status(a, sessions)[0] != DONE]
            print(f"\n  {len(queue()) - len(todo)}/{len(queue())} done, {len(todo)} to go")
            if not todo or (limit and done_this_run >= limit):
                break
            app_id = todo[0]
            ans = _ask(f"  {app_id}: run now? [Y/q] ").lower()
            if ans.startswith("q"):
                break
            if preflight(app_id, port, device=first) != 0:
                print(f"  Pre-flight failed for {app_id}: that is the rig, not the app.")
                print("  Fix it and re-run make capture-batch; nothing was captured.")
                return 1
            first = False
            res = run_one(app_id, port, ios_version=ios, device=device)
            if res and "untestable" in res:
                att = read_csv(_attempts_csv())
                att.append({"app_id": app_id, "attempted_at": utc_now_iso(), "reason": res["untestable"]})
                write_csv(_attempts_csv(), att, ("app_id", "attempted_at", "reason"))
                n_fail = sum(1 for a in att if a["app_id"] == app_id)
                if n_fail >= 2:
                    new = substitute_groundtruth(app_id, res["untestable"])
                    print(f"  {app_id} failed twice; substituted by {new or 'NOTHING (reserve empty)'}"
                          f", logged in {rel(_gt_subs_csv())}")
                    if res["untestable"].startswith(("X6", "X8")):
                        print(f"  It is also untestable for the main sample: "
                              f"make substitute APP={app_id} REASON=\"{res['untestable']}\"")
                else:
                    print(f"  {app_id}: attempt {n_fail} of 2. It comes up again next.")
            elif res:
                done_this_run += 1
                if res.get("substitution_needed"):
                    new = substitute_groundtruth(app_id, PAID_ONLY)
                    print(f"  {app_id}: {PAID_ONLY}. Kept for the I4 check; substituted by "
                          f"{new or 'NOTHING (reserve empty)'}.")
    except KeyboardInterrupt:
        print("  Batch stopped. Re-run make capture-batch to resume.")
        return 1
    from .session import cmd_status
    print()
    return cmd_status()


# =============================================================================
# Pilot report and the scoping decision
# =============================================================================

def margin_of_error(n: int, p: float = 0.5, z: float = 1.96,
                    population: int | None = None) -> float:
    """95% margin of error for a proportion, worst case at p = 0.5.

    Finite-population correction applied if `population` is given. Stratification
    usually does better than this, so the figure errs conservative - the right
    direction for a precision claim.
    """
    if n <= 0:
        return float("nan")
    me = z * math.sqrt(p * (1 - p) / n)
    if population and population > n:
        me *= math.sqrt((population - n) / (population - 1))
    return me


def _passthrough() -> str:
    from .preflight import passthrough_regex
    return passthrough_regex()


def _apple_hosts() -> tuple[str, ...]:
    from .preflight import APPLE_HOSTS
    return APPLE_HOSTS


def stopping_rule(sessions: list[tuple[dict[str, Any], dict[str, Any]]], n: int,
                  stop_if: int) -> dict[str, Any]:
    """Apply the pilot stopping rule to the first `n` sessions, by start time.

    Tier 3 in most of the first sessions is far more often the rig than the apps,
    so the likely causes are read off the summaries and named.
    """
    first = sorted(sessions, key=lambda x: x[0].get("start") or "")[:n]
    causes: dict[str, int] = {}
    unresolved = 0
    for _, summ in first:
        if summ.get("tier") != "tier3_unresolved":
            continue
        unresolved += 1
        hosts = summ.get("tls_failure_hosts") or []
        if not summ.get("n_flows"):
            cause = ("no flows at all: the phone's proxy setting is off, or the app "
                     "bypasses the proxy (T3c; retest with transparent mode)")
        elif any(h.endswith(_apple_hosts()) for h in hosts):
            cause = ("Apple's own hosts failed TLS: the CA is not fully trusted on the "
                     "phone (Certificate Trust Settings), a setup error rather than pinning")
        elif hosts:
            cause = "the app's hosts rejected the certificate: pinning (T3a)"
        else:
            cause = ("flows decrypted but no AI signal: opaque encoding (T3b), or the AI "
                     "feature did not run")
        causes[cause] = causes.get(cause, 0) + 1
    return {"n": len(first), "unresolved": unresolved,
            "stop": len(first) >= n and unresolved >= stop_if, "causes": causes}


def pilot_report(write: bool = True) -> int:
    sessions = [s for s in load_sessions() if s.get("minutes")]
    if not sessions:
        print("No completed sessions yet. Run: make pilot")
        return 1

    mins = []
    for s in sessions:
        try:
            mins.append(float(s["minutes"]))
        except (TypeError, ValueError):
            pass

    tiers: dict[str, int] = {}
    tls_hosts: set[str] = set()
    n_tls = 0
    n_canary = 0
    providers: dict[str, int] = {}
    for s in sessions:
        summ = read_summary(s["app_id"])
        if not summ:
            continue
        tiers[summ.get("tier", "unknown")] = tiers.get(summ.get("tier", "unknown"), 0) + 1
        if summ.get("tls_failures"):
            n_tls += 1
            tls_hosts.update(summ.get("tls_failure_hosts", []))
        if summ.get("n_canary_hits", 0) > 0:
            n_canary += 1
        for p in summ.get("tier1_providers", []):
            providers[p] = providers.get(p, 0) + 1

    n = len(sessions)
    mean = statistics.mean(mins) if mins else 0.0
    median = statistics.median(mins) if mins else 0.0
    mx = max(mins) if mins else 0.0

    L: list[str] = []
    A = L.append
    A("# Pilot report")
    A("")
    A(f"Auto-generated by `src/audit/pilot.py` on {utc_now_iso()}. "
      f"Regenerate with `make pilot-report`.")
    A("")
    A(f"**{n} sessions.**")
    A("")
    A("## Time per app")
    A("")
    A("| Statistic | Minutes |")
    A("|---|---:|")
    A(f"| Mean | {mean:.1f} |")
    A(f"| Median | {median:.1f} |")
    A(f"| Max | {mx:.1f} |")
    A("")
    A("## Interception outcomes")
    A("")
    A("| Measure | Value |")
    A("|---|---:|")
    A(f"| Sessions with TLS failures (pinning candidates) | {n_tls} / {n} ({n_tls / n:.0%}) |")
    A(f"| Sessions where the canary was observed leaving | {n_canary} / {n} ({n_canary / n:.0%}) |")
    A("")
    if tls_hosts:
        A("Hosts that rejected our certificate:")
        A("")
        for h in sorted(tls_hosts):
            A(f"- `{h}`")
        A("")
    A("## Tier distribution")
    A("")
    A("| Tier | Apps |")
    A("|---|---:|")
    for t in sorted(tiers):
        A(f"| `{t}` | {tiers[t]} |")
    A("")
    if providers:
        A("## Providers detected (Tier 1)")
        A("")
        for p, c in sorted(providers.items(), key=lambda kv: (-kv[1], kv[0])):
            A(f"- {p}: {c}")
        A("")

    cfg = yaml.safe_load(paths.CAPTURE_YAML.read_text())
    over = [s["app_id"] for s in sessions if float(s.get("minutes") or 0) > TIME_BUDGET_MINUTES]
    A("## Time budget")
    A("")
    A(f"{len(over)} of {n} sessions ran over the {TIME_BUDGET_MINUTES:g}-minute budget"
      + (f": {', '.join(over)}." if over else "."))
    A("")
    rule = stopping_rule([(s, read_summary(s["app_id"]) or {}) for s in sessions],
                         cfg["pilot"]["n"], cfg["pilot"]["stop_if_unresolved"])
    A("## Stopping rule")
    A("")
    A(f"Pre-registered in `config/capture.yaml`: stop if at least "
      f"{cfg['pilot']['stop_if_unresolved']} of the first {cfg['pilot']['n']} sessions end "
      f"Tier 3. Observed: **{rule['unresolved']} of {rule['n']}**.")
    A("")
    if rule["stop"]:
        A("**STOP.** Fix the likely cause before running more sessions:")
        A("")
        for cause, k in rule["causes"].items():
            A(f"- {cause} ({k})")
    elif rule["n"] < cfg["pilot"]["n"]:
        A(f"Not yet applicable: {rule['n']} of the first {cfg['pilot']['n']} sessions done.")
    else:
        A("Continue.")
    A("")
    decision = ("STOP — " + "; ".join(rule["causes"]) if rule["stop"]
                else f"continue ({rule['unresolved']}/{rule['n']} unresolved)")

    text = "\n".join(L) + "\n"
    if write:
        out = paths.OUTPUTS / "pilot_report.md"
        atomic_write_text(out, text)

    print(f"Pilot report — {n} sessions")
    print("=" * 72)
    print(f"  minutes/app   mean {mean:.1f}   median {median:.1f}   max {mx:.1f}")
    print(f"  TLS failures  {n_tls}/{n} ({n_tls / n:.0%})")
    print(f"  canary seen   {n_canary}/{n} ({n_canary / n:.0%})")
    print(f"  tiers         {dict(sorted(tiers.items()))}")
    print("=" * 72)
    print(f"  over {TIME_BUDGET_MINUTES:g} min: {len(over)}/{n}")
    print(f"  STOPPING RULE: {decision}")
    if write:
        print(f"  written to {rel(paths.OUTPUTS / 'pilot_report.md')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.pilot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--port", type=int, default=8080)
    r.add_argument("--apps", nargs="*", default=None)
    sub.add_parser("select")
    v = sub.add_parser("validate-capture")
    v.add_argument("--port", type=int, default=8080)
    v.add_argument("--apps", nargs="*", default=None)
    sub.add_parser("report")
    o = sub.add_parser("one")
    o.add_argument("--app", required=True)
    o.add_argument("--port", type=int, default=8080)
    o.add_argument("--force", action="store_true")
    dr = sub.add_parser("drop", help="drop a ground-truth app with no replacement")
    dr.add_argument("--app", required=True)
    dr.add_argument("--reason", required=True)
    sub.add_parser("consent-classify")
    bt = sub.add_parser("batch")
    bt.add_argument("--port", type=int, default=8080)
    bt.add_argument("--limit", type=int, default=None)
    a = ap.parse_args(argv)

    if a.cmd == "run":
        return run_pilot(port=a.port, only=a.apps)
    if a.cmd == "select":
        picks = select_pilot()
        if not picks:
            print("No sample yet. Run: make sample")
            return 1
        print_selection(picks)
        return 0
    if a.cmd == "validate-capture":
        return validate_capture(a.apps or [], port=a.port)
    if a.cmd == "one":
        return 0 if run_one(a.app, a.port, a.force) else 1
    if a.cmd == "batch":
        return run_batch(port=a.port, limit=a.limit)
    if a.cmd == "consent-classify":
        return consent_classify()
    if a.cmd == "drop":
        ok = drop_groundtruth(a.app, a.reason)
        print(f"{a.app} dropped from the subset: {a.reason}" if ok else f"{a.app} is not in the subset")
        return 0 if ok else 1
    return pilot_report()


if __name__ == "__main__":
    raise SystemExit(main())
