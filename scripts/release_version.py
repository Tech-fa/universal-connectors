#!/usr/bin/env python3
"""The version a merge to main releases, worked out from git. Nothing is committed to main.

`version` in backend/pyproject.toml is the starting point x.y.z. Every merge (or direct commit) on main since that
line last changed, and which touched what goes into the image, adds one to z. To release a new minor or major
version, change that line in a pull request; only ever set it higher than the last release.

Prints `version=x.y.z` and `release=true`, or `release=false` when there is nothing new to publish: the version is
already tagged, or a newer one is. --write also writes the version into backend/pyproject.toml, for the image build.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

FILE = "backend/pyproject.toml"
PATHS = ("backend/app", "backend/alembic", "backend/alembic.ini", FILE, "frontend", "Dockerfile", ".dockerignore")
VERSION_LINE = re.compile(r'(?m)^(version\s*=\s*")(\d+)\.(\d+)\.(\d+)(")')
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")

Version = tuple[int, int, int]


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], check=False, cwd=root, capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def release_version(root: Path) -> Version:
    if git(root, "rev-parse", "--is-shallow-repository") == "true":
        raise SystemExit("The whole git history is needed (actions/checkout with fetch-depth: 0).")
    match = VERSION_LINE.search((root / FILE).read_text(encoding="utf-8"))
    if match is None:
        raise SystemExit(f"There is no x.y.z version line in {FILE}.")
    # --first-parent: main's own steps. A merged pull request is one, however many commits it has.
    since = git(root, "log", "-m", "--first-parent", "-1", "--format=%H", "-G^version *=", "HEAD", "--", FILE)
    count = git(root, "rev-list", "--count", "--first-parent", f"{since}..HEAD" if since else "HEAD", "--", *PATHS)
    return int(match[2]), int(match[3]), int(match[4]) + int(count)


def newest_release(root: Path) -> Version | None:
    found = [TAG.fullmatch(name) for name in git(root, "tag", "--list").splitlines()]
    return max(((int(m[1]), int(m[2]), int(m[3])) for m in found if m), default=None)


def main(root: Path, write: bool) -> None:
    version = release_version(root)
    newest = newest_release(root)
    text = ".".join(map(str, version))
    print(f"version={text}")
    print(f"release={'true' if newest is None or version > newest else 'false'}")
    if write:
        path = root / FILE
        source = path.read_text(encoding="utf-8")
        path.write_text(VERSION_LINE.sub(lambda m: m[1] + text + m[5], source, count=1), encoding="utf-8")


if __name__ == "__main__":
    main(Path(__file__).resolve().parents[1], "--write" in sys.argv[1:])
