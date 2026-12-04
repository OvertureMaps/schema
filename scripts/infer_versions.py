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
version and each floor the cascade raises. A floor is set to the dependency's
version as written, so a dependency raised by hand past the table's version also
sets its dependents' floors. Run `uv lock` afterward.

Which version and floor lines `--apply` may lower or must leave alone follows from
who last set them. It reads the branch's first-parent history since the merge-base
with the base ref (`--base`; else `origin/$GITHUB_BASE_REF`; else whichever of
`origin/main` and `origin/vnext` has the fewest commits the branch lacks,
`origin/main` on a tie). A commit whose trailer block has `Versions-Inferred-By:
scripts/infer_versions.py` is automated; whoever commits `--apply` output adds that
trailer (`docs/versioning.md`, "Cut a release"). The hand value of a line is what the
last commit without it left there, else what the merge-base has. A commit without the
trailer that restores the last automated value hands the line back to the automation.

- A line an automated commit set last is derived again: it goes back to the hand
  value and is raised from there, so it comes down when its fragment is reverted or
  reclassified, and never below the hand value.
- A line a commit without the trailer lowered after an automated commit set it is a
  hand override, a removed floor included: `--apply` does not write it, even when a
  later fragment calls for more, and the table's `Overrides` column names it. The
  step from the last release to a kept version is the package's bump, and its
  dependents take that bump and a floor on it. A package kept at its released
  version is not released: its dependents take nothing from it and its own floors
  are not raised.
- Any other line, one raised by hand included, is only ever raised. With no trailer
  in the history (a first or local run) that is every line.

Release tags are read from the history of `--ref`. `--apply` exits with an error,
before writing any file, on a line it has to write and cannot match: a floor removed
without an automated commit before it, or written in another form, such as with
spaces around `>=`. The base chosen is printed to stderr. The history between the base and the branch must be readable. A
shallow clone is completed from `origin`: the base branch is fetched if absent, then
history is deepened until the merge-base is reachable and no commit in the range is
cut off. A shallow clone that cannot be (no `origin`, a branch it does not have, no
base ref to infer) exits with an error, because truncated history reads as no
overrides. So does a complete clone with a missing base ref, and so does running in
GitHub Actions with no base ref to infer.

A version raised by hand past the inferred one is the package's version, and the
step to it from the last tag is the package's bump when that is the larger. Under
`--apply` it is read from the working tree, so it counts before it is committed.
Commit it apart from the `--apply` output.

A bump cascades to every dependent, transitively (OvertureMaps/schema-wg#441): a
package that depends on a bumped package takes a bump of at least the same size, and
raises its floor on it; `--apply` writes those floors. Dependencies come from each
package's `project.dependencies`, plus the edges in `UNDECLARED_DEPENDENCIES`. A floor
raised for any other reason is not inferred; reconcile it by hand
(`docs/versioning.md`, "Workspace dependency floors").
"""

from __future__ import annotations

import argparse
import os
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

# Trailer on a commit that holds `--apply` output; see the module docstring.
AUTOMATED_TRAILER = ("Versions-Inferred-By", "scripts/infer_versions.py")
_BASE_CANDIDATES = ("origin/main", "origin/vnext")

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
        The version `--apply` leaves: the inferred one, a higher one set by hand,
        or the one a hand edit kept; None when there is nothing to release.
    fragments : dict[str, list[str]]
        Fragment names grouped by towncrier type.
    floors : list[str]
        Floors this package raises on its bumped, declared dependencies, as
        `<dependency>>=<version>`.
    version_override : bool
        Whether the branch reset the version line by hand after an automated
        commit set it.
    floor_overrides : list[str]
        Dependencies whose floor line the branch reset by hand likewise.
    rewinds : dict[str, tuple[str, str]]
        Lines an automated commit set last, keyed `version` or by dependency,
        as `(automated value, hand value)`; `--apply` derives them again from
        the hand value.
    inferred_version : str | None
        The version the fragments and the cascade imply, before any hand edit.
    """

    package: str
    last_tag: str | None
    bump: str | None
    version: str | None
    fragments: dict[str, list[str]] = field(default_factory=dict)
    floors: list[str] = field(default_factory=list)
    version_override: bool = False
    floor_overrides: list[str] = field(default_factory=list)
    rewinds: dict[str, tuple[str, str]] = field(default_factory=dict)
    inferred_version: str | None = None

    @property
    def set_by_hand(self) -> bool:
        """Whether `version` differs from the inferred version."""
        return self.version != self.inferred_version

    @property
    def overrides(self) -> list[str]:
        """The lines a hand edit overrides, for the table's `Overrides` column.

        A version kept below the inferred one names the inferred one.
        """
        version = "version"
        if (
            self.version
            and self.inferred_version
            and _version_key(self.inferred_version) > _version_key(self.version)
        ):
            version = f"version (inferred {self.inferred_version})"
        return [
            *([version] if self.version_override else []),
            *(f"{d} floor" for d in self.floor_overrides),
        ]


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


def _set_version(text: str, version: str) -> str:
    match = _PROJECT_VERSION.search(text)
    if match is None:
        return text
    return text[: match.start(1)] + version + text[match.end(1) :]


def _raise_version(text: str, version: str) -> str:
    current = _version_of(text)
    if current is None or _version_key(current) >= _version_key(version):
        return text
    return _set_version(text, version)


def _floor_pattern(dependency: str) -> re.Pattern[str]:
    # `>=` right after the quoted name, so `overture-schema` never matches
    # `overture-schema-cli`.
    return re.compile(rf'"{re.escape(dependency)}>=(\d+\.\d+\.\d+)(?=[",])')


def _raise_floor(text: str, dependency: str, version: str) -> str:
    """Raise every floor on `dependency` below `version` to it."""

    def raise_one(match: re.Match[str]) -> str:
        return f'"{dependency}>={max(match.group(1), version, key=_version_key)}'

    return _floor_pattern(dependency).sub(raise_one, text)


def _set_floors(text: str, dependency: str, floors: str) -> str:
    """Set each floor on `dependency`, in order, from the comma-joined `floors`."""
    values = floors.split(",")
    pattern = _floor_pattern(dependency)
    if len(pattern.findall(text)) != len(values):
        return text
    remaining = iter(values)
    return pattern.sub(lambda _: f'"{dependency}>={next(remaining)}', text)


def _rewind(text: str, rewinds: dict[str, tuple[str, str]]) -> str:
    """Return each line an automated commit set to its hand value.

    A line that no longer has the automated value was edited since, so it is
    left as it is.
    """
    for line, (automated, hand) in rewinds.items():
        if line == "version":
            if _version_of(text) == automated:
                text = _set_version(text, hand)
        elif _floors_of(line)(text) == automated:
            text = _set_floors(text, line, hand)
    return text


def write_versions(rows: list[PackageVersion], root: Path) -> None:
    """Write each row's version and floors into its `pyproject.toml`.

    Lines an automated commit set last go back to their hand values first.
    Versions are then raised, and each floor is raised to the dependency's version
    as written, so a dependency raised by hand past the table's version sets the
    floor. A version or floor the row marks as a hand override is not written. A
    line to write that is not there in the form the write matches is an error,
    raised before any file is written.

    Parameters
    ----------
    rows : list[PackageVersion]
        Rows from `collect`.
    root : Path
        Repository root holding `packages/`.
    """
    texts: dict[str, str] = {}
    rewinds = {row.package: row.rewinds for row in rows}

    def read(package: str) -> str:
        if package not in texts:
            text = (root / _manifest_path(package)).read_text()
            texts[package] = _rewind(text, rewinds.get(package, {}))
        return texts[package]

    for row in rows:
        if row.rewinds:
            read(row.package)
        if row.version and not row.version_override:
            text = read(row.package)
            if not _PROJECT_VERSION.search(text):
                raise _unwritable(row.package, 'version = "<x.y.z>"')
            texts[row.package] = _raise_version(text, row.version)
    for row in rows:
        for floor in row.floors:
            dependency, version = floor.split(">=")
            if dependency in row.floor_overrides:
                continue
            text = read(row.package)
            if not _floor_pattern(dependency).search(text):
                raise _unwritable(row.package, f'"{dependency}>=<x.y.z>"')
            written = _version_of(read(dependency))
            texts[row.package] = _raise_floor(text, dependency, written or version)
    for package, text in texts.items():
        (root / _manifest_path(package)).write_text(text)


def _unwritable(package: str, form: str) -> SystemExit:
    return SystemExit(
        f"infer_versions: {_manifest_path(package)} has no line --apply can write; "
        f"it needs {form}. Nothing was written."
    )


def infer_base(ref: str) -> str | None:
    """Choose the base ref the branch's override history is read against.

    Parameters
    ----------
    ref : str
        The ref whose history is read.

    Returns
    -------
    str | None
        `origin/$GITHUB_BASE_REF` when that is set; else the nearer of
        `origin/main` and `origin/vnext` (fewest commits `ref` has that it
        lacks; `origin/main` on a tie); None when neither exists.
    """
    base_ref = os.environ.get("GITHUB_BASE_REF")
    candidates = [f"origin/{base_ref}"] if base_ref else []
    candidates += _BASE_CANDIDATES
    if _is_shallow():
        for candidate in candidates:
            _ensure_ref(candidate)
    existing = [c for c in candidates if _rev_exists(c)]
    if base_ref:
        return candidates[0]
    for candidate in existing:
        _deepen_until_connected(candidate, ref)
    ahead = {c: int(_git("rev-list", "--count", f"{c}..{ref}")) for c in existing}
    return min(ahead, key=ahead.__getitem__, default=None)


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
        f"infer_versions: {detail}; the override history needs the base ref and "
        "the history between it and the branch (fetch it, or check out with "
        "fetch-depth: 0)"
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


def _ensure_ref(rev: str) -> None:
    """Fetch `origin/<branch>` when `rev` names it and it is absent.

    A shallow clone gets one commit; `_deepen_until_connected` adds history. A
    failed fetch leaves the ref absent, which callers report.
    """
    branch = rev.removeprefix("origin/")
    if rev != branch and not _rev_exists(rev):
        _fetch(
            ["--depth=1"] if _is_shallow() else [],
            [f"+refs/heads/{branch}:refs/remotes/{rev}"],
        )


_FIRST_DEEPENING = 32


def _deepen_until(
    ref: str, ready: Callable[[], bool], what: str, base: str | None = None
) -> None:
    """Fetch history from `origin` until `ready()` holds or the clone is complete.

    A complete clone returns at once, so every shallow-clone path is a no-op
    elsewhere. Each round fetches `ref` and `base`'s branch deeper than the
    last, quadrupling the step. A shallow clone that cannot be deepened (no
    `origin`, a ref `origin` lacks, no new commits) exits with an error: reading
    its truncated history would report no overrides, or no release tag, where
    one may exist.

    Parameters
    ----------
    ref : str
        The ref whose history is deepened.
    ready : Callable[[], bool]
        True once the history the caller reads is present.
    what : str
        What the caller needs, for the error message.
    base : str | None
        A second ref to deepen, when it is `origin/<branch>`.
    """
    depth = _FIRST_DEEPENING
    while _is_shallow() and not ready():
        wants = [_commit_id(ref)]
        if base and base.startswith("origin/"):
            branch = base.removeprefix("origin/")
            wants.append(f"+refs/heads/{branch}:refs/remotes/{base}")
        before = _shallow_commits()
        if (
            not _fetch([f"--deepen={depth}", "--tags"], wants)
            or before == _shallow_commits()
        ):
            raise _history_error(f"this is a shallow clone and {what} is not in it")
        depth *= 4


def _merge_base(base: str, ref: str) -> str | None:
    merged = subprocess.run(
        ["git", "merge-base", base, ref],
        check=False,
        capture_output=True,
        text=True,
    )
    return merged.stdout.strip() if merged.returncode == 0 else None


def _range_is_readable(base: str, ref: str) -> bool:
    """True when `base` and `ref` have a reachable merge-base and no commit
    between them is a shallow boundary (its cut-off parent reads as a commit
    that changed everything)."""
    start = _merge_base(base, ref)
    if start is None:
        return False
    return not _shallow_commits() & set(_git("rev-list", f"{start}..{ref}").split())


def _deepen_until_connected(base: str, ref: str) -> str | None:
    """Return the merge-base of `base` and `ref` once `base..ref` is readable.

    None when the two share no history.
    """
    _deepen_until(
        ref,
        lambda: _range_is_readable(base, ref),
        f"the history between {base} and {ref}",
        base,
    )
    return _merge_base(base, ref)


def _is_lowered(value: str | None, automated: str | None) -> bool:
    """Whether a version or comma-joined floors fell below the automated value.

    False when either is unreadable; a floor removed ("") counts as lower.
    """
    if value is None or automated is None:
        return False
    new = [_version_key(v) for v in value.split(",") if v]
    old = [_version_key(v) for v in automated.split(",") if v]
    return len(new) < len(old) or any(n < o for n, o in zip(new, old, strict=False))


@dataclass(frozen=True)
class LineHistory:
    """Who last set one version or floor line on a branch.

    Attributes
    ----------
    value : str | None
        The line's value at the ref.
    hand : str | None
        The value the last commit without the trailer left, else the merge-base's.
    automated : bool
        Whether an automated commit set the line last.
    overridden : bool
        Whether a hand edit lowered it after an automated commit set it.
    """

    value: str | None
    hand: str | None
    automated: bool
    overridden: bool


class BranchHistory:
    """The first-parent commits on a ref since its merge-base with a base ref.

    `start` is the merge-base commit; `automated` is the set of commits in
    `start..ref` whose trailer block has `AUTOMATED_TRAILER`. A shallow clone is
    deepened from `origin` until the range is readable.

    Parameters
    ----------
    base : str
        The base ref (`main` or `vnext`).
    ref : str
        The branch ref.
    """

    def __init__(self, base: str, ref: str) -> None:
        _ensure_ref(base)
        if not _rev_exists(base):
            raise _history_error(f"base ref {base} does not exist")
        start = _deepen_until_connected(base, ref)
        if start is None:
            raise _history_error(f"{base} and {ref} have no merge-base")
        self.ref = ref
        self.start = start
        key, value = AUTOMATED_TRAILER
        log = _git(
            "log",
            f"--format=%x01%H%x02%(trailers:key={key},valueonly,separator=%x03)",
            f"{self.start}..{ref}",
        )
        self.automated = {
            entry.split("\x02")[0]
            for entry in log.split("\x01")[1:]
            if value in entry.split("\x02")[1].strip().split("\x03")
        }

    def line(self, path: str, value_of: Callable[[str], str | None]) -> LineHistory:
        """Read who last set a line.

        Each commit is compared with its own first parent, so a merged side
        branch that never touched the line does not read as a reset.

        Parameters
        ----------
        path : str
            Repository path of the file holding the line.
        value_of : Callable[[str], str | None]
            Reads the line's value from the file's text; None when the line
            is absent or no longer matches the write's pattern.

        Returns
        -------
        LineHistory
            The line's value at the ref, its hand value, and whether an
            automated commit set it last or a hand edit overrides one.
        """
        commits = _git(
            "log",
            "--reverse",
            "--first-parent",
            "--format=%H",
            f"{self.start}..{self.ref}",
            "--",
            path,
        ).split()
        hand = value = before_automated = self._value(self.start, path, value_of)
        automated_value = None
        automated = overridden = False
        for commit in commits:
            value = self._value(commit, path, value_of)
            if value == self._value(f"{commit}^", path, value_of):
                continue
            automated = commit in self.automated
            if automated:
                automated_value, before_automated = value, hand
                overridden = False
            elif automated_value is not None and value == automated_value:
                # The automated value restored: the line is the automation's again.
                automated, overridden, hand = True, False, before_automated
            else:
                hand = value
                overridden = _is_lowered(value, automated_value)
        return LineHistory(value, hand, automated, overridden)

    @staticmethod
    def _value(
        commit: str, path: str, value_of: Callable[[str], str | None]
    ) -> str | None:
        shown = subprocess.run(
            ["git", "show", f"{commit}:{path}"],
            check=False,
            capture_output=True,
            text=True,
        )
        return value_of(shown.stdout) if shown.returncode == 0 else None


def _version_of(text: str) -> str | None:
    return m[1] if (m := _PROJECT_VERSION.search(text)) else None


def _floors_of(dependency: str) -> Callable[[str], str | None]:
    """Read every floor on `dependency`, the occurrences the write rewrites.

    The reader gives "" for a requirement with no lower bound, which is a floor
    removed, and None when it finds neither form.
    """
    floors = _floor_pattern(dependency)
    unbounded = re.compile(
        rf'"{re.escape(dependency)}(?![A-Za-z0-9._-])[^"<>=]*(<[^">]*)?"'
    )

    def read(text: str) -> str | None:
        if found := floors.findall(text):
            return ",".join(found)
        return "" if unbounded.search(text) else None

    return read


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


def _cascade(
    rows: list[PackageVersion],
    ref: str,
    history: BranchHistory | None,
    worktree: Path | None,
) -> None:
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
        if history:
            _read_history(row, declared[package], history)
        if released:
            _take_hand_raised_version(row, released, ref, worktree)
            if row.version_override and row.version:
                # The kept version is what ships, so the step to it is the bump.
                row.bump = _bump_between(released, row.version)
                if row.bump is None:
                    # Not released, so its manifest takes no new floors.
                    row.floors = []


def _released_version(row: PackageVersion) -> str | None:
    return row.last_tag.removeprefix(f"{row.package}-v") if row.last_tag else None


def _manifest_path(package: str) -> str:
    return f"packages/{package}/pyproject.toml"


def _read_history(
    row: PackageVersion, dependencies: list[str], history: BranchHistory
) -> None:
    """Set the row's override and rewind fields from the branch history, in place.

    An overridden version replaces the row's version with the kept one.
    """
    path = _manifest_path(row.package)
    version = history.line(path, _version_of)
    if version.automated and version.value and version.hand:
        row.rewinds["version"] = (version.value, version.hand)
    elif version.overridden and row.version:
        row.version_override, row.version = True, version.value
    floored = {floor.split(">=")[0] for floor in row.floors}
    for dependency in dependencies:
        floor = history.line(path, _floors_of(dependency))
        if floor.automated and floor.value and floor.hand:
            row.rewinds[dependency] = (floor.value, floor.hand)
        elif floor.overridden and dependency in floored:
            row.floor_overrides.append(dependency)


def _written_version(
    row: PackageVersion, ref: str, worktree: Path | None
) -> str | None:
    """The version in the package's `pyproject.toml`, automated writes undone.

    Read from `worktree`, else at `ref`; a version an automated commit set last
    reads as its hand value.
    """
    path = _manifest_path(row.package)
    if worktree:
        manifest = worktree / path
        if not manifest.exists():
            return None
        text = manifest.read_text()
    else:
        result = subprocess.run(
            ["git", "show", f"{ref}:{path}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return None
        text = result.stdout
    return _version_of(_rewind(text, row.rewinds))


def _take_hand_raised_version(
    row: PackageVersion, released: str, ref: str, worktree: Path | None
) -> None:
    """Take a version raised by hand past the inferred one, and its bump, in place.

    `--apply` does not lower such a version, so it is the one it leaves.
    """
    written = _written_version(row, ref, worktree)
    if written and _version_key(written) > _version_key(row.version or released):
        row.version = written
    if row.version:
        row.bump = _largest(row.bump, _bump_between(released, row.version))


def collect(
    ref: str, base: str | None = None, worktree: Path | None = None
) -> list[PackageVersion]:
    """Build the version table for every package at `ref`.

    Parameters
    ----------
    ref : str
        Any git revision.
    base : str | None
        Base ref (`main` or `vnext`). When given, the branch history since it
        marks each row's hand overrides and the lines to derive again.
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
    _cascade(rows, ref, BranchHistory(base, ref) if base else None, worktree)
    return rows


HAND_FOOTNOTE = (
    "[^hand]: Set by hand on this branch. `--apply` keeps a version raised by hand,"
    " and `Bump` and the dependents' bumps are then at least the step to it. A"
    " version a hand edit reset (named in `Overrides`) is left alone, and `Bump`"
    " is the step to it."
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
        fragment's issue or PR number by type, which GitHub links. An `Overrides`
        column names the lines a hand edit overrides, and appears when any row has
        one.
    """
    overrides = any(row.overrides for row in rows)
    lines = [
        "| Package | Bump | Version | Changes |"
        + (" Overrides |" if overrides else ""),
        "|---|---|---|---|" + ("---|" if overrides else ""),
    ]
    for row in rows:
        cells = [
            f"`{row.package}`",
            row.bump or "-",
            _version_cell(row),
            _changes_cell(row) or "-",
        ]
        if overrides:
            cells.append(", ".join(row.overrides) or "-")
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
        "--base",
        help="base ref (main or vnext) whose merge-base starts the override "
        "history; default: inferred",
    )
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
    base = args.base or infer_base(args.ref)
    if base is None and (os.environ.get("GITHUB_ACTIONS") or _is_shallow()):
        raise _history_error("no base ref (origin/main, origin/vnext) to read")
    sys.stderr.write(
        f"base: {base} ({'given' if args.base else 'inferred'})\n"
        if base
        else "base: none; no override history read\n"
    )
    root = Path(_git("rev-parse", "--show-toplevel").strip()) if args.apply else None
    rows = collect(args.ref, base, root)
    sys.stdout.write(render(rows))
    if root:
        write_versions(rows, root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
