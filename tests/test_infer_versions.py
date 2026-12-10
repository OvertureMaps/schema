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


def _manifest(root: Path, package: str) -> str:
    return (root / "packages" / package / "pyproject.toml").read_text()


def _edit(root: Path, package: str, old: str, new: str) -> None:
    path = root / "packages" / package / "pyproject.toml"
    path.write_text(path.read_text().replace(old, new))


def _table_row(out: str, package: str) -> str:
    return next(line for line in out.splitlines() if line.startswith(f"| `{package}`"))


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
    assert "[^hand]" not in table


def test_a_version_raised_by_hand_is_the_version_shown(workspace: Workspace) -> None:
    """The table shows what `--apply` leaves, footnoted where it is not the inference."""
    root = workspace(["overture-schema-theme-base/changelog.d/1.misc.md"])
    _edit(root, _THEME, 'version = "2.0.0"', 'version = "3.0.0"')
    _commit(root, "build: take the theme to 3.0.0 by hand")
    rows = _collect()
    assert (rows[_THEME].bump, rows[_THEME].version) == ("major", "3.0.0")
    assert rows["overture-schema"].floors == [f"{_THEME}>=3.0.0"]
    table = iv.render(list(rows.values()))
    assert f"| `{_THEME}` | major | 2.0.0 → 3.0.0[^hand] |" in table
    assert "\n[^hand]: " in table
    # The dependent's version is the cascade's inference, so it has no footnote mark.
    assert "| `overture-schema` | major | 2.0.0 → 3.0.0 |" in table


@pytest.mark.parametrize(
    ("fragments", "raised", "bump", "dependent"),
    [
        pytest.param(["1.misc"], "3.0.0", "major", "3.0.0", id="to-major"),
        pytest.param(["1.misc"], "2.1.0", "minor", "2.1.0", id="to-minor"),
        pytest.param(["1.misc"], "2.0.5", "patch", "2.0.1", id="further-patch"),
        pytest.param([], "2.1.0", "minor", "2.1.0", id="no-fragments"),
        pytest.param(["1.breaking"], "2.1.0", "major", "3.0.0", id="below-inferred"),
    ],
)
def test_a_version_raised_by_hand_cascades_its_bump(
    workspace: Workspace,
    fragments: list[str],
    raised: str,
    bump: str,
    dependent: str,
) -> None:
    """Dependents take the class of the step from the last tag to the raised version."""
    common = "overture-schema-common"
    root = workspace([f"{common}/changelog.d/{name}.md" for name in fragments])
    _edit(root, common, 'version = "2.0.0"', f'version = "{raised}"')
    _commit(root, "build: raise common by hand")
    rows = _collect()
    assert rows[common].bump == bump
    assert (rows[_THEME].bump, rows[_THEME].version) == (bump, dependent)
    assert (rows["overture-schema-pyspark"].bump, rows["overture-schema"].bump) == (
        bump,
        bump,
    )


def test_a_dependent_keeps_its_own_class_above_a_hand_raised_dependency(
    workspace: Workspace,
) -> None:
    root = workspace(["overture-schema-theme-base/changelog.d/1.feature.md"])
    _edit(root, "overture-schema-common", 'version = "2.0.0"', 'version = "2.0.1"')
    _commit(root, "build: raise common by hand")
    rows = _collect()
    assert (rows[_THEME].bump, rows[_THEME].version) == ("minor", "2.1.0")
    assert rows["overture-schema-cli"].bump == "patch"


@pytest.mark.parametrize("name", ["758.feature.1.md", "12.chore.md", "13.misc.txt"])
def test_a_file_that_is_not_a_fragment_is_an_error(
    workspace: Workspace, name: str
) -> None:
    """Skipping it would leave its package without the bump it asks for."""
    workspace([f"alpha/changelog.d/{name}"], _INDEPENDENT)
    with pytest.raises(SystemExit, match=f"alpha/changelog.d/{name}"):
        iv.collect("HEAD")


def test_readme_and_dotfiles_are_not_fragments(workspace: Workspace) -> None:
    workspace(["alpha/changelog.d/.gitkeep"], _INDEPENDENT)
    assert {r.bump for r in _collect().values()} == {None}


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


def test_apply_writes_each_version_and_floor(workspace: Workspace) -> None:
    root = workspace(["overture-schema-common/changelog.d/1.feature.md"])
    assert 'version = "2.0.0"' in _manifest(root, "overture-schema-common")
    assert iv.main(["--apply"]) == 0
    base = _manifest(root, "overture-schema-theme-base")
    assert 'version = "2.1.0"' in base
    assert '"overture-schema-common>=2.1.0"' in base
    assert '"overture-schema-system>=2.0.0"' in base
    assert 'version = "2.0.0"' in _manifest(root, "overture-schema-system")


@pytest.mark.parametrize("argv", [[], ["--apply"]], ids=["print", "apply"])
def test_a_ref_that_is_not_a_commit_is_an_error(
    workspace: Workspace, argv: list[str]
) -> None:
    workspace([], _INDEPENDENT)
    with pytest.raises(SystemExit, match="--ref nope is not a commit"):
        iv.main(["--ref", "nope", *argv])


def test_apply_refuses_a_ref_other_than_head(workspace: Workspace) -> None:
    """Writing another commit's table into this checkout ignores what the checkout has."""
    root = workspace(["overture-schema-common/changelog.d/1.feature.md"])
    _git(root, "commit", "-q", "--allow-empty", "-m", "chore: a later commit")
    with pytest.raises(SystemExit, match="HEAD"):
        iv.main(["--apply", "--ref", "HEAD~1"])
    assert 'version = "2.0.0"' in _manifest(root, "overture-schema-common")


def test_apply_accepts_another_name_for_head(workspace: Workspace) -> None:
    root = workspace(["overture-schema-common/changelog.d/1.feature.md"])
    _git(root, "branch", "same")
    assert iv.main(["--apply", "--ref", "same"]) == 0
    assert 'version = "2.1.0"' in _manifest(root, "overture-schema-common")


def test_without_apply_the_working_tree_is_untouched(workspace: Workspace) -> None:
    root = workspace(["overture-schema-common/changelog.d/1.feature.md"])
    iv.main([])
    assert 'version = "2.0.0"' in _manifest(root, "overture-schema-common")


def test_apply_never_lowers_a_version_or_a_floor(workspace: Workspace) -> None:
    """A version or floor raised by hand on the release branch stays."""
    root = workspace(["overture-schema-common/changelog.d/1.misc.md"])
    _edit(root, "overture-schema-theme-base", 'version = "2.0.0"', 'version = "3.0.0"')
    _edit(
        root,
        "overture-schema-theme-base",
        '"overture-schema-common>=2.0.0"',
        '"overture-schema-common>=2.5.0"',
    )
    iv.main(["--apply"])
    base = _manifest(root, "overture-schema-theme-base")
    assert 'version = "3.0.0"' in base
    assert '"overture-schema-common>=2.5.0"' in base
    assert 'version = "2.0.1"' in _manifest(root, "overture-schema-common")


def test_apply_raises_floors_to_a_hand_set_dependency_version(
    workspace: Workspace,
) -> None:
    """A dependency's version raised by hand above the table's sets its dependents' floors."""
    root = workspace(["overture-schema-common/changelog.d/1.misc.md"])
    _edit(root, "overture-schema-common", 'version = "2.0.0"', 'version = "2.1.0"')
    iv.main(["--apply"])
    assert 'version = "2.1.0"' in _manifest(root, "overture-schema-common")
    cli = _manifest(root, "overture-schema-cli")
    assert '"overture-schema-common>=2.1.0"' in cli
    # Not committed yet, and the cascade takes its class all the same.
    assert 'version = "2.1.0"' in cli


def test_apply_leaves_a_longer_dependency_name_alone(workspace: Workspace) -> None:
    """Raising `overture-schema` does not touch `overture-schema-cli`."""
    root = workspace(
        ["overture-schema/changelog.d/1.feature.md"],
        {
            "overture-schema": [],
            "overture-schema-cli": [],
            "app": ["overture-schema", "overture-schema-cli"],
        },
    )
    iv.main(["--apply"])
    app = _manifest(root, "app")
    assert '"overture-schema>=2.1.0"' in app
    assert '"overture-schema-cli>=2.0.0"' in app


_THEME = "overture-schema-theme-base"
_OLD_FLOOR = '"overture-schema-common>=2.0.0"'


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        pytest.param(
            _OLD_FLOOR,
            '"overture-schema-common >= 2.0.0"',
            "overture-schema-theme-base.*overture-schema-common",
            id="spaced-floor",
        ),
        pytest.param(
            _OLD_FLOOR,
            '"overture-schema-common"',
            "overture-schema-theme-base.*overture-schema-common",
            id="no-floor",
        ),
        pytest.param(
            'version = "2.0.0"',
            "version = '2.0.0'",
            "overture-schema-theme-base.*version",
            id="version",
        ),
    ],
)
def test_apply_fails_on_a_line_it_cannot_write(
    workspace: Workspace, old: str, new: str, message: str
) -> None:
    """Skipping it would leave the table claiming a write that did not happen."""
    root = workspace(["overture-schema-common/changelog.d/1.misc.md"])
    _edit(root, _THEME, old, new)
    _commit(root, "style: another form")
    with pytest.raises(SystemExit, match=message):
        iv.main(["--apply"])
    # Nothing is written, the packages ahead of the failing one included.
    assert 'version = "2.0.0"' in _manifest(root, "overture-schema-common")


def _shallow_clone(
    root: Path, monkeypatch: pytest.MonkeyPatch, filler: int = 0
) -> Path:
    """A depth-1 clone of `root`, the shape of `actions/checkout`'s default.

    The release tags sit behind the clone's one commit, `filler` further back.
    """
    for n in range(filler):
        _git(root, "commit", "-q", "--allow-empty", "-m", f"chore: filler {n}")
    shallow = root.parent / f"{root.name}-shallow"
    _git(root, "clone", "-q", "--depth=1", f"file://{root}", str(shallow))
    monkeypatch.chdir(shallow)
    return shallow


@pytest.mark.parametrize(
    "filler", [0, iv._FIRST_DEEPENING + 8], ids=["one-round", "two-rounds"]
)
def test_a_shallow_clone_is_deepened_to_the_release_tags(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    filler: int,
) -> None:
    root = workspace(["overture-schema-common/changelog.d/1.feature.md"])
    assert iv.main([]) == 0
    expected = capsys.readouterr().out
    assert "2.0.0 → 2.1.0" in expected
    shallow = _shallow_clone(root, monkeypatch, filler)
    assert iv.main(["--apply"]) == 0
    assert capsys.readouterr().out == expected
    assert 'version = "2.1.0"' in _manifest(shallow, "overture-schema-common")


def test_a_shallow_clone_that_cannot_fetch_fails_loudly(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing history is an error, never a package that reads as unreleased."""
    root = workspace(["overture-schema-common/changelog.d/1.feature.md"])
    shallow = _shallow_clone(root, monkeypatch)
    _git(shallow, "remote", "remove", "origin")
    with pytest.raises(SystemExit, match="fetch-depth: 0"):
        iv.main(["--apply"])
