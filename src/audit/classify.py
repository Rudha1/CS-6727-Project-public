"""Sort observed hosts into ai_inference, ad_attribution_broker, or first_party_infra.

Longest matching suffix wins, so a specific host always beats a broader
wildcard. Only ai_inference flows get judged against the label and 5.1.2(i);
first_party_infra is where the Tier 2 relay candidates end up.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from . import paths
from .util import rel


@dataclass(frozen=True)
class Classification:
    host: str
    bucket: str
    pattern: str = ""
    provider: str = ""
    vendor: str = ""
    subtag: str = ""
    aggregator: bool = False
    verified: bool = False
    ignored_for_tier2: bool = False

    @property
    def is_ai(self) -> bool:
        return self.bucket == "ai_inference"

    @property
    def is_tracking(self) -> bool:
        """ATT-relevant. Analytics is explicitly NOT tracking under Apple's rule."""
        return self.bucket == "ad_attribution_broker" and self.subtag in {"attribution", "ad_network"}


def _norm(host: str) -> str:
    h = (host or "").strip().lower().rstrip(".")
    if ":" in h and not h.startswith("["):
        h = h.split(":", 1)[0]
    return h


def _specificity(pattern: str) -> tuple[int, int]:
    """Sort key: more labels wins, and an exact host beats a wildcard."""
    p = pattern[2:] if pattern.startswith("*.") else pattern
    return (p.count(".") + 1, 0 if pattern.startswith("*.") else 1)


def _matches(host: str, pattern: str) -> bool:
    p = pattern.lower()
    if p.startswith("*."):
        base = p[2:]
        return host == base or host.endswith("." + base)
    return host == p


class Classifier:
    """Host -> bucket, built from `config/fingerprints.yaml`."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = config if config is not None else load_fingerprints()
        self._rules: list[tuple[str, dict[str, Any]]] = []
        for entry in self.config.get("ai_inference", []):
            self._rules.append((entry["host"], {"bucket": "ai_inference", **entry}))
        for entry in self.config.get("ad_attribution_broker", []):
            self._rules.append((entry["host"], {"bucket": "ad_attribution_broker", **entry}))
        # most specific first, so the first match is the right one
        self._rules.sort(key=lambda kv: _specificity(kv[0]), reverse=True)
        self._ignore = [p for p in self.config.get("tier2_ignore", []) if "/" not in p]

    def classify(self, host: str) -> Classification:
        h = _norm(host)
        ignored = any(_matches(h, p) for p in self._ignore)
        for pattern, e in self._rules:
            if _matches(h, pattern):
                return Classification(
                    host=h, bucket=e["bucket"], pattern=pattern,
                    provider=e.get("provider", ""), vendor=e.get("vendor", ""),
                    subtag=e.get("subtag", ""), aggregator=bool(e.get("aggregator", False)),
                    verified=bool(e.get("verified", False)), ignored_for_tier2=ignored,
                )
        return Classification(host=h, bucket="first_party_infra", ignored_for_tier2=ignored)

    def bucket(self, host: str) -> str:
        return self.classify(host).bucket

    def unverified(self) -> list[dict[str, Any]]:
        out = []
        for _, e in self._rules:
            if not e.get("verified", False):
                out.append(e)
        return out


def load_fingerprints(path: Path | None = None) -> dict[str, Any]:
    p = path or paths.FINGERPRINTS_YAML
    if not p.exists():
        raise FileNotFoundError(f"missing {p}")
    return yaml.safe_load(p.read_text())


@lru_cache(maxsize=1)
def default_classifier() -> Classifier:
    return Classifier()


# =============================================================================
# CLI
# =============================================================================

def check() -> int:
    """Report unverified fingerprint entries."""
    c = Classifier()
    ai = c.config.get("ai_inference", [])
    ad = c.config.get("ad_attribution_broker", [])
    unver = c.unverified()

    print(f"Fingerprints — {rel(paths.FINGERPRINTS_YAML)} (verified_on {c.config.get('verified_on')})")
    print("=" * 72)
    print(f"  ai_inference           {len(ai):>3} hosts  "
          f"({sum(1 for e in ai if e.get('verified')):>2} verified, "
          f"{sum(1 for e in ai if e.get('aggregator')):>2} aggregators)")
    print(f"  ad_attribution_broker  {len(ad):>3} hosts  "
          f"({sum(1 for e in ad if e.get('verified')):>2} verified)")
    for tag in ("attribution", "ad_network", "analytics"):
        n = sum(1 for e in ad if e.get("subtag") == tag)
        note = "   <- NOT tracking under Apple's definition" if tag == "analytics" else ""
        print(f"      {tag:<14} {n:>3}{note}")
    print("=" * 72)

    if unver:
        print(f"  {len(unver)} UNVERIFIED entries — any Tier 1 attribution resting")
        print("  on one of these is provisional and must be confirmed by hand:")
        for e in unver:
            who = e.get("provider") or e.get("vendor") or "?"
            print(f"    {e['host']:<44} {who}")
    else:
        print("  every entry verified")
    return 0


def controls(session_dirs: list[str] | None = None) -> int:
    """False-positive check against sessions from non-AI apps.

    An over-matching fingerprint list would inflate Tier 1 directly. Expect zero
    hits; anything else is a bug to fix before the main collection.
    """
    c = Classifier()
    dirs = [Path(d) for d in session_dirs] if session_dirs else sorted(
        d for d in paths.CAPTURES.glob("CTRL-*") if d.is_dir() and ".partial-" not in d.name
    )
    if not dirs:
        print("No control sessions found.")
        print(f"  Expected capture directories named CTRL-* under {rel(paths.CAPTURES)}/")
        print("  Run 5 non-AI apps through the same interaction script, capturing as")
        print("  CTRL-01..CTRL-05, then re-run: make controls")
        return 1

    total_flows = 0
    hosts: dict[str, int] = {}
    false_pos: list[tuple[str, str, str]] = []

    for d in dirs:
        jsonl = d / "flows.jsonl"
        if not jsonl.exists():
            print(f"  {d.name}: no flows.jsonl — skipped")
            continue
        for line in jsonl.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            total_flows += 1
            host = rec.get("host", "")
            hosts[host] = hosts.get(host, 0) + 1
            cl = c.classify(host)
            if cl.is_ai:
                false_pos.append((d.name, host, cl.provider))

    print(f"Control check — {len(dirs)} sessions, {total_flows} flows, {len(hosts)} distinct hosts")
    print("=" * 72)
    if false_pos:
        print(f"  {len(false_pos)} ai_inference match(es) in NON-AI apps — FALSE POSITIVES:")
        for sess, host, prov in false_pos:
            print(f"    {sess}  {host}  -> {prov}")
        print()
        print("  Fix config/fingerprints.yaml before the main collection.")
        return 1
    print("  0 ai_inference matches — as expected.")
    print("  Report this control run in the methods section either way.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.classify")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="report unverified fingerprint entries")
    c = sub.add_parser("controls", help="false-positive check on non-AI sessions")
    c.add_argument("dirs", nargs="*", help="session directories (default: captures/CTRL-*)")
    h = sub.add_parser("host", help="classify one host")
    h.add_argument("host")
    a = ap.parse_args(argv)

    if a.cmd == "check":
        return check()
    if a.cmd == "controls":
        return controls(a.dirs)
    cl = Classifier().classify(a.host)
    print(f"{cl.host}")
    print(f"  bucket:     {cl.bucket}")
    print(f"  pattern:    {cl.pattern or '(default)'}")
    if cl.provider:
        print(f"  provider:   {cl.provider}{'  [AGGREGATOR]' if cl.aggregator else ''}")
    if cl.vendor:
        print(f"  vendor:     {cl.vendor} ({cl.subtag})")
    print(f"  verified:   {cl.verified}")
    print(f"  ATT-relevant (tracking): {cl.is_tracking}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
