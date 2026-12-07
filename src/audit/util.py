"""CSV writing, hashing, rate limiting, and the response cache.

write_csv takes an explicit column order and sort key so re-runs produce
identical files. RateLimiter and DiskCache keep us polite to Apple - 20 requests
a minute, and nothing already cached is re-fetched.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# --- time --------------------------------------------------------------------

ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"


def utc_now_iso() -> str:
    """Current UTC time as `2026-09-20T18:04:11Z`."""
    return datetime.now(timezone.utc).strftime(ISO_FMT)


# --- hashing -----------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --- atomic / deterministic writes -------------------------------------------

def atomic_write_text(path: str | Path, text: str) -> None:
    """Write `text` to `path` via a temp file + rename.

    Avoids leaving a half-written CSV behind if a long frame build is
    interrupted, which would otherwise look like a complete but short dataset.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def atomic_write_json(path: str | Path, obj: Any) -> None:
    """Write pretty JSON with sorted keys, so diffs are meaningful."""
    atomic_write_text(path, json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def fmt_value(v: Any) -> str:
    """Normalise a value to its canonical CSV form.

    Booleans become true/false to match the YAML configs, None becomes empty,
    floats drop a trailing .0 so 0.0 and 0 can't produce two different files for
    the same data, and embedded newlines get collapsed - a stray newline in an App
    Store description would otherwise break row-per-line readability.
    """
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "|".join(fmt_value(x) for x in v)
    s = str(v)
    return re.sub(r"\s*\n\s*", " ", s).strip()


def parse_bool(v: Any) -> bool:
    """Parse the CSV/YAML boolean spellings this project emits and accepts."""
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in {"true", "t", "yes", "y", "1"}


def split_list(v: Any) -> list[str]:
    """Inverse of the `|`-joined list encoding used by `fmt_value`."""
    s = ("" if v is None else str(v)).strip()
    return [p for p in s.split("|") if p] if s else []


def write_csv(
    path: str | Path,
    rows: Iterable[Mapping[str, Any]],
    columns: Sequence[str],
    sort_key: Callable[[Mapping[str, Any]], Any] | None = None,
) -> int:
    """Write rows deterministically and return the count.

    `columns` fixes the header order; unlisted keys are dropped and missing ones
    written blank. Pass a `sort_key` for anything committed, or a re-run can
    produce a different file from identical data.
    """
    rows = list(rows)
    if sort_key is not None:
        rows = sorted(rows, key=sort_key)
    buf = []
    w = csv.writer(_Sink(buf), lineterminator="\n")
    w.writerow(list(columns))
    for r in rows:
        w.writerow([fmt_value(r.get(c)) for c in columns])
    atomic_write_text(path, "".join(buf))
    return len(rows)


class _Sink:
    """Minimal write-only file-like object collecting into a list."""

    def __init__(self, buf: list[str]) -> None:
        self._buf = buf

    def write(self, s: str) -> int:
        self._buf.append(s)
        return len(s)


def read_csv(path: str | Path) -> list[dict[str, str]]:
    """Read a CSV written by `write_csv`. Missing file -> empty list."""
    path = Path(path)
    if not path.exists():
        return []
    with open(path, encoding="utf-8", newline="") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


# --- politeness --------------------------------------------------------------

class RateLimiter:
    """Sliding-window limiter, 20 requests a minute by default.

    Blocks rather than dropping requests, since a skipped query would silently
    change the sampling frame.
    """

    def __init__(self, max_per_window: int = 20, window_seconds: float = 60.0) -> None:
        self.max_per_window = max_per_window
        self.window_seconds = window_seconds
        self._hits: list[float] = []

    def wait(self) -> float:
        """Block until another request is allowed. Returns seconds slept."""
        slept = 0.0
        while True:
            now = time.monotonic()
            self._hits = [t for t in self._hits if now - t < self.window_seconds]
            if len(self._hits) < self.max_per_window:
                self._hits.append(now)
                return slept
            sleep_for = self.window_seconds - (now - self._hits[0]) + 0.01
            time.sleep(sleep_for)
            slept += sleep_for


class DiskCache:
    """Content cache for HTTP responses, keyed by a caller-supplied string.

    Lives under `private/cache/` (gitignored) because cached App Store
    responses contain app names, seller names, and descriptions.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        digest = sha256_text(key)
        return self.root / digest[:2] / f"{digest}.json"

    def has(self, key: str) -> bool:
        return self._path(key).exists()

    def get(self, key: str) -> dict[str, Any] | None:
        p = self._path(key)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    def put(self, key: str, url: str, status: int, body: str) -> dict[str, Any]:
        entry = {
            "key": key,
            "url": url,
            "status": status,
            "fetched_at": utc_now_iso(),
            "body_sha256": sha256_text(body),
            "body": body,
        }
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(p, entry)
        return entry

    def stats(self) -> dict[str, int]:
        files = list(self.root.rglob("*.json"))
        return {
            "entries": len(files),
            "bytes": sum(f.stat().st_size for f in files),
        }


def slugify(s: str) -> str:
    """Filesystem-safe slug, used for cache keys and snapshot filenames."""
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def rel(path: str | Path) -> str:
    """Repo-relative path for display, falling back to the absolute path.

    Output messages name files constantly; a path outside the repository (a
    temp directory under test, say) must not raise out of a print statement.
    """
    from . import paths as _paths
    p = Path(path)
    try:
        return str(p.relative_to(_paths.ROOT))
    except ValueError:
        return str(p)
