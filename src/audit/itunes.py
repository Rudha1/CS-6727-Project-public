"""Cached, rate-limited client for the iTunes Search, Lookup and chart endpoints.

Checked 2026-09-20: the legacy RSS feed is the only one with per-genre charts
(rss.marketingtools.apple.com 404s on a genre path), and it caps at 100 entries
per genre whatever limit you ask for. Search routinely returns fewer results
than the limit too, so cross-term dedupe matters.

Every response is cached under private/, and nothing cached is re-fetched.
"""

from __future__ import annotations

import json
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

import requests

from . import paths
from .util import DiskCache, RateLimiter

SEARCH_URL = "https://itunes.apple.com/search"
LOOKUP_URL = "https://itunes.apple.com/lookup"
CHART_URL = "https://itunes.apple.com/us/rss/topfreeapplications/limit={limit}/genre={genre_id}/json"

USER_AGENT = (
    "CS6727-ios-ai-disclosure-audit/0.1 "
    "(Georgia Tech cybersecurity practicum; contact via repository)"
)

# Apple caps this feed at 100 whatever we ask for. Recorded so the procedure log
# can state the ceiling instead of implying we read 200.
CHART_OBSERVED_CAP = 100


@dataclass
class FetchResult:
    """One endpoint response, with the provenance the procedure log needs."""

    url: str
    status: int
    body: str
    fetched_at: str
    from_cache: bool
    key: str

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except json.JSONDecodeError:
            return None


@dataclass
class ITunesClient:
    """Rate-limited, disk-cached HTTP client.

    `offline` refuses anything not already cached, which is how tests and re-runs
    guarantee they touch no network.
    """

    max_per_minute: int = 20
    offline: bool = False
    timeout: float = 30.0
    cache: DiskCache = field(init=False)
    limiter: RateLimiter = field(init=False)
    session: requests.Session = field(init=False)
    n_network: int = field(default=0, init=False)
    n_cached: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.cache = DiskCache(paths.CACHE_ITUNES)
        self.limiter = RateLimiter(self.max_per_window(), 60.0)
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT

    def max_per_window(self) -> int:
        return self.max_per_minute

    # --- core ----------------------------------------------------------------

    def _get(self, url: str, params: dict[str, Any] | None = None) -> FetchResult:
        full = url if not params else f"{url}?{urllib.parse.urlencode(params, quote_via=urllib.parse.quote)}"
        key = full

        hit = self.cache.get(key)
        if hit is not None:
            self.n_cached += 1
            return FetchResult(url=hit["url"], status=hit["status"], body=hit["body"],
                               fetched_at=hit["fetched_at"], from_cache=True, key=key)

        if self.offline:
            raise LookupError(f"offline and not cached: {full}")

        self.limiter.wait()
        resp = self.session.get(full, timeout=self.timeout)
        self.n_network += 1
        entry = self.cache.put(key, full, resp.status_code, resp.text)
        return FetchResult(url=full, status=resp.status_code, body=resp.text,
                           fetched_at=entry["fetched_at"], from_cache=False, key=key)

    # --- endpoints -----------------------------------------------------------

    def search(self, term: str, limit: int = 200, country: str = "us",
               entity: str = "software") -> tuple[list[dict[str, Any]], FetchResult]:
        r = self._get(SEARCH_URL, {
            "term": term, "country": country, "entity": entity, "limit": limit,
        })
        data = r.json() or {}
        return list(data.get("results") or []), r

    def lookup(self, track_ids: list[int | str], country: str = "us",
               ) -> tuple[list[dict[str, Any]], list[FetchResult]]:
        """Look up metadata in batches. Apple accepts comma-separated ids."""
        out: list[dict[str, Any]] = []
        fetches: list[FetchResult] = []
        batch = 100
        ids = [str(i) for i in track_ids]
        for i in range(0, len(ids), batch):
            chunk = ids[i:i + batch]
            r = self._get(LOOKUP_URL, {"id": ",".join(chunk), "country": country})
            fetches.append(r)
            data = r.json() or {}
            out.extend(data.get("results") or [])
        return out, fetches

    def chart(self, genre_id: int, limit: int = 200,
              ) -> tuple[list[dict[str, Any]], FetchResult]:
        """Top-free chart for one genre.

        Returns normalised `{"trackId", "trackName", "bundleId", "genre"}`
        dicts; full metadata must come from `lookup`.
        """
        url = CHART_URL.format(limit=limit, genre_id=genre_id)
        r = self._get(url)
        data = r.json() or {}
        entries = ((data.get("feed") or {}).get("entry")) or []
        if isinstance(entries, dict):      # Apple collapses a 1-entry feed
            entries = [entries]
        rows = []
        for e in entries:
            attrs = (e.get("id") or {}).get("attributes") or {}
            tid = attrs.get("im:id")
            if not tid:
                continue
            rows.append({
                "trackId": int(tid),
                "trackName": ((e.get("im:name") or {}).get("label")) or "",
                "bundleId": attrs.get("im:bundleId", ""),
                "genre": ((e.get("category") or {}).get("attributes") or {}).get("label", ""),
            })
        return rows, r

    def stats(self) -> dict[str, int]:
        s = self.cache.stats()
        s.update(network_requests=self.n_network, cache_hits=self.n_cached)
        return s
