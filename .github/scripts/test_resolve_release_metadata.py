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


def test_conflict_outside_release_metadata_is_not_resolved() -> None:
    renamed = RELEASED.replace(">=3.10", ">=3.12")

    assert rrm.resolve(BASE, renamed, PYTHON_311) is None
