"""Run generated checks on Spark for field names that are path syntax.

The other odd-name tests read the generated source. This one executes it, so it
catches a column that Spark resolves differently from how the generator meant it:
`a.b` read as field `b` of struct `a`, a bare `*` read as every column, or an
escape that changes a name's value.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from pydantic import BaseModel, create_model

from overture.schema.codegen.extraction.model_extraction import extract_model
from overture.schema.codegen.pyspark.pipeline import generate_pyspark_modules
from overture.schema.system.model_constraint import (
    FieldEqCondition,
    require_any_of,
    require_any_true,
    require_if,
)

# Skip the module, not fail, where the optional Spark packages are not installed.
sql = pytest.importorskip("pyspark.sql")
functions = pytest.importorskip("pyspark.sql.functions")
validate = pytest.importorskip("overture.schema.pyspark.validate")

_WIRE = "overture.schema.wire"


def _make(name: str, fields: dict[str, Any]) -> type[BaseModel]:
    return create_model(name, __module__=_WIRE, **fields)


# Names that need quoting in a column (a dot, a backtick, a lone `*`) or
# escaping in a literal (a quote, a backslash followed by `t`).
_NODE = require_any_of("x.y", 'q"r')(
    _make("Node", {"x.y": (str | None, None), 'q"r': (str | None, None)})
)
_ODD = require_if(["m.n"], FieldEqCondition("x`y", True))(
    require_any_true(FieldEqCondition("*", True), FieldEqCondition("x`y", True))(
        _make(
            "Odd",
            {
                "a.b": (str, ...),
                'a"b': (str, ...),
                "a\\tb": (str, ...),
                "*": (bool | None, None),
                "x`y": (bool | None, None),
                "m.n": (str | None, None),
                "p.q": (_NODE, ...),
                "items.l": (cast("Any", list)[_NODE], ...),
            },
        )
    )
)


def _row(**changes: Any) -> dict[str, Any]:
    """Return a row that violates nothing, with the given columns replaced."""
    row: dict[str, Any] = {
        "a.b": "v",
        'a"b': "v",
        "a\\tb": "v",
        "*": True,
        "x`y": False,
        "m.n": "v",
        "p.q": {"x.y": "v", 'q"r': "v"},
        "items.l": [{"x.y": "v", 'q"r': "v"}],
    }
    row.update({key.replace("__", "."): value for key, value in changes.items()})
    return row


# case -> (row, labels of the checks that must fire; empty means a clean row)
_CASES: dict[str, tuple[dict[str, Any], set[str]]] = {
    "valid": (_row(), set()),
    "a.b missing": (_row(a__b=None), {"`a.b`"}),
    'a"b missing': (_row(**{'a"b': None}), {'a"b'}),
    "a\\tb missing": (_row(**{"a\\tb": None}), {"a\\tb"}),
    "one struct leaf set": (_row(p__q={"x.y": None, 'q"r': "v"}), set()),
    "both struct leaves missing": (
        _row(p__q={"x.y": None, 'q"r': None}),
        {"require_any_of"},
    ),
    "both array leaves missing": (
        _row(items__l=[{"x.y": None, 'q"r': None}]),
        {"`items.l`[]"},
    ),
    "no flag set": (_row(**{"*": False}), {"require_any_true"}),
    "x`y set but m.n missing": (
        _row(**{"x`y": True, "m.n": None}),
        {"`m.n`_required"},
    ),
}


@pytest.fixture(scope="module")
def spark() -> Iterator[Any]:
    session = (
        sql.SparkSession.builder.master("local[1]")
        .appName("overture-codegen-odd-names")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "1")
        .getOrCreate()
    )
    session.sparkContext.setLogLevel("ERROR")
    yield session


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ModuleType]:
    spec = extract_model(_ODD, entry_point=f"{_WIRE}:Odd")
    source = generate_pyspark_modules([spec]).source[0].content
    path: Path = tmp_path_factory.mktemp("generated") / "odd_generated.py"
    path.write_text(source)
    module_spec = importlib.util.spec_from_file_location("odd_generated", path)
    assert module_spec is not None
    assert module_spec.loader is not None
    module = importlib.util.module_from_spec(module_spec)
    sys.modules["odd_generated"] = module
    try:
        module_spec.loader.exec_module(module)
        yield module
    finally:
        del sys.modules["odd_generated"]


@pytest.fixture(scope="module")
def fired(spark: Any, generated: ModuleType) -> dict[str, set[str]]:
    """Evaluate every case once and return the labels of the checks that fired."""
    checks = generated.odd_checks()
    schema = generated.ODD_SCHEMA.add("_case", "string")
    rows = [{**row, "_case": name} for name, (row, _) in _CASES.items()]
    evaluated = validate.evaluate_checks(
        spark.createDataFrame(rows, schema=schema), checks
    )
    error_columns = [c for c in evaluated.columns if c.startswith("_err_")]
    assert len(error_columns) == len(checks)

    result: dict[str, set[str]] = {}
    for row in evaluated.select(
        "_case", *[functions.col(c) for c in error_columns]
    ).collect():
        result[row["_case"]] = {
            checks[i].field for i, column in enumerate(error_columns) if row[column]
        }
    return result


def test_the_generated_schema_has_each_column_as_written(generated: ModuleType) -> None:
    names = [field.name for field in generated.ODD_SCHEMA.fields]

    assert {"a.b", 'a"b', "a\\tb", "*", "x`y", "m.n", "p.q", "items.l"} == set(names)


@pytest.mark.parametrize("case", list(_CASES))
def test_each_case_fires_exactly_the_expected_checks(
    case: str, fired: dict[str, set[str]]
) -> None:
    assert fired[case] == _CASES[case][1]
