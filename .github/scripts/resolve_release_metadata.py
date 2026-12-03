# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Resolve rebase conflicts in pyproject.toml files that come from release metadata.

    uv run --script .github/scripts/resolve_release_metadata.py <path>...

A release on `main` rewrites each package's `version` line and its workspace
dependency floors (`"overture-schema-system>=2.1.0"`). git reports a conflict
when `vnext` changes a neighbouring line, although the two changes do not
disagree. For each conflicted path, this script compares each side with the
common ancestor: a one-sided change is kept, two raises take the higher value
(so a major bump made on `vnext` survives), and any other disagreement fails.
Resolved lines are set to one value in all three versions of the file, and git
merges what is left.

Paths that then merge cleanly are written and staged. Paths that still
conflict, or that repeat a key or use a floor form other than a plain
`>=X.Y.Z`, are left untouched, and the exit status is 1.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

Version = tuple[int, int, int]

_SEMVER = r"(\d+)\.(\d+)\.(\d+)"
_PATTERNS = (
    re.compile(rf'^(?P<head>(?P<key>version) = "){_SEMVER}(?P<tail>"\s*)$'),
    re.compile(
        rf'^(?P<head>\s*"(?P<key>overture-schema[a-z-]*)>=){_SEMVER}(?P<tail>",?\s*)$'
    ),
)


def _match(line: str) -> re.Match[str] | None:
    for pattern in _PATTERNS:
        match = pattern.match(line)
        if match:
            return match
    return None


def _versions(text: str) -> dict[str, Version] | None:
    """Map each release-metadata key to its version, or None when a key repeats."""
    found: dict[str, Version] = {}
    for line in text.splitlines():
        match = _match(line)
        if match:
            key = match.group("key")
            if key in found:
                return None
            found[key] = tuple(int(match.group(i)) for i in (3, 4, 5))  # type: ignore[assignment]
    return found


def _pin(text: str, pinned: dict[str, Version]) -> str:
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        match = _match(line)
        if match and match.group("key") in pinned:
            version = ".".join(str(n) for n in pinned[match.group("key")])
            lines[i] = f"{match.group('head')}{version}{match.group('tail')}"
    return "".join(lines)


_CONFLICT = object()


def _combine(
    base: Version | None, ours: Version | None, theirs: Version | None
) -> Version | None | object:
    """Return the version both sides agree on, None to leave the line to git, or _CONFLICT."""
    if ours is None or theirs is None:
        # A one-sided add or remove is git's to merge; a removal against a change is not.
        present = ours if theirs is None else theirs
        return None if base is None or present == base else _CONFLICT
    if ours == theirs:
        return ours
    if base is None:
        return _CONFLICT
    if ours == base:
        return theirs
    if theirs == base:
        return ours
    # Both sides changed the line; only two raises combine.
    return max(ours, theirs) if ours > base and theirs > base else _CONFLICT


def resolve(base: str, ours: str, theirs: str) -> str | None:
    """
    Merge three versions of a pyproject.toml, ignoring release metadata.

    Parameters
    ----------
    base : str
        The common ancestor.
    ours : str
        The side being rebased onto.
    theirs : str
        The commit being replayed.

    Returns
    -------
    str | None
        The merged file, or None when lines other than versions and
        workspace floors conflict.
    """
    all_versions = [_versions(text) for text in (base, ours, theirs)]
    if any(versions is None for versions in all_versions):
        return None
    base_versions, ours_versions, theirs_versions = all_versions  # type: ignore[misc]
    pinned: dict[str, Version] = {}
    for key in ours_versions.keys() | theirs_versions.keys():
        value = _combine(
            base_versions.get(key), ours_versions.get(key), theirs_versions.get(key)
        )
        if value is _CONFLICT:
            return None
        if isinstance(value, tuple):
            pinned[key] = value

    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            path = Path(tmp, name)
            path.write_text(_pin(text, pinned), encoding="utf-8", newline="")
            paths.append(str(path))
        merged = subprocess.run(
            ["git", "merge-file", "-p", "--quiet", *paths],
            capture_output=True,
            check=False,
        )
    if merged.returncode != 0:
        return None
    return merged.stdout.decode("utf-8")


def _stage(number: int, path: str) -> str | None:
    shown = subprocess.run(
        ["git", "show", f":{number}:{path}"], capture_output=True, check=False
    )
    return shown.stdout.decode("utf-8") if shown.returncode == 0 else None


def main(paths: list[str]) -> int:
    """
    Resolve and stage each conflicted path.

    Parameters
    ----------
    paths : list[str]
        Conflicted pyproject.toml files, relative to the repository root.

    Returns
    -------
    int
        0 when every path was resolved, otherwise 1.
    """
    status = 0
    for path in paths:
        base, ours, theirs = (_stage(n, path) for n in (1, 2, 3))
        merged = (
            None
            if base is None or ours is None or theirs is None
            else resolve(base, ours, theirs)
        )
        if merged is None:
            print(f"{path}: conflict is not confined to release metadata")
            status = 1
            continue
        Path(path).write_text(merged, encoding="utf-8", newline="")
        subprocess.run(["git", "add", "--", path], check=True)
        print(f"{path}: resolved release metadata")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
