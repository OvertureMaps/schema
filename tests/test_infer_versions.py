"""`scripts/infer_versions.py` infers each package's next version from changelog fragments.

The script runs outside any package, so it is loaded by path.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "infer_versions.py"
_spec = importlib.util.spec_from_file_location("infer_versions", _SCRIPT)
assert _spec is not None and _spec.loader is not None
iv: Any = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = iv  # @dataclass resolves its module through sys.modules
_spec.loader.exec_module(iv)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param(
            "packages/p/changelog.d/12.bugfix.md", ("12", "bugfix"), id="issue"
        ),
        pytest.param("+orphan.misc.md", ("+orphan", "misc"), id="orphan"),
        pytest.param("packages/p/changelog.d/README.md", None, id="readme"),
        pytest.param("packages/p/changelog.d/12.chore.md", None, id="unknown-type"),
        pytest.param("packages/p/changelog.d/12.misc.txt", None, id="not-markdown"),
    ],
)
def test_parse_fragment(path: str, expected: tuple[str, str] | None) -> None:
    assert iv.parse_fragment(path) == expected


@pytest.mark.parametrize(
    ("types", "expected"),
    [
        pytest.param([], None, id="none"),
        pytest.param(["misc", "docs"], "patch", id="patch"),
        pytest.param(["misc", "feature", "bugfix"], "minor", id="minor"),
        pytest.param(["feature", "breaking", "misc"], "major", id="major"),
    ],
)
def test_infer_bump(types: list[str], expected: str | None) -> None:
    assert iv.infer_bump(types) == expected


@pytest.mark.parametrize(
    ("version", "bump", "expected"),
    [
        ("2.0.0", "patch", "2.0.1"),
        ("2.0.9", "minor", "2.1.0"),
        ("2.3.4", "major", "3.0.0"),
    ],
)
def test_apply_bump(version: str, bump: str, expected: str) -> None:
    assert iv.apply_bump(version, bump) == expected


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture(autouse=True)
def _isolate_git(monkeypatch: pytest.MonkeyPatch) -> None:
    # Under a pre-commit hook git exports GIT_INDEX_FILE (and GIT_DIR): left in
    # place, `git add -A` in a test repo would rewrite the real repository's index.
    for var in [v for v in os.environ if v.startswith("GIT_")]:
        monkeypatch.delenv(var)
    # A developer's hooks, signing or templates must not shape the test repos.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


# The workspace's shape: system <- common <- themes, cli <- umbrella, and
# pyspark depending on the umbrella without declaring it.
_WORKSPACE = {
    "overture-schema-system": [],
    "overture-schema-common": ["overture-schema-system"],
    "overture-schema-theme-base": ["overture-schema-common", "overture-schema-system"],
    "overture-schema-cli": ["overture-schema-common", "overture-schema-system"],
    "overture-schema": ["overture-schema-theme-base", "overture-schema-cli"],
    "overture-schema-pyspark": ["overture-schema-system"],
}

Workspace = Callable[..., Path]


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    """Build a repo with every package tagged at 2.0.0, then commit fragments.

    The returned function takes `fragments`, the fragment types keyed by
    `<package>/changelog.d/<name>.<type>.md` under `packages/`, and optionally
    `dependencies`: each package and the workspace packages its
    `pyproject.toml` declares, each at floor `>=2.0.0` (default `_WORKSPACE`).
    """

    def build(
        fragments: list[str], dependencies: dict[str, list[str]] = _WORKSPACE
    ) -> Path:
        _git(tmp_path, "init", "-q")
        for name, deps in dependencies.items():
            d = tmp_path / "packages" / name / "changelog.d"
            d.mkdir(parents=True)
            (d / "README.md").write_text("readme\n")
            requirements = "".join(f'    "{dep}>=2.0.0",\n' for dep in deps)
            (tmp_path / "packages" / name / "pyproject.toml").write_text(
                f'[project]\nname = "{name}"\nversion = "2.0.0"\n'
                f"dependencies = [\n{requirements}]\n"
            )
        _commit(tmp_path, "release")
        for name in dependencies:
            _git(tmp_path, "tag", f"{name}-v2.0.0")
        for rel in fragments:
            (tmp_path / "packages" / rel).write_text("x\n")
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", "changes", "--allow-empty")
        monkeypatch.chdir(tmp_path)
        return tmp_path

    return build


def _commit(root: Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


def _collect(ref: str = "HEAD") -> dict[str, Any]:
    return {r.package: r for r in iv.collect(ref)}


_INDEPENDENT: dict[str, list[str]] = {"alpha": [], "beta": [], "gamma": []}


def test_collect_infers_the_largest_bump_per_package(workspace: Workspace) -> None:
    workspace(
        [
            "alpha/changelog.d/1.misc.md",
            "alpha/changelog.d/2.feature.md",
            "beta/changelog.d/3.breaking.md",
        ],
        _INDEPENDENT,
    )
    assert {p: (r.bump, r.version) for p, r in _collect().items()} == {
        "alpha": ("minor", "2.1.0"),
        "beta": ("major", "3.0.0"),
        "gamma": (None, None),
    }


def test_collect_reads_the_ref_not_the_working_tree(workspace: Workspace) -> None:
    """Fragments committed after `HEAD~1` do not exist there."""
    root = workspace(["alpha/changelog.d/1.misc.md"], _INDEPENDENT)
    assert {r.bump for r in _collect("HEAD~1").values()} == {None}
    (root / "packages/gamma/changelog.d/9.bugfix.md").write_text("x\n")
    assert _collect()["gamma"].bump is None


def test_a_package_without_a_manifest_still_gets_a_row(workspace: Workspace) -> None:
    root = workspace(["alpha/changelog.d/1.misc.md"], _INDEPENDENT)
    (root / "packages/delta/changelog.d").mkdir(parents=True)
    (root / "packages/delta/changelog.d/2.bugfix.md").write_text("x\n")
    _commit(root, "add delta")
    rows = _collect()
    assert (rows["delta"].bump, rows["delta"].version) == ("patch", None)
    assert "Floors to raise" not in iv.render(list(rows.values()))


def test_render_lists_every_package(workspace: Workspace) -> None:
    workspace(
        [
            f"overture-schema-theme-base/changelog.d/{name}"
            for name in ("1.misc.md", "12.bugfix.md", "3.bugfix.md", "+tidy.misc.md")
        ]
    )
    table = iv.render(iv.collect("HEAD"))
    assert "| Package | Bump | Version | Changes |" in table
    # Types largest bump first, numbers in numeric order, each linked by GitHub.
    assert (
        "| `overture-schema-theme-base` | patch | 2.0.0 → 2.0.1"
        " | Bugfix: #3, #12. Misc: #1, +tidy. |" in table
    )
    assert "| `overture-schema-system` | - | 2.0.0 | - |" in table
    # Floors are written by `--apply`, where its diff shows them; the table omits them.
    assert ">=" not in table


def test_a_bumped_dependency_cascades_to_every_dependent(workspace: Workspace) -> None:
    workspace(["overture-schema-common/changelog.d/1.feature.md"])
    rows = _collect()
    assert {p: (r.bump, r.version) for p, r in rows.items()} == {
        "overture-schema-system": (None, None),
        "overture-schema-common": ("minor", "2.1.0"),
        "overture-schema-theme-base": ("minor", "2.1.0"),
        "overture-schema-cli": ("minor", "2.1.0"),
        "overture-schema": ("minor", "2.1.0"),
        "overture-schema-pyspark": ("minor", "2.1.0"),
    }
    assert rows["overture-schema-theme-base"].floors == [
        "overture-schema-common>=2.1.0"
    ]
    assert rows["overture-schema"].floors == [
        "overture-schema-cli>=2.1.0",
        "overture-schema-theme-base>=2.1.0",
    ]
    # pyspark's edge to the umbrella is undeclared, so it raises no floor.
    assert rows["overture-schema-pyspark"].floors == []


def test_a_bump_cascades_transitively_and_the_highest_class_wins(
    workspace: Workspace,
) -> None:
    workspace(
        [
            "overture-schema-system/changelog.d/1.breaking.md",
            "overture-schema-theme-base/changelog.d/2.misc.md",
        ]
    )
    rows = _collect()
    assert {r.version for r in rows.values()} == {"3.0.0"}
    # Every declared dependency's new version is a floor, direct or not.
    assert rows["overture-schema-theme-base"].floors == [
        "overture-schema-common>=3.0.0",
        "overture-schema-system>=3.0.0",
    ]


def test_a_dependent_keeps_a_larger_bump_of_its_own(workspace: Workspace) -> None:
    workspace(
        [
            "overture-schema-common/changelog.d/1.misc.md",
            "overture-schema-cli/changelog.d/2.feature.md",
        ]
    )
    rows = _collect()
    assert rows["overture-schema-cli"].bump == "minor"
    assert rows["overture-schema-theme-base"].bump == "patch"
    assert rows["overture-schema"].bump == "minor"


def test_a_dependency_that_is_not_bumped_leaves_its_dependents_alone(
    workspace: Workspace,
) -> None:
    workspace(["overture-schema-pyspark/changelog.d/1.bugfix.md"])
    assert {p for p, r in _collect().items() if r.bump} == {"overture-schema-pyspark"}


def test_the_table_passes_the_major_cascade_check(workspace: Workspace) -> None:
    """Applying the table's versions and floors satisfies the CI major-cascade gate."""
    workspace(["overture-schema-system/changelog.d/1.breaking.md"])
    rows = _collect()

    def manifests(*, after: bool) -> dict[str, dict[str, Any]]:
        result = {}
        for package, deps in _WORKSPACE.items():
            row = rows[package]
            floors = {f.split(">=")[0]: f for f in row.floors} if after else {}
            result[package] = {
                "project": {
                    "name": package,
                    "version": row.version if after else row.last_tag.split("-v")[-1],
                    "dependencies": [floors.get(d, f"{d}>=2.0.0") for d in deps],
                }
            }
        return result

    spec = importlib.util.spec_from_file_location(
        "package_versions",
        _SCRIPT.parent.parent
        / ".github/actions/diff-package-versions/package_versions.py",
    )
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    assert gate.check_major_cascade(manifests(after=False), manifests(after=True)) == []
    # The gate is live: leaving the umbrella's version unbumped trips it.
    unbumped = manifests(after=True)
    unbumped["overture-schema"]["project"]["version"] = "2.0.0"
    assert gate.check_major_cascade(manifests(after=False), unbumped)


@pytest.fixture
def release(workspace: Workspace) -> Path:
    """A release branch off `base` with a `misc` fragment on `overture-schema-common`."""
    root = workspace(["overture-schema-common/changelog.d/1.misc.md"])
    _git(root, "branch", "base", "HEAD~1")
    _git(root, "checkout", "-q", "-b", "release")
    return root
