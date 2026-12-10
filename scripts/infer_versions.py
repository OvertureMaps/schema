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

A package with no fragments is bumped only by the cascade or a version raised by
hand, both below. Any other file in a `changelog.d/`, `README.md` and dotfiles
aside, is an error. The table is read from git objects at
the ref, so printing it does not depend on the checkout:

    uv run --script scripts/infer_versions.py [--ref REF] [--apply]

`--apply` also writes the table into the working tree's `pyproject.toml` files, so
`--ref` must then name the commit `HEAD` does. It writes each bumped package's
version and each floor the cascade raises, and never lowers either. A floor is the
dependency's version as written, so one raised by hand past the table's version sets
its dependents' floors. A version or floor lowered by hand below what the table
infers is raised again by the next `--apply`. A line it has to write and cannot
match is an error, raised before any file is written. Run `uv lock` afterward.

A version raised by hand past the inferred one is the package's version, and the
step to it from the last tag is the package's bump when that is the larger. Under
`--apply` it is read from the working tree, so it counts before it is committed.

Release tags are read from the history of `--ref`. A shallow clone is deepened from
`origin` until each package's last tag is reachable or the history is complete, and
the script exits with an error when it cannot be deepened.

A bump cascades to every dependent, transitively (OvertureMaps/schema-wg#441): a
package that depends on a bumped package takes a bump of at least the same size, and
raises its floor on it; `--apply` writes those floors. Dependencies come from each
package's `project.dependencies`, plus the edges in `UNDECLARED_DEPENDENCIES`. A floor
raised for any other reason is not inferred; reconcile it by hand
(`docs/versioning.md`, "Workspace dependency floors").
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from graphlib import TopologicalSorter
from pathlib import Path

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
# The package's own version: the first quoted `version` line, as `make changelog`
# reads it. Tool tables further down have unquoted integer versions.
_PROJECT_VERSION = re.compile(r'^version = "([^"]*)"$', re.MULTILINE)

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
        `major`, `minor`, `patch`, or None when there is nothing to release: the
        largest of what the fragments and dependencies call for and the step from
        the last tag to `version`.
    version : str | None
        The version `--apply` leaves: the inferred one, or a higher one set by
        hand; None when there is nothing to release.
    fragments : dict[str, list[str]]
        Fragment names grouped by towncrier type.
    floors : list[str]
        Floors this package raises on its bumped, declared dependencies, as
        `<dependency>>=<version>`.
    inferred_version : str | None
        The version the fragments and the cascade imply, before any hand edit.
    """

    package: str
    last_tag: str | None
    bump: str | None
    version: str | None
    fragments: dict[str, list[str]] = field(default_factory=dict)
    floors: list[str] = field(default_factory=list)
    inferred_version: str | None = None

    @property
    def set_by_hand(self) -> bool:
        """Whether `version` differs from the inferred version."""
        return self.version != self.inferred_version


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    ).stdout


def _commit_id(rev: str) -> str:
    return _git("rev-parse", "--verify", f"{rev}^{{commit}}").strip()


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


def _collect_fragments(prefix: str, paths: list[str]) -> dict[str, list[str]]:
    """Group the fragments under `prefix` by type; exit on a file that is not one."""
    fragments: dict[str, list[str]] = {}
    for path in paths:
        if not path.startswith(prefix):
            continue
        name = path.removeprefix(prefix)
        if name == "README.md" or name.startswith("."):
            continue
        parsed = parse_fragment(path)
        if parsed is None:
            types = ", ".join(_BUMP_BY_TYPE)
            raise SystemExit(
                f"infer_versions: {path} is not a fragment; name it "
                f"<name>.<type>.md, with <type> one of {types}"
            )
        fragments.setdefault(parsed[1], []).append(parsed[0])
    return fragments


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
    return _largest(*(_BUMP_BY_TYPE[t] for t in types))


def _largest(*bumps: str | None) -> str | None:
    return max((b for b in bumps if b), key=_BUMP_RANK.__getitem__, default=None)


def _bump_between(old: str, new: str) -> str | None:
    """The bump class of the step from `old` to `new`; None unless `new` is higher."""
    before, after = _version_key(old), _version_key(new)
    if after <= before:
        return None
    if after[0] > before[0]:
        return "major"
    return "minor" if after[1] > before[1] else "patch"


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
    major, minor, patch = _version_key(version)
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def _version_key(version: str) -> tuple[int, ...]:
    match = _VERSION.fullmatch(version)
    if match is None:
        raise ValueError(f"not a major.minor.patch version: {version!r}")
    return tuple(int(g) for g in match.groups())


def _raise_version(text: str, version: str) -> str:
    match = _PROJECT_VERSION.search(text)
    if match is None or _version_key(match.group(1)) >= _version_key(version):
        return text
    return text[: match.start(1)] + version + text[match.end(1) :]


def _floor_pattern(dependency: str) -> re.Pattern[str]:
    # `>=` right after the quoted name, so `overture-schema` never matches
    # `overture-schema-cli`.
    return re.compile(rf'"{re.escape(dependency)}>=(\d+\.\d+\.\d+)(?=[",])')


def _raise_floor(text: str, dependency: str, version: str) -> str:
    """Raise every floor on `dependency` below `version` to it."""

    def raise_one(match: re.Match[str]) -> str:
        floor = max(match.group(1), version, key=_version_key)
        return f'"{dependency}>={floor}'

    return _floor_pattern(dependency).sub(raise_one, text)


def write_versions(rows: list[PackageVersion], root: Path) -> None:
    """Write each row's version and floors into its `pyproject.toml`.

    Versions go first. Each floor is then the dependency's version as written,
    so a dependency raised by hand past the table's version sets the floor.
    Nothing is lowered. A line to write that is not there in the form the write
    matches is an error, raised before any file is written.

    Parameters
    ----------
    rows : list[PackageVersion]
        Rows from `collect`.
    root : Path
        Repository root holding `packages/`.
    """
    texts: dict[str, str] = {}

    def read(package: str) -> str:
        if package not in texts:
            texts[package] = (root / _manifest_path(package)).read_text()
        return texts[package]

    for row in rows:
        if row.version:
            text = read(row.package)
            if not _PROJECT_VERSION.search(text):
                raise _unwritable(row.package, 'version = "<x.y.z>"')
            texts[row.package] = _raise_version(text, row.version)
    for row in rows:
        for floor in row.floors:
            dependency, version = floor.split(">=")
            text = read(row.package)
            if not _floor_pattern(dependency).search(text):
                raise _unwritable(row.package, f'"{dependency}>=<x.y.z>"')
            written = _PROJECT_VERSION.search(read(dependency))
            texts[row.package] = _raise_floor(
                text, dependency, written[1] if written else version
            )
    for package, text in texts.items():
        (root / _manifest_path(package)).write_text(text)


def _unwritable(package: str, form: str) -> SystemExit:
    return SystemExit(
        f"infer_versions: {_manifest_path(package)} has no line --apply can write; "
        f"it needs {form}. Nothing was written."
    )


def _rev_exists(rev: str) -> bool:
    return (
        subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
            check=False,
            capture_output=True,
        ).returncode
        == 0
    )


def _history_error(detail: str) -> SystemExit:
    return SystemExit(
        f"infer_versions: {detail}; reading release tags needs the history back to "
        "them (fetch it, or check out with fetch-depth: 0)"
    )


def _is_shallow() -> bool:
    return _git("rev-parse", "--is-shallow-repository").strip() == "true"


def _shallow_commits() -> set[str]:
    path = Path(_git("rev-parse", "--git-path", "shallow").strip())
    return set(path.read_text().split()) if path.exists() else set()


def _fetch(options: list[str], refspecs: list[str]) -> bool:
    """Fetch `refspecs` from `origin`; False when the remote or a ref is unavailable."""
    return (
        subprocess.run(
            ["git", "fetch", "--quiet", *options, "origin", *refspecs],
            check=False,
            capture_output=True,
        ).returncode
        == 0
    )


_FIRST_DEEPENING = 32


def _deepen_until(ref: str, ready: Callable[[], bool], what: str) -> None:
    """Fetch history from `origin` until `ready()` holds or the clone is complete.

    A complete clone returns at once, so every shallow-clone path is a no-op
    elsewhere. Each round fetches `ref` deeper than the last, quadrupling the
    step. A shallow clone that cannot be deepened (no `origin`, a ref `origin`
    lacks, no new commits) exits with an error: reading its truncated history
    would report no release tag where one may exist.

    Parameters
    ----------
    ref : str
        The ref whose history is deepened.
    ready : Callable[[], bool]
        True once the history the caller reads is present.
    what : str
        What the caller needs, for the error message.
    """
    depth = _FIRST_DEEPENING
    while _is_shallow() and not ready():
        before = _shallow_commits()
        if (
            not _fetch([f"--deepen={depth}", "--tags"], [_commit_id(ref)])
            or before == _shallow_commits()
        ):
            raise _history_error(f"this is a shallow clone and {what} is not in it")
        depth *= 4


def _version_of(text: str) -> str | None:
    return m[1] if (m := _PROJECT_VERSION.search(text)) else None


def _describe(package: str, ref: str) -> str | None:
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


def _last_tag(package: str, ref: str) -> str | None:
    """The package's latest release tag reachable from `ref`; None when it has none.

    A shallow clone is deepened until a tag is reachable or the history is
    complete, since a package with no reachable tag reads as unreleased.
    """
    _deepen_until(
        ref,
        lambda: _describe(package, ref) is not None,
        f"{package}'s last release tag",
    )
    return _describe(package, ref)


def _declared_dependencies(package: str, ref: str) -> list[str]:
    """Return the distribution names in `package`'s `project.dependencies`."""
    result = subprocess.run(
        ["git", "show", f"{ref}:{_manifest_path(package)}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return []
    requirements = tomllib.loads(result.stdout)["project"].get("dependencies", [])
    return [m.group() for r in requirements if (m := _REQUIREMENT_NAME.match(r))]


def _cascade(rows: list[PackageVersion], ref: str, worktree: Path | None) -> None:
    """Settle each row's bump, version and floors, dependencies first, in place.

    A package takes the largest bump among its dependencies, its fragments and
    the version it is left at, so a bump reaches every transitive dependent. A
    dependent's floors are its bumped dependencies declared in its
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
        row.bump = _largest(row.bump, *(d.bump for d in bumped))
        row.floors = [
            f"{d.package}>={d.version}"
            for d in bumped
            if d.package in declared[package] and d.version
        ]
        released = _released_version(row)
        if released and row.bump:
            row.version = apply_bump(released, row.bump)
        row.inferred_version = row.version
        if released:
            _take_hand_raised_version(row, released, ref, worktree)


def _released_version(row: PackageVersion) -> str | None:
    return row.last_tag.removeprefix(f"{row.package}-v") if row.last_tag else None


def _manifest_path(package: str) -> str:
    return f"packages/{package}/pyproject.toml"


def _written_version(package: str, ref: str, worktree: Path | None) -> str | None:
    """The version in the package's `pyproject.toml`: in `worktree`, else at `ref`."""
    path = _manifest_path(package)
    if worktree:
        manifest = worktree / path
        return _version_of(manifest.read_text()) if manifest.exists() else None
    result = subprocess.run(
        ["git", "show", f"{ref}:{path}"], check=False, capture_output=True, text=True
    )
    return _version_of(result.stdout) if result.returncode == 0 else None


def _take_hand_raised_version(
    row: PackageVersion, released: str, ref: str, worktree: Path | None
) -> None:
    """Take a version raised by hand past the inferred one, and its bump, in place.

    `--apply` never lowers a version, so such a version is the one it leaves.
    """
    written = _written_version(row.package, ref, worktree)
    if written and _version_key(written) > _version_key(row.version or released):
        row.version = written
    if row.version:
        row.bump = _largest(row.bump, _bump_between(released, row.version))


def collect(ref: str, worktree: Path | None = None) -> list[PackageVersion]:
    """Build the version table for every package at `ref`.

    Parameters
    ----------
    ref : str
        Any git revision.
    worktree : Path | None
        Root of a checkout of `ref` that `--apply` writes into. When given, a
        version raised by hand is read from it, committed or not.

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
        fragments = _collect_fragments(f"packages/{package}/changelog.d/", paths)
        tag = _last_tag(package, ref)
        bump = infer_bump(list(fragments))
        rows.append(PackageVersion(package, tag, bump, None, fragments))
    _cascade(rows, ref, worktree)
    return rows


HAND_FOOTNOTE = (
    "[^hand]: Set by hand on this branch. `--apply` keeps a version raised by hand,"
    " and `Bump` and the dependents' bumps are then at least the step to it."
)


def _version_cell(row: PackageVersion) -> str:
    """Return `<released> → <next>`, the released version alone, or `-` untagged."""
    released = _released_version(row)
    mark = "[^hand]" if row.version and row.set_by_hand else ""
    if released and row.version and row.version != released:
        return f"{released} → {row.version}{mark}"
    return (released or row.version or "-") + mark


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


def render(rows: list[PackageVersion]) -> str:
    """Render the rows as a Markdown table.

    Parameters
    ----------
    rows : list[PackageVersion]
        Rows from `collect`.

    Returns
    -------
    str
        The table, ending in a newline, and the `[^hand]` footnote when a row
        needs it. The floors are not listed: `--apply` writes them, and its diff
        shows each one. The `Version` column reads `2.0.0 → 2.0.1`, or the
        released version alone when it does not change; `Changes` lists each
        fragment's issue or PR number by type, which GitHub links.
    """
    lines = [
        "| Package | Bump | Version | Changes |",
        "|---|---|---|---|",
    ]
    for row in rows:
        cells = [
            f"`{row.package}`",
            row.bump or "-",
            _version_cell(row),
            _changes_cell(row) or "-",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    if any(row.version and row.set_by_hand for row in rows):
        lines += ["", HAND_FOOTNOTE]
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
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write the versions and floors into the working tree's pyproject.toml files",
    )
    args = parser.parse_args(argv)
    if not _rev_exists(args.ref):
        raise SystemExit(f"infer_versions: --ref {args.ref} is not a commit")
    if args.apply and _commit_id(args.ref) != _commit_id("HEAD"):
        raise SystemExit(
            f"infer_versions: --apply writes into this checkout, so --ref {args.ref} "
            "must be the commit HEAD is; check it out, or drop --ref"
        )
    root = Path(_git("rev-parse", "--show-toplevel").strip()) if args.apply else None
    rows = collect(args.ref, root)
    sys.stdout.write(render(rows))
    if root:
        write_versions(rows, root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
