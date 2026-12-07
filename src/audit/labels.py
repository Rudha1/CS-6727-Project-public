"""Scrape App Store Privacy Labels.

The public product page renders the whole label as HTML - section, purpose,
category, type - so there's no need for a private API. Checked 2026-09-20.

The parser keys off aria-label and class prefixes, never the Svelte build
hashes, since Apple changes those on every deploy. Anything outside Apple's
vocabulary is rejected rather than recorded, so a parser regression shows up as
a validation failure instead of quietly bad data.
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, field
from typing import Any

import requests
import yaml
from bs4 import BeautifulSoup, Tag

from . import paths
from .schemas import (COLUMNS, DATA_TYPES, PURPOSES, SECTION_HEADINGS,
                      TYPE_TO_CATEGORY, LabelRow, normalize_apostrophes)
from .util import DiskCache, RateLimiter, read_csv, rel, utc_now_iso, write_csv

PRODUCT_URL = "https://apps.apple.com/us/app/id{track_id}"

# Apple serves a different, label-less response to an unrecognised client, so a
# browser UA is needed. Ordinary public-page access, rate-limited.
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")


@dataclass
class ParsedLabel:
    rows: list[dict[str, str]] = field(default_factory=list)
    privacy_policy_url: str = ""
    label_last_updated: str = ""
    warnings: list[str] = field(default_factory=list)
    found_privacy_section: bool = False
    # Page has an App Privacy shelf but declares nothing. Different from "Data Not
    # Collected" (a claim) and from a parse failure - apps not updated since labels
    # arrived in Dec 2020 just don't have one.
    label_absent: bool = False


# =============================================================================
# Parsing
# =============================================================================

def _has_class_prefix(tag: Tag, prefix: str) -> bool:
    """Match a class by prefix, ignoring Apple's per-build Svelte hash."""
    classes = tag.get("class") or []
    return any(c == prefix or c.startswith(prefix) for c in classes)


def _text(tag: Tag | None) -> str:
    if tag is None:
        return ""
    return normalize_apostrophes(re.sub(r"\s+", " ", tag.get_text(" ", strip=True)).strip())


def parse_privacy_label(html: str) -> ParsedLabel:
    """Extract `(section, purpose, data_category, data_type)` rows from a page."""
    out = ParsedLabel()
    soup = BeautifulSoup(html, "lxml")

    containers = [t for t in soup.find_all(attrs={"aria-label": True})
                  if str(t.get("aria-label", "")).strip() in SECTION_HEADINGS]
    if not containers:
        has_shelf = bool(soup.find(attrs={"aria-label": "App Privacy"})) or \
            "App Privacy" in soup.get_text(" ", strip=True)
        if has_shelf:
            out.label_absent = True
            out.warnings.append(
                "App Privacy shelf present but no label declared - the app "
                "publishes no privacy label (typical of apps not updated since "
                "Apple introduced labels in December 2020)"
            )
        else:
            out.warnings.append("no privacy-label section found on the page")
        out.privacy_policy_url = _find_policy_url(soup)
        return out
    out.found_privacy_section = True

    # Each section renders twice: a summary card and an "is-detail-view" one that
    # carries the purpose breakdown. Prefer the detail view, fall back to summary so
    # a layout change degrades instead of returning nothing.
    detail = [c for c in containers if _has_class_prefix(c, "is-detail-view")]
    chosen = detail or containers

    seen: set[tuple[str, str, str, str]] = set()
    sections_seen: set[str] = set()

    for cont in chosen:
        heading = str(cont.get("aria-label", "")).strip()
        section = SECTION_HEADINGS.get(heading)
        if not section:
            continue
        sections_seen.add(section)

        if section == "data_not_collected":
            key = (section, "", "", "")
            if key not in seen:
                seen.add(key)
                out.rows.append({"section": section, "data_category": "",
                                 "data_type": "", "purpose": ""})
            continue

        if section == "data_used_to_track_you":
            # Apple's tracking section lists data CATEGORIES only - no purpose
            # breakdown and no data types. Parsing it like the linked sections
            # silently yields nothing.
            for li in cont.select("ul > li"):
                cat = _text(li)
                if cat not in DATA_TYPES:
                    if cat:
                        out.warnings.append(f"unknown tracking category {cat!r}")
                    continue
                key = (section, cat, "", "")
                if key not in seen:
                    seen.add(key)
                    out.rows.append({"section": section, "data_category": cat,
                                     "data_type": "", "purpose": ""})
            if not any(r["section"] == section for r in out.rows):
                out.warnings.append("Data Used to Track You present but no categories parsed")
            continue

        purpose_sections = [t for t in cont.find_all("section")
                            if _has_class_prefix(t, "purpose-section")]

        if purpose_sections:
            for ps in purpose_sections:
                purpose = _text(ps.find(["h4", "h3"]))
                if purpose not in PURPOSES:
                    out.warnings.append(f"unknown purpose {purpose!r} in {heading!r}")
                    continue
                for cat_el in ps.find_all(attrs={"class": True}):
                    if not _has_class_prefix(cat_el, "purpose-category"):
                        continue
                    _emit(out, seen, section, purpose, cat_el)
        else:
            # Summary card: categories with no purpose breakdown.
            for cat_el in cont.find_all(attrs={"class": True}):
                if not _has_class_prefix(cat_el, "purpose-category"):
                    continue
                _emit(out, seen, section, "", cat_el)
            if not any(r["section"] == section for r in out.rows):
                out.warnings.append(f"section {heading!r} present but no categories parsed")

    # A "Data Not Collected" declaration is exclusive; anything else alongside
    # it means the page was misread.
    if "data_not_collected" in sections_seen and len(sections_seen) > 1:
        out.warnings.append("data_not_collected declared alongside other sections")

    out.privacy_policy_url = _find_policy_url(soup)
    out.label_last_updated = _find_label_date(soup)
    return out


def _emit(out: ParsedLabel, seen: set, section: str, purpose: str, cat_el: Tag) -> None:
    title_el = next((t for t in cat_el.find_all(attrs={"class": True})
                     if _has_class_prefix(t, "category-title")), None)
    category = _text(title_el)
    types_ul = next((t for t in cat_el.find_all("ul")
                     if _has_class_prefix(t, "privacy-data-types")), None)
    types = [_text(li) for li in types_ul.find_all("li")] if types_ul else []
    if not types:
        out.warnings.append(f"category {category!r} in {section} has no data types")
        return
    for dt in types:
        if dt not in TYPE_TO_CATEGORY:
            out.warnings.append(f"out-of-vocabulary data type {dt!r}")
            continue
        real = TYPE_TO_CATEGORY[dt]
        if category and real != category:
            out.warnings.append(f"{dt!r} listed under {category!r}; Apple places it in {real!r}")
        key = (section, real, dt, purpose)
        if key in seen:
            continue
        seen.add(key)
        out.rows.append({"section": section, "data_category": real,
                         "data_type": dt, "purpose": purpose})


def _find_policy_url(soup: BeautifulSoup) -> str:
    for a in soup.find_all("a", href=True):
        label = (str(a.get("aria-label", "")) + " " + _text(a)).lower()
        if "privacy policy" in label:
            href = a["href"]
            if href.startswith("http") and "apple.com" not in href:
                return href
    return ""


def _find_label_date(soup: BeautifulSoup) -> str:
    m = re.search(r"(?:updated|as of)\s+([A-Z][a-z]+ \d{1,2},? \d{4})",
                  soup.get_text(" ", strip=True))
    return m.group(1) if m else ""


# =============================================================================
# Fetching
# =============================================================================

class AppStoreClient:
    def __init__(self, max_per_minute: int = 20, offline: bool = False,
                 timeout: float = 30.0) -> None:
        self.cache = DiskCache(paths.CACHE_APPSTORE)
        self.limiter = RateLimiter(max_per_minute, 60.0)
        self.offline = offline
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT,
                                     "Accept-Language": "en-US,en;q=0.9"})
        self.n_network = 0
        self.n_cached = 0

    def fetched_at(self, track_id: str | int) -> str:
        """When the cached copy of the page was fetched; a label can change after."""
        hit = self.cache.get(PRODUCT_URL.format(track_id=track_id))
        return (hit or {}).get("fetched_at", "")

    def product_page(self, track_id: str | int) -> tuple[str, int, bool]:
        url = PRODUCT_URL.format(track_id=track_id)
        hit = self.cache.get(url)
        if hit is not None:
            self.n_cached += 1
            return hit["body"], hit["status"], True
        if self.offline:
            raise LookupError(f"offline and not cached: {url}")
        self.limiter.wait()
        # allow_redirects: the id-only URL 301s to the slugged canonical URL,
        # and the unfollowed response has an empty body.
        r = self.session.get(url, timeout=self.timeout, allow_redirects=True)
        self.n_network += 1
        # Apple serves UTF-8 but does not always declare a charset, and per the
        # HTTP spec requests then falls back to ISO-8859-1 - which renders
        # "Developer\u2019s Advertising or Marketing" as mojibake and silently
        # drops that purpose from every label declaring it. Decode explicitly.
        body = r.content.decode("utf-8", errors="replace")
        self.cache.put(url, url, r.status_code, body)
        return body, r.status_code, False


# =============================================================================
# Commands
# =============================================================================

def _targets() -> list[tuple[str, str, str]]:
    """(app_id, trackId, frame_id) for the sampled apps, joined through the private map."""
    sample = read_csv(paths.SAMPLE_CSV)
    id_map = {r["frame_id"]: r for r in read_csv(paths.ID_MAP)}
    out = []
    for r in sample:
        m = id_map.get(r["frame_id"])
        if m and m.get("trackId"):
            out.append((r["app_id"], m["trackId"], r["frame_id"]))
    return out


def scrape(limit: int | None = None, offline: bool = False,
           max_per_minute: int = 20, client: Any = None) -> int:
    paths.ensure_dirs()
    targets = _targets()
    if not targets:
        print("No sampled apps to scrape.")
        print(f"  Need {rel(paths.SAMPLE_CSV)} and {rel(paths.ID_MAP)}. Run: make sample")
        return 1
    if limit:
        targets = targets[:limit]

    kw = yaml.safe_load(paths.KEYWORDS_YAML.read_text())
    provider_kw = kw["provider_mention_keywords"]
    from .frame import match_keywords

    client = client or AppStoreClient(max_per_minute=max_per_minute, offline=offline)
    label_rows: list[dict[str, Any]] = []
    meta_rows: list[dict[str, Any]] = []
    failures: list[str] = []

    print(f"Scraping Privacy Labels for {len(targets)} apps...")
    for app_id, track_id, frame_id in targets:
        try:
            html, status, cached = client.product_page(track_id)
        except (requests.RequestException, LookupError) as e:
            failures.append(app_id)
            meta_rows.append(_meta(app_id, False, "", 0, [f"fetch failed: {e}"]))
            print(f"  {app_id}  FETCH FAILED  {type(e).__name__}")
            continue

        if status != 200:
            failures.append(app_id)
            meta_rows.append(_meta(app_id, False, "", 0, [f"HTTP {status}"]))
            print(f"  {app_id}  HTTP {status}")
            continue

        parsed = parse_privacy_label(html)
        fetched = getattr(client, "fetched_at", lambda _: "")(track_id) or utc_now_iso()
        valid: list[dict[str, Any]] = []
        for r in parsed.rows:
            row = LabelRow(app_id=app_id, source="scraped", retrieved_at=fetched, **r)
            try:
                row.check_consistent()
            except ValueError as e:
                parsed.warnings.append(f"rejected row: {e}")
                continue
            valid.append(row.model_dump())
        label_rows.extend(valid)

        # descriptions are saved under the frame id at frame-build time
        desc_file = paths.DESCRIPTIONS / f"{frame_id}.txt"
        listing = desc_file.read_text(encoding="utf-8") if desc_file.exists() else ""
        hay = listing + " " + " ".join(f"{r['data_type']} {r['purpose']}" for r in valid)
        mentions = match_keywords(hay, provider_kw)

        if not parsed.found_privacy_section:
            failures.append(app_id)

        meta_rows.append(_meta(
            app_id, parsed.found_privacy_section, parsed.privacy_policy_url,
            len(valid), parsed.warnings, parsed.label_last_updated, mentions, valid,
            label_absent=parsed.label_absent, retrieved_at=fetched,
        ))
        flag = "cached" if cached else "fetched"
        print(f"  {app_id}  {len(valid):>3} rows  {flag}"
              + (f"  [{len(parsed.warnings)} warnings]" if parsed.warnings else ""))

    write_csv(paths.PRIVACY_LABELS_CSV, label_rows, COLUMNS["privacy_labels"],
              sort_key=lambda r: (r["app_id"], r["section"], r["data_category"],
                                  r["data_type"], r["purpose"]))
    write_csv(paths.LABEL_META_CSV, meta_rows, COLUMNS["label_meta"],
              sort_key=lambda r: r["app_id"])

    print()
    print(f"  {len(label_rows)} label rows for {len(targets) - len(failures)}/{len(targets)} apps")
    print(f"  network: {client.n_network}   cached: {client.n_cached}")
    if failures:
        print(f"  {len(failures)} unresolved: {', '.join(failures[:12])}")
        print("  Run: make labels-worksheet   to produce a manual-entry sheet for these.")
    print(f"  Then: make labels-validate")
    return 0


def _meta(app_id: str, ok: bool, policy_url: str, n: int, warnings: list[str],
          last_updated: str = "", mentions: list[str] | None = None,
          rows: list[dict[str, Any]] | None = None,
          label_absent: bool = False, retrieved_at: str = "") -> dict[str, Any]:
    rows = rows or []
    not_collected = any(r["section"] == "data_not_collected" for r in rows)
    has_user_content = any(r["data_category"] == "User Content" for r in rows)
    return {
        "app_id": app_id, "label_retrieved": ok, "label_absent": label_absent,
        "label_source": "scraped" if ok else "",
        "retrieved_at": retrieved_at or utc_now_iso(),
        "privacy_policy_url_present": bool(policy_url),
        "label_last_updated": last_updated,
        "ai_mention_in_listing": bool(mentions),
        "ai_mention_source": "listing+label" if mentions else "",
        "ai_mention_matches": mentions or [],
        "declares_data_not_collected": not_collected,
        # A contrary-disclosure candidate: no User Content declared anywhere,
        # which R2 tests against an observed user-content flow.
        "declares_no_user_content": ok and not has_user_content,
        "n_label_rows": n, "parse_warnings": warnings[:6],
    }


def validate() -> int:
    """Reject anything outside Apple's controlled vocabulary."""
    rows = read_csv(paths.PRIVACY_LABELS_CSV)
    meta = {m["app_id"]: m for m in read_csv(paths.LABEL_META_CSV)}
    if not rows and not meta:
        print(f"No labels recorded. Run: make labels")
        return 1

    problems: list[str] = []
    for i, r in enumerate(rows, start=2):
        try:
            LabelRow(**{k: r.get(k, "") for k in
                        ("app_id", "section", "data_category", "data_type",
                         "purpose", "source", "retrieved_at")}).check_consistent()
        except Exception as e:
            problems.append(f"row {i} ({r.get('app_id')}): {e}")

    by_app: dict[str, int] = {}
    for r in rows:
        by_app[r["app_id"]] = by_app.get(r["app_id"], 0) + 1

    sampled = {a for a, _, _ in _targets()} or set(meta)
    missing = sorted(a for a in sampled if a not in by_app)
    not_collected = [a for a, m in meta.items()
                     if str(m.get("declares_data_not_collected", "")).lower() == "true"]
    absent = [a for a, m in meta.items()
              if str(m.get("label_absent", "")).lower() == "true"]
    no_user_content = [a for a, m in meta.items()
                       if str(m.get("declares_no_user_content", "")).lower() == "true"]

    print(f"Privacy Label validation — {rel(paths.PRIVACY_LABELS_CSV)}")
    print("=" * 72)
    print(f"  apps with labels:          {len(by_app)} / {len(sampled)}")
    print(f"  label rows:                {len(rows)}")
    print(f"  vocabulary violations:     {len(problems)}")
    print(f"  declaring Data Not Collected:       {len(not_collected)}")
    print(f"  declaring no User Content anywhere: {len(no_user_content)}")
    print(f"  publishing NO label at all:         {len(absent)}")
    print("=" * 72)
    if absent:
        print("  A missing label is not a 'Data Not Collected' claim and cannot")
        print("  trigger R2. It is silence, which is R5/R6 territory. Never merge")
        print("  the two counts.")
    if not_collected or no_user_content:
        print("  Those apps are CONTRARY-DISCLOSURE CANDIDATES (rule R2) if traffic")
        print("  later shows user content leaving. They are not findings yet.")
    if missing:
        print(f"  {len(missing)} app(s) with no label: {', '.join(missing[:12])}")
        print("  Run: make labels-worksheet")
    for p in problems[:20]:
        print(f"    {p}")
    return 1 if problems else 0


def worksheet() -> int:
    """Manual-entry sheet for apps the scraper could not resolve."""
    meta = {m["app_id"]: m for m in read_csv(paths.LABEL_META_CSV)}
    have = {r["app_id"] for r in read_csv(paths.PRIVACY_LABELS_CSV)}
    sampled = [a for a, _, _ in _targets()] or sorted(meta)
    todo = [a for a in sampled if a not in have]
    if not todo:
        print("Every sampled app has a scraped label. No worksheet needed.")
        return 0

    id_map = {r["frame_id"]: r for r in read_csv(paths.ID_MAP)}
    frame_of = {r["app_id"]: r["frame_id"] for r in read_csv(paths.SAMPLE_CSV)}

    rows = [{
        "app_id": a,
        "app_store_url": id_map.get(frame_of.get(a, ""), {}).get("trackViewUrl", ""),
        "section": "", "data_category": "", "data_type": "", "purpose": "",
        "source": "manual", "retrieved_at": "",
    } for a in todo]

    out = paths.PRIVATE / "privacy_labels_manual.csv"
    write_csv(out, rows, ("app_id", "app_store_url", "section", "data_category",
                          "data_type", "purpose", "source", "retrieved_at"),
              sort_key=lambda r: r["app_id"])

    vocab = paths.PRIVATE / "privacy_labels_vocabulary.md"
    L = ["# Allowed values for the manual Privacy Label sheet", "",
         "One row per `(section, data_category, data_type, purpose)`. Add rows as",
         "needed — the pre-filled sheet has one blank row per app.", "",
         "## section", ""]
    for s in SECTION_HEADINGS.values():
        L.append(f"- `{s}`")
    L += ["", "A `data_not_collected` row has NO category, type, or purpose.", "",
          "## purpose", ""]
    L += [f"- `{p}`" for p in PURPOSES]
    L += ["", "## data_category -> data_type", ""]
    from .schemas import DATA_TYPES
    for cat, types in DATA_TYPES.items():
        L.append(f"**{cat}**")
        L += [f"  - `{t}`" for t in types]
        L.append("")
    vocab.write_text("\n".join(L) + "\n", encoding="utf-8")

    print(f"{len(todo)} app(s) need manual label entry:")
    print(f"  sheet:      {out}")
    print(f"  vocabulary: {vocab}")
    print("  Fill it in, then: make labels-validate")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.labels")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scrape")
    s.add_argument("--limit", type=int, default=None)
    s.add_argument("--offline", action="store_true")
    s.add_argument("--rate", type=int, default=20)
    sub.add_parser("validate")
    sub.add_parser("worksheet")
    a = ap.parse_args(argv)
    if a.cmd == "scrape":
        return scrape(limit=a.limit, offline=a.offline, max_per_minute=a.rate)
    if a.cmd == "validate":
        return validate()
    return worksheet()


if __name__ == "__main__":
    raise SystemExit(main())
