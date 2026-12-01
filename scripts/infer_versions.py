#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

"""
Print the release version table for a git ref.

For each package under `packages/`, find its last release tag
(`<package>-v<x.y.z>`), read the changelog fragments present at the ref, and
infer the bump the highest-ranked fragment type calls for:

    breaking -> major
    feature  -> minor
    bugfix, docs, misc -> patch

A package with no fragments is not bumped. Everything is read from git objects
at the ref, so the checkout's working tree and branch do not matter:

    uv run --script scripts/infer_versions.py [--ref REF]

A bump cascades to every dependent, transitively (OvertureMaps/schema-wg#441): a
package that depends on a bumped package takes a bump of at least the same size,
and raises its floor on it. Dependencies come from each package's
`project.dependencies`, plus the edges in `UNDECLARED_DEPENDENCIES`. A floor
raised for any other reason is not inferred; reconcile it by hand
(`docs/versioning.md`, "Workspace dependency floors").
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from graphlib import TopologicalSorter

# Fragment type -> bump, ordered from the largest bump down.
_BUMP_BY_TYPE = {
    "breaking": "major",
    "feature": "minor",
    "bugfix": "patch",
    "docs": "patch",
    "misc": "patch",
}
_BUMP_RANK = {"major": 3, "minor": 2, "patch": 1}
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_REQUIREMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# Dependencies a package has without declaring them. `overture-schema-pyspark`
# bundles PySpark validation code generated from the umbrella's models, so a
# schema change is a change to it, though its `pyproject.toml` names no
# `overture-schema` (OvertureMaps/schema-wg#441, "Schema-dependent packages").
# With no declared floor, the edge carries a bump and nothing else.
UNDECLARED_DEPENDENCIES = {"overture-schema-pyspark": ("overture-schema",)}


@dataclass
class PackageVersion:
    """One package's row in the version table.

    Attributes
    ----------
    package : str
        Distribution name, the directory name under `packages/`.
    last_tag : str | None
        Newest `<package>-v<x.y.z>` tag reachable from the ref, or None.
    bump : str | None
        `major`, `minor`, `patch`, or None when there is nothing to release.
    version : str | None
        The version after the bump, or None when not bumped.
    fragments : dict[str, list[str]]
        Fragment names grouped by towncrier type.
    floors : list[str]
        Floors this package raises on its bumped, declared dependencies, as
        `<dependency>>=<version>`.
    """

    package: str
    last_tag: str | None
    bump: str | None
    version: str | None
    fragments: dict[str, list[str]] = field(default_factory=dict)
    floors: list[str] = field(default_factory=list)


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    ).stdout


def parse_fragment(path: str) -> tuple[str, str] | None:
    """Split a fragment path into its name and towncrier type.

    Parameters
    ----------
    path : str
        Path of a file under a package's `changelog.d/`.

    Returns
    -------
    tuple[str, str] | None
        `(name, type)` for `<name>.<type>.md` with a known type, else None.
        `README.md` and unknown types give None.
    """
    base = path.rsplit("/", 1)[-1]
    parts = base.rsplit(".", 2)
    if len(parts) != 3 or parts[2] != "md" or parts[1] not in _BUMP_BY_TYPE:
        return None
    return parts[0], parts[1]


def infer_bump(types: list[str]) -> str | None:
    """Return the largest bump the fragment types call for.

    Parameters
    ----------
    types : list[str]
        Towncrier fragment types.

    Returns
    -------
    str | None
        `major`, `minor` or `patch`; None for an empty list.
    """
    bumps = [_BUMP_BY_TYPE[t] for t in types]
    return max(bumps, key=_BUMP_RANK.__getitem__, default=None)


def apply_bump(version: str, bump: str) -> str:
    """Return `version` raised by `bump`.

    Parameters
    ----------
    version : str
        A `major.minor.patch` version.
    bump : str
        `major`, `minor` or `patch`.

    Returns
    -------
    str
        The raised version, with lower fields reset to zero.
    """
    match = _VERSION.fullmatch(version)
    if match is None:
        raise ValueError(f"not a major.minor.patch version: {version!r}")
    major, minor, patch = (int(g) for g in match.groups())
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def _last_tag(package: str, ref: str) -> str | None:
    result = subprocess.run(
        [
            "git",
            "describe",
            "--tags",
            "--abbrev=0",
            "--match",
            f"{package}-v[0-9]*",
            ref,
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() or None


def _declared_dependencies(package: str, ref: str) -> list[str]:
    """Return the distribution names in `package`'s `project.dependencies`."""
    result = subprocess.run(
        ["git", "show", f"{ref}:packages/{package}/pyproject.toml"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return []
    requirements = tomllib.loads(result.stdout)["project"].get("dependencies", [])
    return [m.group() for r in requirements if (m := _REQUIREMENT_NAME.match(r))]


def _cascade(rows: list[PackageVersion], ref: str) -> None:
    """Raise each row to the largest bump among its dependencies, in place.

    Rows are visited dependencies first, so a bump reaches every transitive
    dependent. A dependent's floors are its bumped dependencies declared in its
    `pyproject.toml`; `UNDECLARED_DEPENDENCIES` edges add no floor.
    """
    by_package = {row.package: row for row in rows}
    declared = {
        row.package: [
            d for d in _declared_dependencies(row.package, ref) if d in by_package
        ]
        for row in rows
    }
    graph = {
        package: {*deps, *UNDECLARED_DEPENDENCIES.get(package, ())} & by_package.keys()
        for package, deps in declared.items()
    }
    for package in TopologicalSorter(graph).static_order():
        row = by_package[package]
        bumped = [by_package[d] for d in sorted(graph[package]) if by_package[d].bump]
        row.bump = max(
            (b for b in (row.bump, *(d.bump for d in bumped)) if b),
            key=_BUMP_RANK.__getitem__,
            default=None,
        )
        row.floors = [
            f"{d.package}>={d.version}"
            for d in bumped
            if d.package in declared[package] and d.version
        ]
        if row.last_tag and row.bump:
            current = row.last_tag.removeprefix(f"{package}-v")
            row.version = apply_bump(current, row.bump)


def collect(ref: str) -> list[PackageVersion]:
    """Build the version table for every package at `ref`.

    Parameters
    ----------
    ref : str
        Any git revision.

    Returns
    -------
    list[PackageVersion]
        One row per package directory, sorted by package name, each bumped
        at least as much as any package it depends on.
    """
    paths = _git("ls-tree", "-r", "--name-only", ref, "packages").splitlines()
    packages = sorted({p.split("/")[1] for p in paths})
    rows = []
    for package in packages:
        fragments: dict[str, list[str]] = {}
        prefix = f"packages/{package}/changelog.d/"
        for path in paths:
            parsed = path.startswith(prefix) and parse_fragment(path)
            if parsed:
                fragments.setdefault(parsed[1], []).append(parsed[0])
        tag = _last_tag(package, ref)
        bump = infer_bump(list(fragments))
        version = None
        if tag and bump:
            version = apply_bump(tag.removeprefix(f"{package}-v"), bump)
        rows.append(PackageVersion(package, tag, bump, version, fragments))
    _cascade(rows, ref)
    return rows


def _changes_cell(row: PackageVersion) -> str:
    """Return the fragments as `Bugfix: #3, #12. Misc: #1, +tidy.`, largest bump first.

    A fragment named for an issue or PR becomes `#<n>`, which GitHub links (and
    titles on hover); an orphan fragment (`+<name>`) keeps its name.
    """

    def ref(name: str) -> tuple[bool, int, str]:
        return (not name.isdigit(), int(name) if name.isdigit() else 0, name)

    parts = []
    for fragment_type in _BUMP_BY_TYPE:
        names = sorted(set(row.fragments.get(fragment_type, [])), key=ref)
        if names:
            refs = ", ".join(f"#{n}" if n.isdigit() else n for n in names)
            parts.append(f"{fragment_type.capitalize()}: {refs}.")
    return " ".join(parts)


def _version_cell(row: PackageVersion) -> str:
    """Return `<released> → <next>`, the released version alone, or `-` untagged."""
    released = row.last_tag.removeprefix(f"{row.package}-v") if row.last_tag else None
    if released and row.version and row.version != released:
        return f"{released} → {row.version}"
    return released or row.version or "-"


def render(rows: list[PackageVersion]) -> str:
    """Render the rows as a Markdown table.

    Parameters
    ----------
    rows : list[PackageVersion]
        Rows from `collect`.

    Returns
    -------
    str
        The table, ending in a newline. The `Version` column reads
        `2.0.0 → 2.0.1`, or the released version alone when it does not change;
        `Changes` lists each fragment's issue or PR number by type, which GitHub
        links.
    """
    lines = ["| Package | Bump | Version | Changes |", "|---|---|---|---|"]
    for row in rows:
        cells = [
            f"`{row.package}`",
            row.bump or "-",
            _version_cell(row),
            _changes_cell(row) or "-",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Print the version table.

    Parameters
    ----------
    argv : list[str] | None
        Arguments; defaults to `sys.argv[1:]`.

    Returns
    -------
    int
        Process exit status.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--ref", default="HEAD", help="git revision to read")
    args = parser.parse_args(argv)
    sys.stdout.write(render(collect(args.ref)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
