"""Read what's readable in an IPA, and make the pre-registered static prediction.

Nothing here decrypts or patches anything; that needs a jailbreak and is out of
scope.

App Store binaries are FairPlay-encrypted, so endpoint literals inside them are
unreachable. Still readable: framework directory names, each framework's
Info.plist and bundle id, resource bundles, PrivacyInfo.xcprivacy manifests,
and loose text resources.

Swift packages are linked into the main binary and leave no .framework
directory, but a package that ships resources leaves a Package_Target.bundle -
often carrying its own privacy manifest - so signatures are matched against
those too.

The prediction rule is protocol/expectations.md §3, fixed before any sampled
app was scanned. Absence of a signal is never evidence the app keeps data local.
"""

from __future__ import annotations

import argparse
import json
import plistlib
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import paths
from .schemas import ALL_DATA_TYPES
from .util import atomic_write_json, read_csv, rel, write_csv

IPA_DIR = paths.PRIVATE / "ipa"

# No resource or framework names beyond matched signatures: either can carry the
# app's own name, and this file is committed. Those stay in the private detail.
STATIC_COLUMNS = (
    "app_id", "ipa_present", "readable", "binary_encrypted", "cryptid",
    "n_frameworks", "n_resource_bundles", "ai_sdks_found", "ai_sdk_providers",
    "on_device_sdks_found", "relay_sdks_found", "endpoint_hosts_found",
    "endpoint_providers", "privacy_manifest_present", "n_privacy_manifests",
    "privacy_manifest_data_types", "privacy_manifest_label_types",
    "privacy_manifest_purposes", "privacy_manifest_tracking_domains",
    "signal_verified", "static_prediction", "ai_trace", "ai_trace_terms", "notes",
)

MANIFEST_TYPE_PREFIX = "NSPrivacyCollectedDataType"

MANIFEST_PURPOSES = {
    "NSPrivacyCollectedDataTypePurposeThirdPartyAdvertising": "Third-Party Advertising",
    "NSPrivacyCollectedDataTypePurposeDeveloperAdvertising": "Developer's Advertising or Marketing",
    "NSPrivacyCollectedDataTypePurposeAnalytics": "Analytics",
    "NSPrivacyCollectedDataTypePurposeProductPersonalization": "Product Personalization",
    "NSPrivacyCollectedDataTypePurposeAppFunctionality": "App Functionality",
    "NSPrivacyCollectedDataTypePurposeOther": "Other Purposes",
}


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


_LABEL_BY_SQUASHED = {_squash(t): t for t in ALL_DATA_TYPES}


def label_type(manifest_key: str) -> str:
    """NSPrivacyCollectedDataTypePhotosorVideos -> "Photos or Videos".

    Apple's manifest keys are the label's data types with the spaces removed.
    visionOS-only keys (Hands, Head, EnvironmentScanning) have no label type and
    come back empty.
    """
    if not manifest_key.startswith(MANIFEST_TYPE_PREFIX):
        return ""
    return _LABEL_BY_SQUASHED.get(_squash(manifest_key[len(MANIFEST_TYPE_PREFIX):]), "")

TEXT_RESOURCE_SUFFIXES = (".plist", ".json", ".xcprivacy", ".strings", ".cfg",
                          ".conf", ".txt", ".xml", ".yaml", ".yml", ".js")


# =============================================================================
# Acquisition instructions - I run these myself
# =============================================================================

def write_download_script(app_ids: list[str]) -> Path:
    """A script of ipatool commands with the real bundle ids, for me to run.

    It lives in private/ because bundle ids identify the apps. It never logs in:
    that step needs my Apple ID password and 2FA, and stays with me.
    """
    frame_of = {r["app_id"]: r["frame_id"] for r in read_csv(paths.SAMPLE_CSV)}
    bundle = {r["frame_id"]: r.get("bundleId", "") for r in read_csv(paths.ID_MAP)}
    lines = ["#!/bin/sh",
             "# Run after: ipatool auth login -e <your-apple-id>",
             "# --purchase adds a free app to your Apple ID if it isn't already.",
             "# Check the flags with ipatool download --help if this ipatool differs.",
             'cd "$(dirname "$0")"']
    for a in app_ids:
        b = bundle.get(frame_of.get(a, ""), "")
        lines.append(f"ipatool download --bundle-identifier {b} --purchase --output {a}.ipa"
                     f" || echo 'FAILED {a}'" if b else f"echo 'no bundle id for {a}'")
    path = IPA_DIR / "download.sh"
    IPA_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def print_acquisition(app_ids: list[str]) -> None:
    script = write_download_script(app_ids)
    print("IPA acquisition — run these yourself; no credentials touch this repo")
    print("=" * 78)
    print("  1. brew install ipatool")
    print("  2. ipatool auth login -e <your-apple-id-email>")
    print("       (interactive: password and 2FA; nothing is stored in this repo)")
    print(f"  3. sh {rel(script)}")
    print(f"       downloads {len(app_ids)} apps into {rel(IPA_DIR)} (gitignored)")
    print("  4. make static-scan")
    print("=" * 78)


# =============================================================================
# Inspection
# =============================================================================

@dataclass
class ScanResult:
    app_id: str
    ipa_present: bool = False
    readable: bool = False
    binary_encrypted: bool | None = None
    cryptid: int | None = None
    frameworks: list[str] = field(default_factory=list)
    resource_bundles: list[str] = field(default_factory=list)
    framework_bundle_ids: list[str] = field(default_factory=list)
    ai_sdks: list[str] = field(default_factory=list)
    ai_sdk_providers: list[str] = field(default_factory=list)
    ai_sdks_verified: bool = False
    on_device_sdks: list[str] = field(default_factory=list)
    relay_sdks: list[str] = field(default_factory=list)
    endpoint_literals: list[str] = field(default_factory=list)
    endpoint_hosts: list[str] = field(default_factory=list)
    endpoint_providers: list[str] = field(default_factory=list)
    endpoints_verified: bool = False
    manifests: list[dict[str, Any]] = field(default_factory=list)
    manifest_data_types: list[str] = field(default_factory=list)
    manifest_label_types: list[str] = field(default_factory=list)
    manifest_purposes: list[str] = field(default_factory=list)
    manifest_tracking_domains: list[str] = field(default_factory=list)
    trace_terms: list[str] = field(default_factory=list)
    n_text_resources: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def ai_trace(self) -> bool:
        """Post-hoc, exploratory (config/fingerprints.yaml -> ai_traces). Never
        changes the registered prediction."""
        return bool(self.ai_sdks or self.endpoint_hosts or self.trace_terms)

    @property
    def prediction(self) -> str:
        """protocol/expectations.md §3, verbatim as code."""
        if not self.ipa_present or not self.readable:
            return "unavailable"
        if self.ai_sdks or self.endpoint_hosts:
            return "direct"
        if self.on_device_sdks:
            return "on_device_only"
        return "no_direct_signal"


def _load_signatures() -> dict[str, Any]:
    return yaml.safe_load(paths.FINGERPRINTS_YAML.read_text())


LC_ENCRYPTION_INFO, LC_ENCRYPTION_INFO_64 = 0x21, 0x2C
MACHO_HEAD = 1 << 20


def check_encryption(head: bytes) -> tuple[bool | None, int | None]:
    """Read `LC_ENCRYPTION_INFO(_64).cryptid` — is the binary FairPlay-encrypted?

    `cryptid != 0` means encrypted. Recorded per app because it bounds what
    every other static signal can mean. Only the Mach-O header and load
    commands are read, so `head` need only be the start of the file; parsing
    whole binaries took gigabytes of memory on the larger apps.
    """
    import struct
    if len(head) < 8:
        return None, None
    magic = struct.unpack(">I", head[:4])[0]
    if magic in (0xCAFEBABE, 0xCAFEBABF):  # fat: read the first slice's header
        is64 = magic == 0xCAFEBABF
        off = struct.unpack(">Q" if is64 else ">I", head[16:24] if is64 else head[16:20])[0]
        return check_encryption(head[off:]) if off < len(head) else (None, None)
    magic_le = struct.unpack("<I", head[:4])[0]
    if magic_le == 0xFEEDFACF:
        hdr = 32
    elif magic_le == 0xFEEDFACE:
        hdr = 28
    else:
        return None, None
    ncmds, sizeofcmds = struct.unpack("<II", head[16:24])
    pos = hdr
    for _ in range(ncmds):
        if pos + 8 > len(head):
            return None, None
        cmd, size = struct.unpack("<II", head[pos:pos + 8])
        if cmd in (LC_ENCRYPTION_INFO, LC_ENCRYPTION_INFO_64):
            cryptid = struct.unpack("<I", head[pos + 16:pos + 20])[0]
            return cryptid != 0, cryptid
        if size == 0:
            return None, None
        pos += size
    return False, 0


def _match_names(names: list[str], sigs: list[dict]) -> list[dict]:
    """Signatures whose framework name equals a framework, or a component of a
    Package_Target resource bundle name."""
    parts = {p.lower() for n in names for p in [n, *n.split("_")]}
    return [sig for sig in sigs if sig["framework"].lower() in parts]


def scan_ipa(app_id: str, ipa_path: Path) -> ScanResult:
    r = ScanResult(app_id=app_id, ipa_present=ipa_path.exists())
    if not r.ipa_present:
        r.notes.append("no IPA downloaded")
        return r

    cfg = _load_signatures()
    host_provider = {e["host"].lstrip("*.").lower(): e for e in cfg.get("ai_inference", [])}
    host_re = (re.compile("|".join(re.escape(h) for h in sorted(host_provider, key=len, reverse=True)),
                          re.I) if host_provider else None)

    try:
        zf = zipfile.ZipFile(ipa_path)
    except (zipfile.BadZipFile, OSError) as e:
        r.notes.append(f"unreadable IPA: {e}")
        return r

    with zf:
        names = zf.namelist()
        app_root = ""
        for n in names:
            m = re.match(r"(Payload/[^/]+\.app)/", n)
            if m:
                app_root = m.group(1)
                break
        if not app_root:
            r.notes.append("no Payload/*.app found")
            return r
        r.readable = True
        root = re.escape(app_root)

        # --- frameworks and resource bundles (names are NOT encrypted) ---
        r.frameworks = sorted({m.group(1) for n in names
                               if (m := re.match(rf"{root}/Frameworks/([^/]+)\.framework/", n))})
        r.resource_bundles = sorted({m.group(1) for n in names
                                     if (m := re.match(rf"{root}/([^/]+)\.bundle/", n))})
        for n in names:
            if re.match(rf"{root}/(Frameworks/[^/]+\.framework|[^/]+\.bundle)/Info\.plist$", n):
                try:
                    bid = plistlib.loads(zf.read(n)).get("CFBundleIdentifier")
                except Exception:
                    continue
                if bid:
                    r.framework_bundle_ids.append(str(bid))

        # --- signatures ---
        for sig in _match_names(r.frameworks + r.resource_bundles, cfg.get("ai_sdks", [])):
            if sig.get("provider") == "on_device":
                r.on_device_sdks.append(sig["framework"])
                continue
            r.ai_sdks.append(sig["framework"])
            r.ai_sdks_verified |= bool(sig.get("verified"))
            if sig.get("provider"):
                r.ai_sdk_providers.append(sig["provider"])
        for frag in cfg.get("ai_sdk_bundle_ids", []):
            for bid in r.framework_bundle_ids:
                if frag["fragment"].lower() in bid.lower():
                    r.ai_sdks.append(frag["fragment"])
                    r.ai_sdks_verified |= bool(frag.get("verified"))
                    if frag.get("provider"):
                        r.ai_sdk_providers.append(frag["provider"])
        traces = cfg.get("ai_traces", {})
        libs = {x.lower() for x in traces.get("libraries", [])}
        r.trace_terms = sorted({p for n in r.frameworks + r.resource_bundles
                                for p in [n, *n.split("_")] if p.lower() in libs})
        trace_re = [re.compile(p, re.I) for p in traces.get("patterns", [])]
        r.relay_sdks = sorted({sig["framework"] for sig in
                               _match_names(r.frameworks + r.resource_bundles,
                                            cfg.get("relay_sdks", []))})
        r.ai_sdks = sorted(set(r.ai_sdks))
        r.ai_sdk_providers = sorted(set(r.ai_sdk_providers))
        r.on_device_sdks = sorted(set(r.on_device_sdks))

        # --- privacy manifests: the app's own and every SDK's ---
        purposes: set[str] = set()
        for n in names:
            if not n.endswith("PrivacyInfo.xcprivacy"):
                continue
            try:
                pl = plistlib.loads(zf.read(n))
            except Exception:
                r.notes.append("a privacy manifest could not be parsed")
                continue
            entries = []
            for e in pl.get("NSPrivacyCollectedDataTypes", []) or []:
                t = str(e.get("NSPrivacyCollectedDataType") or "")
                if not t:
                    continue
                ps = [MANIFEST_PURPOSES.get(str(x), str(x))
                      for x in e.get("NSPrivacyCollectedDataTypePurposes", []) or []]
                purposes.update(ps)
                entries.append({"type": t, "label_type": label_type(t),
                                "linked": bool(e.get("NSPrivacyCollectedDataTypeLinked")),
                                "tracking": bool(e.get("NSPrivacyCollectedDataTypeTracking")),
                                "purposes": ps})
            r.manifests.append({"source": n[len(app_root) + 1:], "data_types": entries,
                                "tracking_domains": [str(d) for d in
                                                     pl.get("NSPrivacyTrackingDomains", []) or []]})
        r.manifest_data_types = sorted({e["type"] for m in r.manifests for e in m["data_types"]})
        r.manifest_label_types = sorted({e["label_type"] for m in r.manifests
                                         for e in m["data_types"] if e["label_type"]})
        r.manifest_purposes = sorted(purposes)
        r.manifest_tracking_domains = sorted({d for m in r.manifests for d in m["tracking_domains"]})

        # --- endpoint literals in READABLE resources only ---
        if host_re is not None:
            for n in names:
                if not n.lower().endswith(TEXT_RESOURCE_SUFFIXES):
                    continue
                try:
                    if zf.getinfo(n).file_size > 4_000_000:
                        continue
                    blob = zf.read(n).decode("utf-8", errors="ignore")
                except Exception:
                    continue
                r.n_text_resources += 1
                for tr in trace_re:
                    m = tr.search(blob)
                    if m:
                        r.trace_terms.append(m.group(0).lower())
                for m in host_re.finditer(blob):
                    host = m.group(0).lower()
                    r.endpoint_literals.append(f"{host} ({Path(n).name})")
                    r.endpoint_hosts.append(host)
                    entry = host_provider[host]
                    r.endpoint_providers.append(entry.get("provider", ""))
                    r.endpoints_verified |= bool(entry.get("verified"))
        r.trace_terms = sorted(set(r.trace_terms))
        r.endpoint_literals = sorted(set(r.endpoint_literals))
        r.endpoint_hosts = sorted(set(r.endpoint_hosts))
        r.endpoint_providers = sorted({p for p in r.endpoint_providers if p})

        # --- encryption state of the main binary ---
        exe_name = Path(app_root).stem
        exe_path = f"{app_root}/{exe_name}"
        if exe_path in names:
            try:
                with zf.open(exe_path) as fh:
                    r.binary_encrypted, r.cryptid = check_encryption(fh.read(MACHO_HEAD))
            except Exception as e:
                r.notes.append(f"could not read the main binary: {type(e).__name__}")
        else:
            r.notes.append("main executable not found at the expected path")

    if r.binary_encrypted:
        r.notes.append("FairPlay-encrypted: binary strings unreadable; "
                       "endpoint literals limited to loose resources")
    return r


# =============================================================================
# Commands
# =============================================================================

def run(app_ids: list[str] | None = None) -> int:
    paths.ensure_dirs()
    IPA_DIR.mkdir(parents=True, exist_ok=True)
    ids = app_ids or [r["app_id"] for r in read_csv(paths.SAMPLE_CSV)]
    if not ids:
        print("No sampled apps. Run: make sample")
        return 1

    present = [a for a in ids if (IPA_DIR / f"{a}.ipa").exists()]
    if not present:
        print(f"No IPAs found in {rel(IPA_DIR)}.\n")
        print_acquisition(ids)
        return 1

    results = [scan_ipa(a, IPA_DIR / f"{a}.ipa") for a in ids]
    rows = [{
        "app_id": r.app_id, "ipa_present": r.ipa_present, "readable": r.readable,
        "binary_encrypted": r.binary_encrypted, "cryptid": r.cryptid,
        "n_frameworks": len(r.frameworks), "n_resource_bundles": len(r.resource_bundles),
        "ai_sdks_found": r.ai_sdks,
        "ai_sdk_providers": r.ai_sdk_providers,
        "on_device_sdks_found": r.on_device_sdks, "relay_sdks_found": r.relay_sdks,
        "endpoint_hosts_found": r.endpoint_hosts, "endpoint_providers": r.endpoint_providers,
        "privacy_manifest_present": bool(r.manifests), "n_privacy_manifests": len(r.manifests),
        "privacy_manifest_data_types": r.manifest_data_types,
        "privacy_manifest_label_types": r.manifest_label_types,
        "privacy_manifest_purposes": r.manifest_purposes,
        "privacy_manifest_tracking_domains": r.manifest_tracking_domains,
        "signal_verified": r.ai_sdks_verified or r.endpoints_verified,
        "static_prediction": r.prediction, "ai_trace": r.ai_trace,
        "ai_trace_terms": r.trace_terms, "notes": r.notes,
    } for r in results]

    out_csv = paths.STATIC_SCAN_CSV
    write_csv(out_csv, rows, STATIC_COLUMNS, sort_key=lambda r: r["app_id"])
    atomic_write_json(paths.PRIVATE / "static_scan_detail.json",
                      {r.app_id: r.__dict__ for r in results})

    scanned = [r for r in results if r.ipa_present]
    enc = sum(1 for r in scanned if r.binary_encrypted)
    with_sdk = sum(1 for r in scanned if r.ai_sdks)
    with_lit = sum(1 for r in scanned if r.endpoint_literals)
    with_man = sum(1 for r in scanned if r.manifests)
    preds: dict[str, int] = {}
    for r in results:
        preds[r.prediction] = preds.get(r.prediction, 0) + 1

    print(f"Static scan — {len(scanned)}/{len(ids)} IPAs present")
    print("=" * 72)
    for r in scanned:
        print(f"  {r.app_id:<8} enc={str(r.binary_encrypted):<5} "
              f"fw={len(r.frameworks):<4} sdks={r.ai_sdks or '-'} "
              f"literals={len(r.endpoint_hosts)} manifests={len(r.manifests)} -> {r.prediction}")
    print("=" * 72)
    print(f"  FairPlay-encrypted:        {enc}/{len(scanned)}")
    print(f"  AI SDK detected by name:   {with_sdk}/{len(scanned)}")
    print(f"  endpoint literal in a readable resource: {with_lit}/{len(scanned)}")
    print(f"  PrivacyInfo.xcprivacy present: {with_man}/{len(scanned)}")
    print(f"  static prediction:         {dict(sorted(preds.items()))}")
    print()
    print("  Tier 2 group E is CORROBORATING ONLY: an SDK in a bundle does not")
    print("  prove it was exercised, and encrypted binaries mean the endpoint")
    print("  literal count above is a floor, not a measurement.")
    print(f"  written to {rel(out_csv)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.static_scan")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--apps", nargs="*", default=None)
    sub.add_parser("instructions", help="print the ipatool commands to run")
    a = ap.parse_args(argv)
    if a.cmd == "instructions":
        ids = [x["app_id"] for x in read_csv(paths.SAMPLE_CSV)] or ["APP-01"]
        print_acquisition(ids)
        return 0
    return run(a.apps)


if __name__ == "__main__":
    raise SystemExit(main())
