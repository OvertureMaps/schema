"""`make changelog` builds each package with fragments at its `pyproject.toml` version.

The target runs against a scratch tree, with a `uv` on `PATH` that records its
arguments in place of running towncrier.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

_MAKEFILE = Path(__file__).resolve().parent.parent / "Makefile"


def _package(root: Path, changelog: str, name: str = "pkg") -> None:
    """Create `packages/<name>` at version 2.0.0 with one fragment and `changelog`."""
    package = root / "packages" / name
    (package / "changelog.d").mkdir(parents=True)
    (package / "changelog.d" / "1.misc.md").write_text("x\n")
    (package / "pyproject.toml").write_text('[project]\nversion = "2.0.0"\n')
    (package / "CHANGELOG.md").write_text(changelog)


def _make_changelog(
    root: Path, *variables: str
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the target in `root`; return its result and the `uv` calls it made."""
    stub = root / "bin" / "uv"
    stub.parent.mkdir()
    stub.write_text('#!/bin/sh\necho "$@" >> uv-calls\n')
    stub.chmod(0o755)
    # An outer `make` exports its flags, and the target reads PACKAGE and DATE.
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in ("MAKEFLAGS", "MFLAGS", "MAKELEVEL", "PACKAGE", "DATE", "SKIP_RELEASED")
    }
    env["PATH"] = f"{stub.parent}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        ["make", "-f", str(_MAKEFILE), "changelog", *variables],
        check=False,
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
    )
    calls = root / "uv-calls"
    return result, calls.read_text() if calls.exists() else ""


@pytest.mark.parametrize(
    "heading",
    [
        pytest.param("## [2.0.0] - 2026-01-01", id="dated"),
        pytest.param("## [2.0.0]", id="bare"),
    ],
)
def test_a_version_already_in_the_changelog_is_not_built_again(
    tmp_path: Path, heading: str
) -> None:
    _package(tmp_path, f"# Changelog\n\n{heading}\n\n- Released.\n")
    result, calls = _make_changelog(tmp_path)
    assert result.returncode != 0
    assert "already has a ## [2.0.0] section" in result.stderr
    assert "--apply" in result.stderr
    assert calls == ""


def test_one_refused_package_stops_the_run_before_any_build(tmp_path: Path) -> None:
    """A build consumes fragments, so none starts while a later package would fail."""
    _package(tmp_path, "# Changelog\n", name="aaa")
    _package(tmp_path, "## [2.0.0] - 2026-01-01\n", name="bbb")
    result, calls = _make_changelog(tmp_path)
    assert result.returncode != 0
    assert "packages/bbb/CHANGELOG.md already has" in result.stderr
    assert "Nothing was built" in result.stderr
    assert calls == ""


def test_a_new_version_is_built(tmp_path: Path) -> None:
    """Headings of other versions, longer ones included, do not block the build."""
    _package(tmp_path, "## [12.0.0] - 2026-01-01\n\n## [2.0.0.1] - 2026-01-01\n")
    result, calls = _make_changelog(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "towncrier build" in calls
    assert "--version 2.0.0" in calls


def test_skip_released_leaves_a_released_package_unbuilt(tmp_path: Path) -> None:
    """With `SKIP_RELEASED=1` a released section is a skip, even when it is the only one."""
    _package(tmp_path, "## [2.0.0] - 2026-01-01\n")
    result, calls = _make_changelog(tmp_path, "SKIP_RELEASED=1")
    assert result.returncode == 0, result.stderr
    assert "towncrier" not in calls
    assert (tmp_path / "packages" / "pkg" / "changelog.d" / "1.misc.md").exists()
