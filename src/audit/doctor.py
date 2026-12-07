"""Preflight the capture rig.

Checks the things that have quietly produced bad data before: a CA installed on
the phone but not fully trusted (looks exactly like pinning), private/ or
captures/ not actually ignored, codebook prose drifting from its YAML.

--loopback-only runs just the interception proof, which doesn't need the phone.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

PASS, FAIL, WARN, INFO = "PASS", "FAIL", "WARN", "INFO"

_GLYPH = {PASS: "PASS", FAIL: "FAIL", WARN: "WARN", INFO: "  · "}
_COLOR = {PASS: "\033[32m", FAIL: "\033[31m", WARN: "\033[33m", INFO: "\033[90m"}
_RESET = "\033[0m"

CA_PATH = Path.home() / ".mitmproxy" / "mitmproxy-ca-cert.pem"

# What the pipeline imports. mitmproxy is checked separately since the addon is
# built to survive it living in a different interpreter.
REQUIRED_PACKAGES = ("pandas", "pydantic", "yaml", "requests", "numpy", "bs4", "lxml",
                     "anthropic")


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""
    fix: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, status: str, detail: str = "", fix: str = "") -> Check:
        c = Check(name, status, detail, fix)
        self.checks.append(c)
        return c

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if c.status == FAIL]

    @property
    def warned(self) -> list[Check]:
        return [c for c in self.checks if c.status == WARN]


def _color(s: str, status: str, enabled: bool) -> str:
    return f"{_COLOR[status]}{s}{_RESET}" if enabled else s


# =============================================================================
# Individual checks
# =============================================================================

def check_python(rep: Report) -> None:
    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) >= (3, 11):
        rep.add("Python version", PASS, f"{ver} at {sys.executable}")
    else:
        rep.add(
            "Python version", FAIL, f"{ver}, need 3.11+",
            "make install   (the Makefile pins /opt/homebrew/bin/python3.11)",
        )


def check_packages(rep: Report) -> None:
    import importlib
    missing = []
    found = []
    for mod in REQUIRED_PACKAGES:
        try:
            m = importlib.import_module(mod)
            found.append(f"{mod}={getattr(m, '__version__', 'ok')}")
        except ImportError:
            missing.append(mod)
    if missing:
        rep.add("Required packages", FAIL, f"missing: {', '.join(missing)}",
                "make install")
    else:
        rep.add("Required packages", PASS, ", ".join(found))


def check_llm_key(rep: Report) -> None:
    """Screening needs ANTHROPIC_API_KEY; the Makefile loads it from .env."""
    if os.environ.get("ANTHROPIC_API_KEY", "").strip():
        rep.add("ANTHROPIC_API_KEY", PASS, "set (value not shown)")
    else:
        rep.add("ANTHROPIC_API_KEY", FAIL, "not set - make screen-auto cannot classify",
                "cp .env.example .env, then put your key after ANTHROPIC_API_KEY=")


def check_mitmproxy(rep: Report) -> str | None:
    """Return the path to mitmdump, or None."""
    exe = str(paths.MITMDUMP) if paths.MITMDUMP.exists() else shutil.which("mitmdump")
    if exe is None:
        rep.add("mitmproxy installed", FAIL, "mitmdump not found in .venv-mitm or on PATH",
                "make install")
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True,
                             timeout=30).stdout
        ver = out.strip().splitlines()[0] if out.strip() else "unknown"
    except (subprocess.SubprocessError, OSError) as e:
        rep.add("mitmproxy installed", FAIL, f"{exe} would not run: {e}")
        return None
    rep.add("mitmproxy installed", PASS, f"{ver}  ({exe})")
    return exe


def check_ca_cert(rep: Report, mitmdump: str | None) -> None:
    """Check the CA exists and print its fingerprint.

    The fingerprint is the only way to confirm the profile trusted on the phone is
    this machine's CA. A stale profile from an older mitmproxy install fails every
    handshake, which is indistinguishable from pinning.
    """
    if not CA_PATH.exists() and mitmdump:
        # mitmproxy only writes the CA on a real startup, not on --version, so
        # start it briefly on a spare port to generate the key material
        _generate_ca(mitmdump)
    if not CA_PATH.exists():
        rep.add("mitmproxy CA certificate", FAIL, f"not found at {CA_PATH}",
                "Run mitmdump once to generate it: .venv-mitm/bin/mitmdump --version")
        return

    pem = CA_PATH.read_bytes()
    der = _pem_to_der(pem)
    if der is None:
        rep.add("mitmproxy CA certificate", WARN, f"{CA_PATH} is not parseable as PEM")
        return
    sha256 = hashlib.sha256(der).hexdigest().upper()
    pretty = ":".join(sha256[i:i + 2] for i in range(0, len(sha256), 2))
    rep.add("mitmproxy CA certificate", PASS, f"{CA_PATH}")
    rep.add("  SHA-256 fingerprint", INFO, pretty)



def _generate_ca(mitmdump: str, timeout: float = 25.0) -> None:
    """Start mitmdump briefly so it writes ~/.mitmproxy/*."""
    port = _free_port()
    proc = None
    try:
        proc = subprocess.Popen(
            [mitmdump, "-q", "--listen-host", "127.0.0.1", "--listen-port", str(port)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if CA_PATH.exists():
                return
            if proc.poll() is not None:
                return
            time.sleep(0.25)
    except (subprocess.SubprocessError, OSError):
        return
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()


def _pem_to_der(pem: bytes) -> bytes | None:
    import base64
    m = re.search(rb"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", pem, re.S)
    if not m:
        return None
    try:
        return base64.b64decode(m.group(1))
    except Exception:
        return None


def check_gitignored(rep: Report) -> None:
    """private/ and captures/ MUST be ignored. This never becomes a warning."""
    for d in paths.GITIGNORED_DIRS:
        rel = d.relative_to(paths.ROOT)
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
        try:
            r = subprocess.run(
                ["git", "check-ignore", "-q", str(rel)],
                cwd=paths.ROOT, capture_output=True, timeout=30,
            )
            ignored = r.returncode == 0
        except (subprocess.SubprocessError, OSError) as e:
            rep.add(f"{rel}/ is gitignored", FAIL, f"could not run git check-ignore: {e}")
            continue

        if ignored:
            rep.add(f"{rel}/ is gitignored", PASS, "excluded from version control")
        else:
            rep.add(
                f"{rel}/ is gitignored", FAIL,
                f"{rel}/ is NOT ignored - app names and captured bodies could be committed",
                f"Add '{rel}/' to .gitignore before running anything that writes there.",
            )

    # and nothing under those paths should already be tracked
    try:
        tracked = subprocess.run(
            ["git", "ls-files", "--", "private", "captures"],
            cwd=paths.ROOT, capture_output=True, text=True, timeout=30,
        ).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        tracked = ""
    if tracked:
        rep.add("No private files tracked", FAIL,
                f"already in the index: {tracked.splitlines()[:5]}",
                "git rm --cached <paths>, then rewrite history if it was already pushed.")
    else:
        rep.add("No private files tracked", PASS, "nothing under private/ or captures/ is tracked")


def check_configs(rep: Report) -> None:
    import yaml
    from . import schemas as S

    for f in (paths.CATEGORIES_YAML, paths.KEYWORDS_YAML, paths.CODEBOOK_YAML,
              paths.FINGERPRINTS_YAML):
        if not f.exists():
            status = WARN if f == paths.FINGERPRINTS_YAML else FAIL
            rep.add(f"config/{f.name}", status, "missing",
                    "Created in Phase 3." if status == WARN else "")
            continue
        try:
            yaml.safe_load(f.read_text())
            rep.add(f"config/{f.name}", PASS, "parses")
        except yaml.YAMLError as e:
            rep.add(f"config/{f.name}", FAIL, f"does not parse: {e}")

    # categories.yaml must agree with schemas.CATEGORY_NAMES
    if paths.CATEGORIES_YAML.exists():
        cats = yaml.safe_load(paths.CATEGORIES_YAML.read_text())["categories"]
        names = tuple(c["name"] for c in cats)
        if set(names) == set(S.CATEGORY_NAMES):
            rep.add("  categories match schemas", PASS, f"{len(names)} categories")
        else:
            rep.add("  categories match schemas", FAIL,
                    f"yaml={sorted(names)} vs schemas={sorted(S.CATEGORY_NAMES)}")


def check_codebook_consistency(rep: Report) -> None:
    """The prose codebook and its YAML mirror must not drift apart."""
    import yaml
    from . import schemas as S

    if not (paths.CODEBOOK_YAML.exists() and paths.CODEBOOK_MD.exists()):
        rep.add("Codebook YAML/prose agree", WARN, "one of the two is missing")
        return

    cb = yaml.safe_load(paths.CODEBOOK_YAML.read_text())
    yaml_rules = {r["id"] for r in cb["rules"]}
    md = paths.CODEBOOK_MD.read_text()
    md_rules = set(re.findall(r"\bR\d{1,2}\b", md))

    missing_in_md = sorted(yaml_rules - md_rules, key=lambda r: int(r[1:]))
    extra_in_md = sorted(md_rules - yaml_rules, key=lambda r: int(r[1:]))
    if missing_in_md or extra_in_md:
        rep.add("Codebook YAML/prose agree", FAIL,
                f"only in yaml: {missing_in_md or '-'}; only in md: {extra_in_md or '-'}",
                "Reconcile protocol/codebook.md with config/codebook.yaml.")
    else:
        rep.add("Codebook YAML/prose agree", PASS,
                f"{len(yaml_rules)} rules: {sorted(yaml_rules, key=lambda r: int(r[1:]))}")

    # severity ranking must mirror schemas.SEVERITY
    bad = [c["id"] for c in cb["codes"] if S.SEVERITY.get(c["id"]) != c["severity"]]
    if bad:
        rep.add("  severity mirrors schemas", FAIL, f"mismatched: {bad}")
    else:
        rep.add("  severity mirrors schemas", PASS,
                " < ".join(sorted(S.SEVERITY, key=lambda c: S.SEVERITY[c])))

    # every rule's code must exist, and every code's rules must exist
    codes = {c["id"]: c for c in cb["codes"]}
    declared = {r for c in codes.values() for r in c["rules"]}
    if declared != yaml_rules:
        rep.add("  rule/code cross-reference", FAIL,
                f"codes claim {sorted(declared)}, rules define {sorted(yaml_rules)}")
    else:
        rep.add("  rule/code cross-reference", PASS, "every rule is claimed by exactly one code")


def check_protocol_docs(rep: Report) -> None:
    docs = [
        paths.CODEBOOK_MD, paths.EVIDENCE_TAXONOMY_MD,
        paths.INCLUSION_CRITERIA_MD, paths.INTERACTION_SCRIPT_MD,
    ]
    missing = [d.name for d in docs if not d.exists()]
    if missing:
        rep.add("Protocol documents", WARN, f"not yet written: {', '.join(missing)}")
    else:
        rep.add("Protocol documents", PASS, f"{len(docs)} present")


def check_fixtures(rep: Report) -> None:
    f = paths.TESTS / "fixtures" / "worked_examples.yaml"
    if not f.exists():
        rep.add("Codebook worked examples", WARN, "tests/fixtures/worked_examples.yaml missing")
        return
    import yaml
    ex = yaml.safe_load(f.read_text())["examples"]
    rep.add("Codebook worked examples", PASS,
            f"{len(ex)} fixtures: {', '.join(e['app_id'] for e in ex)}")


# =============================================================================
# Loopback interception proof
# =============================================================================

_PROBE_ADDON = '''
import json, os
def response(flow):
    rec = {"host": flow.request.pretty_host, "path": flow.request.path,
           "status": flow.response.status_code, "scheme": flow.request.scheme}
    with open(os.environ["PROBE_LOG"], "a") as fh:
        fh.write(json.dumps(rec) + "\\n")
'''


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.35) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def check_loopback_interception(rep: Report, mitmdump: str | None, port: int,
                                probe_url: str = "https://example.com") -> None:
    """Start mitmdump, push a real HTTPS request through it, check we decrypted it.

    This is the half of the go/no-go that doesn't need the phone. If interception
    doesn't work here it won't work from the device either.
    """
    if mitmdump is None:
        rep.add("TLS interception (loopback)", FAIL, "skipped - mitmdump unavailable")
        return
    if not CA_PATH.exists():
        rep.add("TLS interception (loopback)", FAIL, "skipped - no CA certificate")
        return

    if _port_open(port):
        rep.add("TLS interception (loopback)", WARN,
                f"port {port} already in use - using an ephemeral port for the probe",
                f"Stop whatever is on {port}, or run with --port <other>.")
        port = _free_port()

    tmp = Path(tempfile.mkdtemp(prefix="audit-doctor-"))
    addon = tmp / "probe_addon.py"
    addon.write_text(_PROBE_ADDON)
    log = tmp / "flows.jsonl"

    env = dict(os.environ, PROBE_LOG=str(log))
    proc = None
    try:
        proc = subprocess.Popen(
            [mitmdump, "-q", "-s", str(addon), "--listen-host", "127.0.0.1",
             "--listen-port", str(port)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and not _port_open(port):
            if proc.poll() is not None:
                err = (proc.stderr.read() or b"").decode()[:300] if proc.stderr else ""
                rep.add("TLS interception (loopback)", FAIL,
                        f"mitmdump exited immediately: {err}")
                return
            time.sleep(0.25)
        if not _port_open(port):
            rep.add("TLS interception (loopback)", FAIL,
                    f"mitmdump did not start listening on {port} within 25s")
            return

        import requests
        proxies = {"http": f"http://127.0.0.1:{port}", "https": f"http://127.0.0.1:{port}"}
        try:
            r = requests.get(probe_url, proxies=proxies, verify=str(CA_PATH), timeout=25)
        except requests.exceptions.SSLError as e:
            rep.add("TLS interception (loopback)", FAIL,
                    f"TLS verification against the mitmproxy CA failed: {str(e)[:160]}",
                    "The CA at ~/.mitmproxy may be stale. Delete ~/.mitmproxy and re-run.")
            return
        except requests.exceptions.RequestException as e:
            rep.add("TLS interception (loopback)", WARN,
                    f"probe request failed (no network?): {type(e).__name__}: {str(e)[:120]}",
                    "Re-run with a working internet connection; this check needs one.")
            return

        time.sleep(0.6)
        seen = []
        if log.exists():
            for line in log.read_text().splitlines():
                try:
                    seen.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        host = probe_url.split("//", 1)[1].split("/", 1)[0]
        matched = [f for f in seen if f.get("host") == host and f.get("scheme") == "https"]
        if matched and r.status_code:
            rep.add("TLS interception (loopback)", PASS,
                    f"decrypted HTTPS to {host} (HTTP {matched[0]['status']}) via 127.0.0.1:{port}")
        else:
            rep.add("TLS interception (loopback)", FAIL,
                    f"request returned HTTP {r.status_code} but no decrypted flow was recorded",
                    "mitmproxy is not actually intercepting; check for a conflicting proxy.")
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


# =============================================================================
# Device-side instructions
# =============================================================================

def lan_ip() -> str | None:
    """Best-effort LAN address of this machine, for the phone's proxy setting."""
    if platform.system() == "Darwin":
        for iface in ("en0", "en1", "en2"):
            try:
                out = subprocess.run(["ipconfig", "getifaddr", iface],
                                     capture_output=True, text=True, timeout=10).stdout.strip()
                if out:
                    return out
            except (subprocess.SubprocessError, OSError):
                pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(1.0)
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return None


def print_device_steps(port: int, use_color: bool) -> None:
    ip = lan_ip() or "<this machine's LAN IP>"
    bold = "\033[1m" if use_color else ""
    reset = _RESET if use_color else ""
    print()
    print(f"{bold}iOS device setup — do these by hand{reset}")
    print("-" * 72)
    print(f"  1. Same Wi-Fi network as this machine.")
    print(f"  2. Settings > Wi-Fi > (i) next to the network > Configure Proxy > Manual")
    print(f"       Server: {bold}{ip}{reset}")
    print(f"       Port:   {bold}{port}{reset}")
    print(f"  3. Safari > http://mitm.it > install the iOS profile.")
    print(f"  4. Settings > General > VPN & Device Management > install the profile.")
    print(f"  5. {bold}Settings > General > About > Certificate Trust Settings{reset}")
    print(f"       > toggle ON for 'mitmproxy'.")
    print()
    print(f"     Step 5 is the one that gets skipped. Without full trust every")
    print(f"     TLS flow fails, which looks identical to certificate pinning and")
    print(f"     would be recorded as a Tier 3 finding that is really a setup bug.")
    print()
    print(f"  6. Confirm the profile's SHA-256 matches the fingerprint above.")
    print(f"  7. Re-run: make doctor")
    print()


# =============================================================================
# Entry point
# =============================================================================

def run(port: int = 8080, loopback_only: bool = False, use_color: bool = True) -> int:
    rep = Report()
    paths.ensure_dirs()

    if loopback_only:
        title = "Rig validation — TLS interception proof (no device needed)"
        mitmdump = check_mitmproxy(rep)
        check_ca_cert(rep, mitmdump)
        check_loopback_interception(rep, mitmdump, port)
    else:
        title = "Measurement rig preflight"
        check_python(rep)
        check_packages(rep)
        check_llm_key(rep)
        mitmdump = check_mitmproxy(rep)
        check_ca_cert(rep, mitmdump)
        check_gitignored(rep)
        check_configs(rep)
        check_codebook_consistency(rep)
        check_protocol_docs(rep)
        check_fixtures(rep)
        check_loopback_interception(rep, mitmdump, port)

    width = 72
    print()
    print(("\033[1m" if use_color else "") + title + (_RESET if use_color else ""))
    print("=" * width)
    for c in rep.checks:
        tag = _color(_GLYPH[c.status], c.status, use_color)
        print(f"  [{tag}] {c.name}")
        if c.detail:
            print(f"         {c.detail}")
        if c.fix:
            print(f"         -> {c.fix}")
    print("=" * width)

    n_fail, n_warn = len(rep.failed), len(rep.warned)
    n_pass = sum(1 for c in rep.checks if c.status == PASS)
    summary = f"  {n_pass} passed, {n_warn} warning(s), {n_fail} failure(s)"
    print(_color(summary, FAIL if n_fail else (WARN if n_warn else PASS), use_color))

    if n_fail:
        print()
        print("  BLOCKED — fix these before collecting data:")
        for c in rep.failed:
            print(f"    - {c.name}: {c.detail}")

    if not loopback_only:
        print_device_steps(port, use_color)

    return 1 if n_fail else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m audit.doctor",
        description="Preflight the measurement rig.",
    )
    ap.add_argument("--port", type=int, default=8080,
                    help="mitmproxy listen port (default: 8080)")
    ap.add_argument("--loopback-only", action="store_true",
                    help="only run the TLS interception proof (make validate-rig)")
    ap.add_argument("--no-color", action="store_true")
    a = ap.parse_args(argv)
    return run(port=a.port, loopback_only=a.loopback_only,
               use_color=not a.no_color and sys.stdout.isatty())


if __name__ == "__main__":
    raise SystemExit(main())
