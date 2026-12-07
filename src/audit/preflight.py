"""Pre-flight for one capture session.

Run right before a device session. A setup failure found here costs a minute;
found after the session it costs a re-run, or worse, gets recorded as pinning.

The device check starts a short-lived proxy and waits for the phone to load an
HTTPS page through it. A decrypted flow from the phone means the proxy setting
and the CA trust are both in place; a client-side TLS rejection means the
profile is installed but not trusted.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import paths
from .doctor import (CA_PATH, FAIL, INFO, PASS, WARN, Report, _port_open,
                     check_ca_cert, check_loopback_interception, check_mitmproxy, lan_ip)
from .session import DONE, NOT_STARTED, generate_canary, get_canary, session_status
from .util import read_csv, rel

NON_SAMPLE_PREFIXES = ("CTRL-", "VALIDATE-")
DEVICE_PROBE_URL = "https://example.com"

_DEVICE_ADDON = '''
import json, os

def _log(rec):
    with open(os.environ["PROBE_LOG"], "a") as fh:
        fh.write(json.dumps(rec) + "\\n")

def response(flow):
    _log({"kind": "ok", "client": flow.client_conn.peername[0],
          "host": flow.request.pretty_host, "scheme": flow.request.scheme})

def tls_failed_client(data):
    try:
        client = data.context.client.peername[0]
        sni = data.context.client.sni or ""
    except Exception:
        client, sni = "", ""
    _log({"kind": "tls_fail", "client": client, "host": sni})
'''

# Apple's own services refuse interception even with the CA fully trusted, and a
# device makes those connections constantly. Their failures say nothing about
# whether the CA is trusted.
APPLE_HOSTS = ("apple.com", "icloud.com", "mzstatic.com", "apple-cloudkit.com",
               "cdn-apple.com", "icloud-content.com", "aaplimg.com")


def passthrough_regex() -> str:
    """mitmproxy --ignore-hosts value: tunnel Apple's own services uninspected.

    They reject interception on every device, and when they fail, apps stall at
    first launch (licence and verification checks) and App Store downloads hang.
    They are excluded from analysis anyway.
    """
    import re
    return r"^(.+\.)?(" + "|".join(re.escape(h) for h in APPLE_HOSTS) + r")(:\d+)?$"


def device_verdict(recs: list[dict]) -> tuple[str | None, str]:
    """PASS, FAIL, or None to keep waiting, from the probe's records so far."""
    remote = [r for r in recs if r.get("client") not in ("127.0.0.1", "::1")]
    if any(r["kind"] == "ok" and r.get("scheme") == "https" for r in remote):
        return PASS, "decrypted HTTPS from the device"
    bad = sorted({r.get("host", "") for r in remote if r["kind"] == "tls_fail"
                  and not str(r.get("host", "")).endswith(APPLE_HOSTS)})
    if bad:
        return FAIL, f"the device rejected the mitmproxy certificate for {', '.join(bad[:3])}"
    return None, ""


def check_in_sample(rep: Report, app_id: str) -> bool:
    if app_id.startswith(NON_SAMPLE_PREFIXES):
        rep.add("App ID", INFO, f"{app_id} is a control/validation app, not a sample app")
        return True
    ids = {r["app_id"] for r in read_csv(paths.SAMPLE_CSV)}
    if app_id in ids:
        rep.add("App ID in sample", PASS, f"{app_id} in {rel(paths.SAMPLE_CSV)}")
        return True
    rep.add("App ID in sample", FAIL, f"{app_id} is not in {rel(paths.SAMPLE_CSV)}",
            "Check the ID, or run make substitute if it replaces a sampled app.")
    return False


def check_status(rep: Report, app_id: str) -> None:
    st, why = session_status(app_id)
    if st == DONE:
        rep.add("Session status", FAIL, f"already done ({why})",
                "Capturing again needs FORCE=1 and archives the finished session.")
    elif st == NOT_STARTED:
        rep.add("Session status", PASS, "not started")
    else:
        rep.add("Session status", WARN, f"partial: {why}",
                "The partial attempt is archived when the capture starts.")


def check_canary(rep: Report, app_id: str) -> None:
    c = generate_canary(app_id)
    if get_canary(app_id) == c:
        rep.add("Canary generated and logged", PASS, c)
    else:
        rep.add("Canary generated and logged", FAIL, "canary did not persist to the log")


def check_writable(rep: Report) -> None:
    try:
        paths.CAPTURES.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=paths.CAPTURES) as fh:
            fh.write(b"x")
            fh.flush()
        free_gb = shutil.disk_usage(paths.CAPTURES).free / 1e9
        rep.add("Capture directory writable", PASS,
                f"{rel(paths.CAPTURES)}, {free_gb:.0f} GB free")
    except OSError as e:
        rep.add("Capture directory writable", FAIL, str(e))


def check_port_free(rep: Report, port: int) -> None:
    if _port_open(port):
        rep.add(f"Port {port} free", FAIL, "something is already listening",
                "Stop the other mitmdump/proxy first; the session starts its own.")
    else:
        rep.add(f"Port {port} free", PASS)


def check_device(rep: Report, mitmdump: str | None, port: int, wait: float = 90) -> None:
    """Wait for the phone to load an HTTPS page through a temporary proxy."""
    name = "Device proxy and CA trust"
    if mitmdump is None or not CA_PATH.exists() or _port_open(port):
        rep.add(name, FAIL, "skipped - fix the checks above first")
        return
    tmp = Path(tempfile.mkdtemp(prefix="audit-preflight-"))
    (tmp / "addon.py").write_text(_DEVICE_ADDON)
    log = tmp / "probe.jsonl"
    proc = subprocess.Popen(
        [mitmdump, "-q", "-s", str(tmp / "addon.py"), "--listen-port", str(port),
         "--ignore-hosts", passthrough_regex()],
        env=dict(os.environ, PROBE_LOG=str(log)),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and not _port_open(port):
            time.sleep(0.25)
        print()
        print(f"  On the phone (proxy {lan_ip() or '<LAN IP>'}:{port}), open Safari and load")
        print(f"    {DEVICE_PROBE_URL}")
        print(f"  Waiting up to {wait:.0f}s...")
        end = time.monotonic() + wait
        while time.monotonic() < end:
            recs = []
            if log.exists():
                recs = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
            status, detail = device_verdict(recs)
            if status == PASS:
                rep.add(name, PASS, detail)
                return
            if status == FAIL:
                rep.add(name, FAIL, detail,
                        "Settings > General > About > Certificate Trust Settings > mitmproxy ON")
                return
            time.sleep(1)
        rep.add(name, FAIL, f"no traffic from the phone in {wait:.0f}s",
                "Check the phone's Wi-Fi proxy setting and that both are on the same network.")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


def run(app_id: str, port: int = 8080, device: bool = True, wait: float = 90) -> int:
    rep = Report()
    if check_in_sample(rep, app_id):
        check_status(rep, app_id)
        check_canary(rep, app_id)
    check_writable(rep)
    check_port_free(rep, port)
    mitmdump = check_mitmproxy(rep)
    check_ca_cert(rep, mitmdump)
    check_loopback_interception(rep, mitmdump, port)
    if device:
        check_device(rep, mitmdump, port, wait)

    print()
    print(f"Pre-flight — {app_id}")
    print("=" * 72)
    for c in rep.checks:
        print(f"  [{c.status:<4}] {c.name}")
        if c.detail:
            print(f"         {c.detail}")
        if c.fix:
            print(f"         -> {c.fix}")
    print("=" * 72)
    if rep.failed:
        print(f"  NOT READY — {len(rep.failed)} failure(s). Do not start the session.")
        return 1
    print(f"  READY. Start with: make capture APP={app_id}  (or make capture-batch)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.preflight")
    ap.add_argument("--app", required=True)
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--no-device", action="store_true",
                    help="skip the phone check (host-side checks only)")
    ap.add_argument("--wait", type=float, default=90)
    a = ap.parse_args(argv)
    return run(a.app, a.port, device=not a.no_device, wait=a.wait)


if __name__ == "__main__":
    raise SystemExit(main())
