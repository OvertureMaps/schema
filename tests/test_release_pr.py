"""`.github/scripts/release-pr.sh` against a throwaway origin and a stub `gh`.

The workspace's own history seeds a bare repository as `origin` (`main` at this
checkout's tracked content, plus the release tags). One clone runs the script's `build`
step and a second runs `publish`, the way the workflow's two jobs do; a stub `gh` on
`PATH` logs its arguments. Nothing leaves the temp
directory. The tests need the full history and the tags, so they skip in a shallow
checkout.

The fault arm pushes a hand commit that resets a version the automation raised, then
adds a fragment to `main` and runs again: the hand edit has to stay. A control runs
the same arm against a copy of the script that rebuilds the branch from `main`, and
has to fail it, which shows the fault arm detects what it claims to.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent
_SCRIPT = _REPO / ".github" / "scripts" / "release-pr.sh"
_BASE = "main"
_BRANCH = "release/next"
_HAND_PACKAGE = "overture-schema-cli"
_TRAILER = "Versions-Inferred-By: scripts/infer_versions.py"
_STUB_GH = """#!/usr/bin/env bash
echo "gh $*" >> "$GH_LOG"
if [ "$1 $2" = "pr list" ]; then echo "${GH_PR_NUMBER:-}"; fi
"""
_VERSION_LINE = re.compile(r'^version = "(.*)"$', re.MULTILINE)


# Every GIT_* variable is dropped: a hook running this test sets GIT_DIR and
# GIT_INDEX_FILE, which point nested git at the repository under test. Global and
# system config are disabled and identity comes from the environment, so no call can
# read or write config outside the scratch repositories.
_CLEAN_ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _identity(name: str, email: str) -> dict[str, str]:
    return {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
    }


_BOT = _identity("release-bot", "bot@example.com")
_HAND = _identity("Hand Editor", "hand@example.com")


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env or _CLEAN_ENV,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _seedable() -> bool:
    shallow = _git(_REPO, "rev-parse", "--is-shallow-repository").strip() == "true"
    tags = _git(_REPO, "tag", "-l", "*-v*").split()
    return not shallow and bool(tags) and shutil.which("uv") is not None


pytestmark = pytest.mark.skipif(
    not _seedable(), reason="needs full history, release tags and uv"
)


@dataclass
class World:
    """A bare origin, a clone that runs the script, and a stub `gh`."""

    root: Path
    env: dict[str, str]

    @property
    def origin(self) -> Path:
        """The bare repository standing in for `origin`."""
        return self.root / "origin.git"

    @property
    def work(self) -> Path:
        """The clone `build` runs in."""
        return self.root / "work"

    @property
    def pub(self) -> Path:
        """The clone `publish` runs in."""
        return self.root / "pub"

    @property
    def out(self) -> Path:
        """The directory `build` writes and `publish` reads."""
        return self.root / "out"

    @property
    def gh_log(self) -> Path:
        """The file the stub `gh` appends its arguments to."""
        return self.root / "gh.log"

    def run(
        self,
        script: Path = _SCRIPT,
        *,
        pr_number: str = "",
        date: str = "",
        release_date: str = "",
    ) -> str:
        """Run `build` then `publish`; return their combined output.

        `date` is the day `make changelog` stamps the sections with, the way a run
        on that day would; `release_date` is the workflow's `date` input.
        """
        env = {**self.env, "GH_PR_NUMBER": pr_number}
        if date:
            env["DATE"] = date
        if release_date:
            env["RELEASE_DATE"] = release_date
        shutil.rmtree(self.out, ignore_errors=True)
        output = ""
        for step, cwd in (("build", self.work), ("publish", self.pub)):
            done = self.step(step, cwd, script=script, env=env)
            output += done.stdout + done.stderr
            assert done.returncode == 0, output
        return output

    def step(
        self,
        step: str,
        cwd: Path,
        *,
        branch: str = _BRANCH,
        script: Path = _SCRIPT,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run one step of the script in `cwd`, whatever its exit status."""
        return subprocess.run(
            ["bash", str(script), step, _BASE, branch, str(self.out)],
            check=False,
            cwd=cwd,
            env=env or self.env,
            capture_output=True,
            text=True,
        )

    def branch_log(self) -> list[str]:
        """Subjects on the release branch not on `main`, newest first."""
        out = _git(self.origin, "log", "--format=%s", f"{_BASE}..{_BRANCH}")
        return out.splitlines()

    def tip(self) -> str:
        """The release branch tip on origin."""
        return _git(self.origin, "rev-parse", _BRANCH).strip()

    def version(self, package: str, ref: str) -> str:
        """The package's `pyproject.toml` version at a ref on origin."""
        text = _git(self.origin, "show", f"{ref}:packages/{package}/pyproject.toml")
        match = _VERSION_LINE.search(text)
        assert match, package
        return match.group(1)

    def gh_calls(self) -> list[str]:
        """The stub `gh`'s log, one invocation per line."""
        return self.gh_log.read_text().splitlines() if self.gh_log.exists() else []

    def push_to_origin(
        self,
        branch: str,
        files: dict[str, str | None],
        message: str,
        *,
        lock: bool = False,
    ) -> None:
        """Commit `files` on `branch` from a scratch clone and push it to origin.

        A file mapped to None is deleted. `lock` runs `uv lock` into the commit.
        """
        dev = self.root / "dev"
        if not dev.exists():
            _git(self.root, "clone", "-q", str(self.origin), str(dev))
        _git(dev, "fetch", "-q", "origin")
        _git(dev, "checkout", "-q", "-B", branch, f"origin/{branch}")
        for name, text in files.items():
            path = dev / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        if lock:
            subprocess.run(
                ["uv", "lock", "-q"],
                cwd=dev,
                check=True,
                env={
                    k: v for k, v in self.env.items() if k != "UV_PROJECT_ENVIRONMENT"
                },
            )
        _git(dev, "add", "-A")
        _git(
            dev,
            "commit",
            "-q",
            "--signoff",
            "-m",
            message,
            env={**_CLEAN_ENV, **_HAND},
        )
        _git(dev, "push", "-q", "origin", f"{branch}:{branch}")


def _user_config() -> str:
    """The `user.*` entries in the real repository's shared config."""
    common = _git(_REPO, "rev-parse", "--git-common-dir").strip()
    done = subprocess.run(
        [
            "git",
            "config",
            "--file",
            str(_REPO / common / "config"),
            "--get-regexp",
            "^user[.]",
        ],
        check=False,
        env=_CLEAN_ENV,
        capture_output=True,
        text=True,
    )
    return done.stdout


@pytest.fixture(scope="module", autouse=True)
def _real_config_untouched() -> Iterator[None]:
    """Fail if any test changed the real repository's `user.*` config."""
    before = _user_config()
    yield
    assert _user_config() == before, "a test wrote user config into the real repository"


def _make_world(tmp_path: Path) -> World:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(_STUB_GH)
    gh.chmod(0o755)

    env = {**_CLEAN_ENV, **_BOT}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        GH_LOG=str(tmp_path / "gh.log"),
        # The script's `uv run` reads the venv pytest runs in rather than syncing a
        # fresh one for the clone.
        UV_PROJECT_ENVIRONMENT=sys.prefix,
        UV_NO_SYNC="1",
    )
    world = World(tmp_path, env)

    _git(tmp_path, "init", "-q", "--bare", "-b", _BASE, str(world.origin))
    tags = _git(_REPO, "tag", "-l", "*-v*").split()
    _git(
        _REPO,
        "push",
        "-q",
        str(world.origin),
        f"HEAD:refs/heads/{_BASE}",
        *(f"refs/tags/{t}:refs/tags/{t}" for t in tags),
        env=env,
    )
    # The checkout as it stands, uncommitted edits to tracked files included: under
    # the pre-commit hook the change under test is not in HEAD yet. The edits are
    # committed in a scratch clone, so the real repository gains no objects.
    edits = _git(_REPO, "diff", "--binary", "HEAD")
    if edits:
        seed = tmp_path / "seed"
        _git(tmp_path, "clone", "-q", str(world.origin), str(seed))
        subprocess.run(
            ["git", "apply", "--index"],
            input=edits,
            cwd=seed,
            env=env,
            check=True,
            text=True,
        )
        _git(seed, "commit", "-q", "-m", "test: the uncommitted edits", env=env)
        _git(seed, "push", "-q", "origin", _BASE, env=env)
    _git(tmp_path, "clone", "-q", str(world.origin), str(world.work))
    _git(tmp_path, "clone", "-q", str(world.origin), str(world.pub))
    return world


def _fault_arm(world: World, script: Path) -> None:
    """Create the branch, hand-reset a version, add a fragment, run again."""
    world.run(script)
    automated = world.version(_HAND_PACKAGE, _BRANCH)
    released = world.version(_HAND_PACKAGE, _BASE)
    assert automated != released, "the automation did not bump the hand-edited package"

    path = f"packages/{_HAND_PACKAGE}/pyproject.toml"
    text = _git(world.origin, "show", f"{_BRANCH}:{path}")
    world.push_to_origin(
        _BRANCH,
        {path: _VERSION_LINE.sub(f'version = "{released}"', text, count=1)},
        "chore(release): hold cli at its released version",
    )
    world.push_to_origin(
        _BASE,
        {
            f"packages/{_HAND_PACKAGE}/changelog.d/9001.misc.md": "A fragment that landed after the draft.\n"
        },
        "chore: add a fragment",
    )
    world.run(script, pr_number="42")


@pytest.fixture(scope="module")
def first_run(tmp_path_factory: pytest.TempPathFactory) -> World:
    """A world after one run, which creates the branch."""
    world = _make_world(tmp_path_factory.mktemp("first"))
    world.run()
    return world


@pytest.fixture(scope="module")
def after_fault(tmp_path_factory: pytest.TempPathFactory) -> World:
    """A world after the fault arm, run with the real script."""
    world = _make_world(tmp_path_factory.mktemp("fault"))
    _fault_arm(world, _SCRIPT)
    return world


@pytest.fixture(scope="module")
def after_fault_mutated(tmp_path_factory: pytest.TempPathFactory) -> World:
    """A world after the fault arm, run with a script that rebuilds from `main`."""
    world = _make_world(tmp_path_factory.mktemp("control"))
    source = _SCRIPT.read_text()
    keeps_branch = 'git checkout -q -B "$BRANCH" "origin/$BRANCH"'
    drops_branch = 'git checkout -q -B "$BRANCH" "origin/$BASE"'
    assert keeps_branch in source, "mutation target moved; update the control"
    mutated = world.root / "release-pr-mutated.sh"
    mutated.write_text(source.replace(keeps_branch, drops_branch, 1))
    assert drops_branch in mutated.read_text()
    assert keeps_branch not in mutated.read_text()
    _fault_arm(world, mutated)
    return world


def _draft_subjects(world: World) -> list[str]:
    return [s for s in world.branch_log() if re.match(r"chore\(release\): draft ", s)]


def _hand_edit_violations(world: World) -> list[str]:
    """What the fault arm requires of the branch; empty when it holds."""
    problems = []
    released = world.version(_HAND_PACKAGE, _BASE)
    if world.version(_HAND_PACKAGE, _BRANCH) != released:
        problems.append("the hand-reset version did not stay")
    if not any("hold cli" in s for s in world.branch_log()):
        problems.append("the hand commit is gone")
    drafts = _draft_subjects(world)
    if len(drafts) != 1 or not world.branch_log()[0].startswith(
        "chore(release): draft "
    ):
        problems.append(f"expected one draft commit, last; got {drafts}")
    return problems


def test_first_run_creates_branch_with_trailered_bump_and_draft_last(
    first_run: World,
) -> None:
    """The first run pushes a bump commit with the trailer, then the draft commit."""
    log = first_run.branch_log()
    assert re.match(r"chore\(release\): draft \d+\.\d+\.\d+ changelogs$", log[0])
    assert log[1] == "chore(release): bump package versions"
    body = _git(first_run.origin, "log", "-1", "--format=%B", f"{_BRANCH}~1")
    assert _TRAILER in body
    assert _TRAILER not in _git(
        first_run.origin, "log", "-1", "--format=%B", f"{_BRANCH}"
    )


def test_first_run_creates_a_draft_pr(first_run: World) -> None:
    """With no open PR the script runs `gh pr create --draft`."""
    calls = first_run.gh_calls()
    assert any(c.startswith("gh pr create --draft ") for c in calls), calls
    # The PR title classifies the change, so the PR gets no label.
    assert not any("--label" in c for c in calls), calls
    assert not any(c.startswith("gh pr edit") for c in calls), calls


def test_fault_arm_keeps_hand_edit_and_rebuilds_the_draft(after_fault: World) -> None:
    """A hand commit stays, one draft commit remains last, and the PR is edited."""
    assert _hand_edit_violations(after_fault) == []
    assert any(c.startswith("gh pr edit 42 ") for c in after_fault.gh_calls())
    package = f"{_BRANCH}:packages/{_HAND_PACKAGE}"
    # Held at its released version, the package builds nothing and keeps the fragment.
    assert "landed after" not in _git(
        after_fault.origin, "show", f"{package}/CHANGELOG.md"
    )
    assert "landed after" in _git(
        after_fault.origin, "show", f"{package}/changelog.d/9001.misc.md"
    )


def test_control_fault_arm_fails_when_the_branch_is_rebuilt_from_main(
    after_fault_mutated: World,
) -> None:
    """Rebuilding from `main` drops the hand edit, which the fault arm detects."""
    assert "the hand commit is gone" in _hand_edit_violations(after_fault_mutated)


def test_rerun_with_nothing_new_pushes_nothing(tmp_path: Path) -> None:
    """A run with no new commits on either branch reports current and keeps the tip."""
    world = _make_world(tmp_path)
    world.run()
    before = world.tip()
    out = world.run(pr_number="42")
    assert f"{_BRANCH} is already current." in out
    assert world.tip() == before
    assert "force-with-lease" not in out


def test_the_rebase_runs_the_scripts_from_before_the_branch_checkout(
    tmp_path: Path,
) -> None:
    """A release branch holding its own copy of the rebase script does not run it."""
    world = _make_world(tmp_path)
    world.run()
    world.push_to_origin(
        _BRANCH,
        {".github/scripts/rebase-regenerating-lock.sh": "#!/bin/sh\nexit 1\n"},
        "ci: an older copy of the rebase script",
    )
    world.push_to_origin(
        _BASE,
        {f"packages/{_HAND_PACKAGE}/changelog.d/9002.misc.md": "Landed after.\n"},
        "chore: add a fragment",
    )
    world.run(pr_number="42")
    assert world.branch_log()[0].startswith("chore(release): draft ")


def _fragments(world: World) -> list[str]:
    """The changelog fragments on `main`."""
    paths = _git(world.origin, "ls-tree", "-r", "--name-only", _BASE, "packages")
    return [
        p
        for p in paths.splitlines()
        if "/changelog.d/" in p and not p.endswith("/README.md")
    ]


def _drop_fragments(world: World, add: dict[str, str | None], message: str) -> None:
    """Delete every fragment on `main`, writing `add` in the same commit."""
    gone: dict[str, str | None] = dict.fromkeys(_fragments(world))
    world.push_to_origin(_BASE, {**gone, **add}, message, lock=bool(add))


def test_a_later_day_alone_pushes_nothing(tmp_path: Path) -> None:
    """A rebuild that differs only in the changelog date leaves the branch as it is."""
    world = _make_world(tmp_path)
    world.push_to_origin(
        _BASE,
        {f"packages/{_HAND_PACKAGE}/changelog.d/9003.misc.md": "Something.\n"},
        "chore: add a fragment",
    )
    world.run(date="2030-01-01")
    before = world.tip()
    out = world.run(pr_number="42", date="2030-01-02")
    assert f"{_BRANCH} is already current." in out
    assert world.tip() == before


def test_a_release_date_restamps_the_headings(tmp_path: Path) -> None:
    """`date` set on the workflow pushes a rebuild whose only change is the date."""
    world = _make_world(tmp_path)
    world.push_to_origin(
        _BASE,
        {f"packages/{_HAND_PACKAGE}/changelog.d/9006.misc.md": "Something.\n"},
        "chore: add a fragment",
    )
    world.run(date="2030-01-01")
    before = world.tip()
    world.run(pr_number="42", date="2030-01-01", release_date="2030-01-05")
    assert world.tip() != before
    changelog = _git(
        world.origin, "show", f"{_BRANCH}:packages/{_HAND_PACKAGE}/CHANGELOG.md"
    )
    assert "] - 2030-01-05" in changelog
    assert "] - 2030-01-01" not in changelog


def test_a_malformed_release_date_is_refused(tmp_path: Path) -> None:
    """`date` has to be yyyy-mm-dd, the form the changelog headings take."""
    world = _make_world(tmp_path)
    done = world.step("build", world.work, env={**world.env, "RELEASE_DATE": "Jan 5"})
    assert done.returncode != 0
    assert "yyyy-mm-dd" in done.stderr


def test_a_cascade_only_package_gets_a_floor_fragment(tmp_path: Path) -> None:
    """A package bumped only for a dependency gets a section naming its floors."""
    world = _make_world(tmp_path)
    _drop_fragments(
        world,
        {"packages/overture-schema-common/changelog.d/9007.misc.md": "Something.\n"},
        "chore: one fragment, on common",
    )
    world.run()
    theme = "packages/overture-schema-theme-base"
    assert world.version("overture-schema-theme-base", _BRANCH) != world.version(
        "overture-schema-theme-base", _BASE
    )
    changelog = _git(world.origin, "show", f"{_BRANCH}:{theme}/CHANGELOG.md")
    assert "Raised dependency floors: `overture-schema-common>=" in changelog
    tree = _git(world.origin, "ls-tree", "-r", "--name-only", _BRANCH, theme)
    assert "+raised-floors" not in tree


def test_reverted_fragments_take_their_bumps_off_the_branch(tmp_path: Path) -> None:
    """With no fragment left on `main`, an existing branch returns to its versions."""
    world = _make_world(tmp_path)
    world.push_to_origin(
        _BASE,
        {f"packages/{_HAND_PACKAGE}/changelog.d/9004.misc.md": "Something.\n"},
        "chore: add a fragment",
    )
    world.run()
    assert world.version(_HAND_PACKAGE, _BRANCH) != world.version(_HAND_PACKAGE, _BASE)
    _drop_fragments(world, {}, "revert: take the changes back")
    world.run(pr_number="42")
    assert _git(world.origin, "diff", "--name-only", _BASE, _BRANCH) == ""
    assert _draft_subjects(world) == []


def test_nothing_to_release_opens_no_pr(tmp_path: Path) -> None:
    """A fragment whose release section is already on `main` leaves nothing to propose."""
    world = _make_world(tmp_path)
    package = "overture-schema-codegen"  # no workspace package depends on it
    root = f"packages/{package}"
    version = world.version(package, _BASE)
    major, minor, patch = version.split(".")
    released = f"{major}.{minor}.{int(patch) + 1}"
    manifest = _git(world.origin, "show", f"{_BASE}:{root}/pyproject.toml")
    changelog = _git(world.origin, "show", f"{_BASE}:{root}/CHANGELOG.md")
    _drop_fragments(
        world,
        {
            f"{root}/pyproject.toml": _VERSION_LINE.sub(
                f'version = "{released}"', manifest, count=1
            ),
            f"{root}/CHANGELOG.md": f"## [{released}] - 2030-01-01\n\n{changelog}",
            f"{root}/changelog.d/9005.misc.md": "Landed with the release.\n",
        },
        "chore(release): codegen, not tagged yet",
    )
    out = world.run()
    assert "Nothing to release" in out
    assert not [c for c in world.gh_calls() if c.startswith("gh pr create")]
    assert _git(world.origin, "branch", "--list", _BRANCH) == ""


@pytest.mark.parametrize("branch", ["main", "vnext", "release-next"])
def test_a_branch_outside_release_is_refused(tmp_path: Path, branch: str) -> None:
    """The script force-pushes its branch, so it takes only a `release/` one."""
    world = _make_world(tmp_path)
    before = _git(world.origin, "rev-parse", _BASE)
    for step, cwd in (("build", world.work), ("publish", world.pub)):
        done = world.step(step, cwd, branch=branch)
        assert done.returncode != 0
        assert "release/" in done.stderr
    assert _git(world.origin, "rev-parse", _BASE) == before
    assert world.gh_calls() == []


def test_a_commit_pushed_over_the_draft_ends_up_under_it(tmp_path: Path) -> None:
    """A commit that changes no built file still leaves the draft last."""
    world = _make_world(tmp_path)
    world.run()
    world.push_to_origin(_BRANCH, {"NOTES.md": "notes\n"}, "docs: a note")
    world.run(pr_number="42")
    assert world.branch_log()[0].startswith("chore(release): draft ")
    assert "docs: a note" in world.branch_log()


def test_editing_a_built_changelog_says_where_the_edit_belongs(
    tmp_path: Path,
) -> None:
    """The edit conflicts with dropping the draft; the error names the way out."""
    world = _make_world(tmp_path)
    world.run()
    path = f"packages/{_HAND_PACKAGE}/CHANGELOG.md"
    text = _git(world.origin, "show", f"{_BRANCH}:{path}")
    heading = text.index("## [")
    entry = text.index("\n- ", heading) + 3
    world.push_to_origin(
        _BRANCH,
        {path: text[:entry] + "Reworded: " + text[entry:]},
        "docs: reword a release note",
    )
    tip = world.tip()
    done = world.step("build", world.work)
    assert done.returncode != 0
    assert "edit the changelog fragment on main" in done.stderr
    assert world.tip() == tip


def test_build_pushes_nothing_and_calls_no_gh(tmp_path: Path) -> None:
    """`build` needs no token: it leaves origin as it was and never runs `gh`."""
    world = _make_world(tmp_path)
    done = world.step("build", world.work)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _git(world.origin, "branch", "--list", _BRANCH) == ""
    assert world.gh_calls() == []
    assert (world.out / "branch.bundle").exists()


def test_publish_runs_nothing_from_the_release_branch(first_run: World) -> None:
    """`publish` pushes the built tip without checking it out."""
    assert _git(first_run.pub, "rev-parse", "HEAD").strip() != first_run.tip()
    assert _git(first_run.pub, "status", "--porcelain") == ""
    assert _git(first_run.pub, "branch", "--show-current").strip() == _BASE
