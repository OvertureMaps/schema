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
    # CI sets these; they pick the base ref, so a test that does not set them
    # itself must not read the runner's.
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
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


_TRAILER = ": ".join(iv.AUTOMATED_TRAILER)
_BASE_FLOOR = '"overture-schema-common>=2.0.1"'
_OLD_FLOOR = '"overture-schema-common>=2.0.0"'
_THEME = "overture-schema-theme-base"


@pytest.fixture
def release(workspace: Workspace) -> Path:
    """A release branch off `base` with a `misc` fragment on `overture-schema-common`."""
    root = workspace(["overture-schema-common/changelog.d/1.misc.md"])
    _git(root, "branch", "base", "HEAD~1")
    _git(root, "checkout", "-q", "-b", "release")
    return root


def _apply() -> None:
    """Run `--apply` against `base`."""
    assert iv.main(["--base", "base", "--apply"]) == 0


def _apply_table(capsys: pytest.CaptureFixture[str]) -> str:
    """Run `--apply` against `base`; return the table it printed."""
    capsys.readouterr()
    _apply()
    return capsys.readouterr().out


def _apply_and_commit(root: Path, message: str = _TRAILER) -> None:
    """Apply the bumps and commit them the way the release workflow does."""
    _apply()
    _commit(root, f"chore: apply inferred versions\n\n{message}")


def _lower_theme_floor(root: Path) -> None:
    _edit(root, _THEME, _BASE_FLOOR, _OLD_FLOOR)
    _commit(root, "fix: keep the old common floor")


def test_a_floor_reset_after_an_automated_bump_is_left_alone(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The automated commit raised the floor and a later commit set it back."""
    _apply_and_commit(release)
    _lower_theme_floor(release)
    out = _apply_table(capsys)
    theme = _manifest(release, _THEME)
    assert _OLD_FLOOR in theme
    # The same package's version is still applied normally.
    assert 'version = "2.0.1"' in theme
    assert "overture-schema-common floor" in _table_row(out, _THEME)


def test_a_version_reset_after_an_automated_bump_is_left_alone(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _apply_and_commit(release)
    _edit(release, _THEME, 'version = "2.0.1"', 'version = "2.0.0"')
    _commit(release, "fix: hold the theme back")
    out = _apply_table(capsys)
    assert 'version = "2.0.0"' in _manifest(release, _THEME)
    assert "version" in _table_row(out, _THEME).split("|")[-2]
    assert "| 2.0.0[^hand] |" in _table_row(out, _THEME)


def test_a_version_reset_pulls_its_dependents_floors_down_with_it(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing satisfies `common>=2.0.1` once common is held at 2.0.0."""
    _apply_and_commit(release)
    _edit(release, "overture-schema-common", 'version = "2.0.1"', 'version = "2.0.0"')
    _commit(release, "fix: hold common back")
    out = _apply_table(capsys)
    assert _OLD_FLOOR in _manifest(release, _THEME)
    assert (
        _table_row(out, "overture-schema-common").split("|")[3].strip()
        == "2.0.0[^hand]"
    )


def test_a_version_raised_after_an_automated_bump_cascades(release: Path) -> None:
    """A version raised over an automated one stays, and dependents take its class."""
    _apply_and_commit(release)
    _edit(release, "overture-schema-common", 'version = "2.0.1"', 'version = "3.0.0"')
    _commit(release, "build: take common to 3.0.0")
    _apply()
    theme = _manifest(release, _THEME)
    assert 'version = "3.0.0"' in theme
    assert '"overture-schema-common>=3.0.0"' in theme


def test_a_rerun_without_a_reset_applies_normally(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Automated commits alone are not overrides: a later fragment still raises the line."""
    _apply_and_commit(release)
    (release / "packages/overture-schema-common/changelog.d/2.feature.md").write_text(
        "x\n"
    )
    _commit(release, "feat: add a feature")
    out = _apply_table(capsys)
    theme = _manifest(release, _THEME)
    assert 'version = "2.1.0"' in theme
    assert '"overture-schema-common>=2.1.0"' in theme
    assert "Overrides" not in out


_COMMON = "overture-schema-common"
_FEATURE = f"packages/{_COMMON}/changelog.d/2.feature.md"


def _commit_feature(root: Path) -> None:
    (root / _FEATURE).write_text("x\n")
    _commit(root, "feat: add a feature")


def test_an_automated_bump_comes_down_with_a_reclassified_fragment(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A `feature` fragment renamed to `misc` takes the minor bump back to a patch."""
    _commit_feature(release)
    _apply_and_commit(release)
    _git(release, "mv", _FEATURE, _FEATURE.replace("feature", "misc"))
    _commit(release, "docs: it was not a feature")
    out = _apply_table(capsys)
    assert 'version = "2.0.1"' in _manifest(release, _COMMON)
    theme = _manifest(release, _THEME)
    assert 'version = "2.0.1"' in theme
    assert _BASE_FLOOR in theme
    assert "Overrides" not in out
    assert "[^hand]" not in out


def test_an_automated_bump_goes_away_with_its_fragment(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With the fragment reverted, every line the bump wrote is back where it was."""
    before = {name: _manifest(release, name) for name in _WORKSPACE}
    _apply_and_commit(release)
    (release / f"packages/{_COMMON}/changelog.d/1.misc.md").unlink()
    _commit(release, "revert: take the change back")
    out = _apply_table(capsys)
    assert {name: _manifest(release, name) for name in _WORKSPACE} == before
    assert "[^hand]" not in out


def test_an_automated_bump_comes_down_to_the_hand_raise_under_it(
    release: Path,
) -> None:
    """A version raised by hand, then raised further by `--apply`, returns to the hand's."""
    _edit(release, _COMMON, 'version = "2.0.0"', 'version = "2.0.5"')
    _commit(release, "build: take common to 2.0.5")
    _commit_feature(release)
    _apply_and_commit(release)
    assert 'version = "2.1.0"' in _manifest(release, _COMMON)
    (release / _FEATURE).unlink()
    _commit(release, "revert: drop the feature")
    _apply()
    assert 'version = "2.0.5"' in _manifest(release, _COMMON)
    assert '"overture-schema-common>=2.0.5"' in _manifest(release, _THEME)


def test_an_uncommitted_raise_over_an_automated_version_stays(release: Path) -> None:
    _apply_and_commit(release)
    _edit(release, _COMMON, 'version = "2.0.1"', 'version = "2.0.7"')
    _apply()
    assert 'version = "2.0.7"' in _manifest(release, _COMMON)


def test_a_floor_removed_after_an_automated_bump_stays_removed(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _apply_and_commit(release)
    _edit(release, _THEME, _BASE_FLOOR, f'"{_COMMON}"')
    _commit(release, "fix: theme needs no common floor")
    out = _apply_table(capsys)
    theme = _manifest(release, _THEME)
    assert f'"{_COMMON}",' in theme
    assert f"{_COMMON} floor" in _table_row(out, _THEME)


def test_a_version_held_at_its_release_does_not_cascade(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A package that is not released gives its dependents nothing to take."""
    _apply_and_commit(release)
    _edit(release, _COMMON, 'version = "2.0.1"', 'version = "2.0.0"')
    _commit(release, "fix: hold common back")
    out = _apply_table(capsys)
    theme = _manifest(release, _THEME)
    assert 'version = "2.0.0"' in theme
    assert _OLD_FLOOR in theme
    assert _table_row(out, _COMMON).split("|")[2].strip() == "-"
    assert _table_row(out, _THEME).split("|")[2].strip() == "-"
    assert _table_row(out, "overture-schema").split("|")[2].strip() == "-"


def test_a_version_set_below_the_inferred_one_cascades_the_step_it_takes(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A minor bump reset to a patch gives its dependents a patch."""
    _commit_feature(release)
    _apply_and_commit(release)
    _edit(release, _COMMON, 'version = "2.1.0"', 'version = "2.0.1"')
    _commit(release, "build: ship it as a patch")
    out = _apply_table(capsys)
    theme = _manifest(release, _THEME)
    assert 'version = "2.0.1"' in theme
    assert _BASE_FLOOR in theme
    assert _table_row(out, _COMMON).split("|")[2].strip() == "patch"


def test_a_version_raised_by_hand_still_follows_its_fragments(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A raise is a lower limit: a later `breaking` fragment still takes the major."""
    _apply_and_commit(release)
    _edit(release, _COMMON, 'version = "2.0.1"', 'version = "2.1.0"')
    _commit(release, "build: ship common as a minor")
    (release / f"packages/{_COMMON}/changelog.d/3.breaking.md").write_text("x\n")
    _commit(release, "feat!: break something")
    out = _apply_table(capsys)
    assert 'version = "3.0.0"' in _manifest(release, _COMMON)
    assert "Overrides" not in out


def test_a_hold_below_what_the_fragments_call_for_says_so(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _apply_and_commit(release)
    _edit(release, _COMMON, 'version = "2.0.1"', 'version = "2.0.0"')
    _commit(release, "fix: hold common back")
    out = _apply_table(capsys)
    assert "version (inferred 2.0.1)" in _table_row(out, _COMMON)


def test_a_held_package_keeps_its_floors(release: Path) -> None:
    """A package that is not released does not take its dependencies' new floors."""
    _apply_and_commit(release)
    _edit(release, _THEME, 'version = "2.0.1"', 'version = "2.0.0"')
    _commit(release, "fix: hold the theme back")
    (release / f"packages/{_COMMON}/changelog.d/2.feature.md").write_text("x\n")
    _commit(release, "feat: add a feature")
    _apply()
    theme = _manifest(release, _THEME)
    assert 'version = "2.0.0"' in theme
    assert _OLD_FLOOR in theme


def test_undoing_a_hold_hands_the_line_back(release: Path) -> None:
    """Restoring the automated value leaves the line free to come down again."""
    _apply_and_commit(release)
    _edit(release, _COMMON, 'version = "2.0.1"', 'version = "2.0.0"')
    _commit(release, "fix: hold common back")
    _apply_and_commit(release)
    _edit(release, _COMMON, 'version = "2.0.0"', 'version = "2.0.1"')
    _commit(release, 'Revert "fix: hold common back"')
    _apply_and_commit(release)
    (release / f"packages/{_COMMON}/changelog.d/1.misc.md").unlink()
    _commit(release, "revert: take the change back")
    _apply()
    assert 'version = "2.0.0"' in _manifest(release, _COMMON)


def test_a_hand_edit_with_no_automated_commit_is_not_an_override(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _edit(release, _THEME, _OLD_FLOOR, '"overture-schema-common>=1.5.0"')
    _commit(release, "chore: hand-edit a floor, no trailer")
    out = _apply_table(capsys)
    assert _BASE_FLOOR in _manifest(release, _THEME)
    assert "Overrides" not in out


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(
            f"docs: explain {_TRAILER}",
            id="in-subject",
        ),
        pytest.param(
            f"chore: apply\n\n{_TRAILER}\n\nSome prose after it.",
            id="outside-trailer-block",
        ),
    ],
)
def test_only_a_trailer_block_line_marks_a_commit_automated(
    release: Path, message: str
) -> None:
    _apply()
    _commit(release, message)
    _lower_theme_floor(release)
    _apply()
    assert _BASE_FLOOR in _manifest(release, _THEME)


def test_a_merged_side_branch_is_not_an_override(
    release: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A side branch forked before the automated commit still holds the base value."""
    _git(release, "branch", "side")
    _apply_and_commit(release)
    _git(release, "checkout", "-q", "side")
    side = release / "packages" / _THEME / "pyproject.toml"
    side.write_text(side.read_text() + "\n[tool.x]\ny = 1\n")
    # Newer than the automated commit, so a date-ordered walk meets it after.
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2035-01-01T00:00:00")
    _commit(release, "docs: describe the theme")
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    _git(release, "checkout", "-q", "release")
    _git(release, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    assert 'version = "2.0.1"' in _manifest(release, _THEME)
    assert not [r for r in iv.collect("HEAD", "base") if r.overrides]


def test_a_floor_listed_twice_is_one_line_for_detection_and_write(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Resetting only the second occurrence is still a reset of the floor."""
    path = release / "packages" / _THEME / "pyproject.toml"
    path.write_text(
        path.read_text() + f"[project.optional-dependencies]\nx = [{_OLD_FLOOR}]\n"
    )
    _commit(release, "build: also an extra")
    _apply_and_commit(release)
    text = path.read_text()
    assert text.count(_BASE_FLOOR) == 2
    head, _, tail = text.rpartition(_BASE_FLOOR)
    path.write_text(head + _OLD_FLOOR + tail)
    _commit(release, "fix: keep the extra's floor")
    out = _apply_table(capsys)
    assert "overture-schema-common floor" in _table_row(out, _THEME)
    assert path.read_text().count(_BASE_FLOOR) == 1


def test_a_reformatted_line_is_not_an_override(
    release: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A line the write's pattern no longer matches is one it cannot read."""
    _apply_and_commit(release)
    _edit(release, _THEME, _BASE_FLOOR, '"overture-schema-common >= 2.0.1"')
    _commit(release, "style: space the specifier")
    assert not [r for r in iv.collect("HEAD", "base") if r.overrides]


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
    release: Path, old: str, new: str, message: str
) -> None:
    """Skipping it would leave the table claiming a write that did not happen."""
    _edit(release, _THEME, old, new)
    _commit(release, "style: another form")
    with pytest.raises(SystemExit, match=message):
        _apply()
    # Nothing is written, the packages ahead of the failing one included.
    assert 'version = "2.0.0"' in _manifest(release, "overture-schema-common")


def test_the_base_is_the_nearest_of_main_and_vnext(release: Path) -> None:
    _git(release, "update-ref", "refs/remotes/origin/main", "base")
    assert iv.infer_base("HEAD") == "origin/main"
    # vnext sits on the branch's own commits, so it is nearer than main.
    _git(release, "update-ref", "refs/remotes/origin/vnext", "HEAD")
    assert iv.infer_base("HEAD") == "origin/vnext"


def test_the_base_follows_github_base_ref(
    release: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(release, "update-ref", "refs/remotes/origin/vnext", "base")
    monkeypatch.setenv("GITHUB_BASE_REF", "vnext")
    assert iv.infer_base("HEAD") == "origin/vnext"


def test_no_base_means_no_override_history(release: Path) -> None:
    assert iv.infer_base("HEAD") is None


@pytest.mark.parametrize(
    ("argv", "env"),
    [
        pytest.param(["--base", "origin/nowhere"], {}, id="missing-base"),
        pytest.param(
            ["--base", "origin/nowhere"], {"GITHUB_ACTIONS": "true"}, id="actions"
        ),
        pytest.param([], {"GITHUB_ACTIONS": "true"}, id="actions-no-base"),
    ],
)
def test_an_incomplete_history_fails_loudly(
    release: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    env: dict[str, str],
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit, match="fetch-depth: 0"):
        iv.main([*argv, "--apply"])


def _shallow_release(
    release: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    filler: int = 0,
) -> tuple[Path, str]:
    """A depth-1 clone of the release branch whose history holds a hand override.

    The clone has no `origin/main`, the shape of an `actions/checkout` with
    `fetch-depth: 1`. On the upstream the automated commit and the hand edit
    that reset a floor are each deeper than the clone's one commit.

    Returns the clone and the table `--apply` prints on the upstream, where the
    history is complete: the answer the clone must reproduce.
    """
    _git(release, "branch", "-f", "main", "base")
    _apply_and_commit(release)
    _lower_theme_floor(release)
    (release / "NOTES.md").write_text("notes\n")
    _commit(release, "docs: a later commit")
    for n in range(filler):
        _git(release, "commit", "-q", "--allow-empty", "-m", f"chore: filler {n}")
    capsys.readouterr()
    assert iv.main(["--base", "main"]) == 0
    expected = capsys.readouterr().out
    assert "Overrides" in expected  # the upstream finds the override
    shallow = release.parent / f"{release.name}-shallow"
    _git(
        release,
        *("clone", "-q", "--depth=1", "--branch", "release"),
        f"file://{release}",
        str(shallow),
    )
    monkeypatch.chdir(shallow)
    return shallow, expected


@pytest.mark.parametrize(
    ("argv", "filler"),
    [
        pytest.param(["--base", "origin/main"], 0, id="given-base"),
        pytest.param([], 0, id="inferred-base"),
        pytest.param(
            ["--base", "origin/main"], iv._FIRST_DEEPENING + 8, id="two-rounds"
        ),
    ],
)
def test_a_shallow_clone_reads_the_history_the_upstream_reads(
    release: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    filler: int,
) -> None:
    """Deepening yields the upstream's table, overrides and tags included."""
    shallow, expected = _shallow_release(release, monkeypatch, capsys, filler)
    capsys.readouterr()
    assert iv.main([*argv, "--apply"]) == 0
    assert capsys.readouterr().out == expected
    assert _OLD_FLOOR in _manifest(shallow, _THEME)


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        pytest.param(["--base", "origin/main"], "shallow clone", id="given"),
        pytest.param([], "no base ref", id="inferred"),
    ],
)
def test_a_shallow_clone_that_cannot_fetch_fails_loudly(
    release: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    message: str,
) -> None:
    """Missing history is an error, never an empty override list."""
    shallow, _ = _shallow_release(release, monkeypatch, capsys)
    _git(shallow, "remote", "remove", "origin")
    with pytest.raises(SystemExit, match=message):
        iv.main([*argv, "--apply"])


@pytest.mark.parametrize(
    "filler", [0, iv._FIRST_DEEPENING + 8], ids=["one-round", "two-rounds"]
)
def test_a_shallow_clone_is_deepened_to_the_release_tags(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    filler: int,
) -> None:
    """The release tags sit behind a depth-1 clone's one commit."""
    root = workspace(["overture-schema-common/changelog.d/1.feature.md"])
    _git(root, "branch", "-M", "main")
    assert iv.main([]) == 0
    expected = capsys.readouterr().out
    assert "2.0.0 → 2.1.0" in expected
    for n in range(filler):
        _git(root, "commit", "-q", "--allow-empty", "-m", f"chore: filler {n}")
    shallow = root.parent / f"{root.name}-shallow"
    _git(root, "clone", "-q", "--depth=1", f"file://{root}", str(shallow))
    monkeypatch.chdir(shallow)
    assert iv.main(["--apply"]) == 0
    assert capsys.readouterr().out == expected
    assert 'version = "2.1.0"' in _manifest(shallow, "overture-schema-common")
