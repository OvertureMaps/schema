"""`.github/scripts/resolve_release_metadata.py` merges past release metadata.

The script runs in CI outside any package, so it is loaded by path.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

_SCRIPT = Path(__file__).with_name("resolve_release_metadata.py")
_spec = importlib.util.spec_from_file_location("resolve_release_metadata", _SCRIPT)
assert _spec is not None and _spec.loader is not None
rrm: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rrm)

BASE = """\
dependencies = [
    "overture-schema-system>=2.0.0",
    "tomli>=2.0; python_version < '3.11'",
]
name = "overture-schema-example"
requires-python = ">=3.10"
version = "2.0.0"
"""
RELEASED = BASE.replace("2.0.0", "2.1.0")
PYTHON_311 = BASE.replace("    \"tomli>=2.0; python_version < '3.11'\",\n", "").replace(
    ">=3.10", ">=3.11"
)


def test_release_bump_merges_with_adjacent_vnext_edits() -> None:
    assert rrm.resolve(BASE, RELEASED, PYTHON_311) == PYTHON_311.replace(
        "2.0.0", "2.1.0"
    )


def test_major_bump_on_vnext_survives_a_release_on_main() -> None:
    major = PYTHON_311.replace("2.0.0", "3.0.0")

    assert rrm.resolve(BASE, RELEASED, major) == major


def test_floor_lowered_on_vnext_is_kept() -> None:
    version_only = BASE.replace('version = "2.0.0"', 'version = "2.1.0"')
    lowered = PYTHON_311.replace("system>=2.0.0", "system>=1.9.0")

    merged = rrm.resolve(BASE, version_only, lowered)

    assert merged is not None
    assert "system>=1.9.0" in merged
    assert 'version = "2.1.0"' in merged


def test_floor_lowered_on_vnext_against_a_raise_on_main_is_not_resolved() -> None:
    lowered = PYTHON_311.replace("system>=2.0.0", "system>=1.9.0")

    assert rrm.resolve(BASE, RELEASED, lowered) is None


def test_floor_raised_on_main_while_vnext_removes_it_is_not_resolved() -> None:
    removed = PYTHON_311.replace('    "overture-schema-system>=2.0.0",\n', "")

    assert rrm.resolve(BASE, RELEASED, removed) is None


def test_diverging_versions_are_not_resolved() -> None:
    lowered = PYTHON_311.replace('version = "2.0.0"', 'version = "1.9.0"')

    assert rrm.resolve(BASE, RELEASED, lowered) is None


def test_repeated_key_is_not_resolved() -> None:
    doubled = RELEASED + 'version = "2.1.0"\n'

    assert rrm.resolve(BASE, doubled, PYTHON_311) is None


def test_conflict_outside_release_metadata_is_not_resolved() -> None:
    renamed = RELEASED.replace(">=3.10", ">=3.12")

    assert rrm.resolve(BASE, renamed, PYTHON_311) is None
