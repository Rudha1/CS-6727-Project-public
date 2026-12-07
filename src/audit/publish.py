"""Build the public copy of the repo: make public DEST=../CS-6727-Project-public.

It is the committed tree at HEAD minus the columns that let anyone look an app
up on the App Store directly: the exact version and its release time, the exact
rating count, the language list, and the app version a session ran. dev_scale
stays as the rating-count range. The private repo keeps everything, history
included.
"""

from __future__ import annotations

import argparse
import csv
import io
import shutil
import subprocess
import tarfile
from pathlib import Path

from . import paths
from .util import atomic_write_text, read_csv, utc_now_iso, write_csv

REDACT = {
    "data/frame/frame.csv": ("user_rating_count", "language_codes", "version",
                             "current_version_release_date"),
    "data/frame/screening.csv": ("user_rating_count", "language_codes"),
    "data/sample/sample.csv": ("user_rating_count",),
    "data/sample/reserve.csv": ("user_rating_count",),
    "data/sessions/session_log.csv": ("app_version",),
}

NOTE = """> **Public copy.** Built by `make public` from commit `{sha}` of the private
> repository on {date}. Removed from the data, because each lets anyone look an
> app up on the App Store: {columns}. `dev_scale` stays as the rating-count
> range. The sample draw cannot be re-run from this copy, and commit hashes named
> inside files refer to the private history. The IDs are pseudonyms, not
> anonymity: someone who re-ran the enumeration and the label fetch could still
> match apps by their Privacy Labels.

"""


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=paths.ROOT, check=True,
                          capture_output=True, text=True).stdout


def header(path: Path) -> list[str]:
    with open(path, encoding="utf-8", newline="") as fh:
        return next(csv.reader(fh), [])


def redact(path: Path, drop: tuple[str, ...]) -> None:
    cols = header(path)
    missing = [c for c in drop if c not in cols]
    if missing:
        raise SystemExit(f"{path.name} has no column {missing}; update REDACT")
    write_csv(path, read_csv(path), [c for c in cols if c not in drop])


def build(dest: Path) -> int:
    if dest.exists() and any(p.name != ".git" for p in dest.iterdir()):
        readme = dest / "README.md"
        if not (readme.exists() and "**Public copy.**" in readme.read_text()):
            print(f"{dest} is not empty and is not an earlier public copy. Refusing to clear it.")
            return 1
    if _git("status", "--porcelain").strip():
        print("Commit or stash changes first: the copy is built from HEAD.")
        return 1
    sha = _git("rev-parse", "--short", "HEAD").strip()
    dest.mkdir(parents=True, exist_ok=True)
    for p in dest.iterdir():
        if p.name != ".git":
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    tar = subprocess.run(["git", "archive", "HEAD"], cwd=paths.ROOT, check=True,
                         capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        tf.extractall(dest, filter="data")

    for rel_path, drop in REDACT.items():
        redact(dest / rel_path, drop)
    dropped = {c for d in REDACT.values() for c in d}
    for p in (dest / "data").rglob("*.csv"):
        left = dropped & set(header(p))
        if left:
            raise SystemExit(f"{p.relative_to(dest)} still has {sorted(left)}")

    columns = ", ".join(f"`{c}`" for c in sorted(dropped))
    readme = dest / "README.md"
    title, rest = readme.read_text().split("\n", 1)
    note = NOTE.format(sha=sha, date=utc_now_iso()[:10], columns=columns)
    atomic_write_text(readme, f"{title}\n\n{note}{rest.lstrip()}")
    print(f"Public copy of {sha} written to {dest}; removed {columns}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.publish")
    ap.add_argument("--dest", required=True)
    a = ap.parse_args(argv)
    return build(Path(a.dest).expanduser())


if __name__ == "__main__":
    raise SystemExit(main())
