"""End-to-end generation tests: verify generated modules match hand-written references."""

import ast
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import pytest
from annotated_types import Ge
from codegen_test_support import discover_feature
from pydantic import BaseModel, ConfigDict, Field, create_model

from overture.schema.codegen.cli import _generate_pyspark
from overture.schema.codegen.extraction.model_extraction import extract_model
from overture.schema.codegen.extraction.union_extraction import extract_union
from overture.schema.codegen.pyspark._paths import path_names
from overture.schema.codegen.pyspark.check_builder import build_checks
from overture.schema.codegen.pyspark.constraint_dispatch import (
    ForbidIf,
    MinFieldsSet,
    RadioGroup,
    RequireAnyOf,
    RequireAnyTrue,
    RequireIf,
)
from overture.schema.codegen.pyspark.pipeline import (
    GeneratedModule,
    PipelineOutput,
    generate_pyspark_module,
    generate_pyspark_modules,
)
from overture.schema.system.model_constraint import (
    FieldEqCondition,
    forbid_if,
    min_fields_set,
    radio_group,
    require_any_of,
    require_any_true,
    require_if,
)


class SimpleModel(BaseModel):
    subtype: Literal["a", "b"]
    score: Annotated[float, Ge(0.0)] | None = None


_WIRE = "overture.schema.wire"

# Each name that the generated tests address through a path has a dot, which
# needs backticks in a Spark column, and a quote or a backslash, which needs
# escaping in the generated literal. A test that dropped either would see a
# different name. The backslashes are followed by `t` and `n`, so an unescaped
# literal would read them as a tab and a newline.
STRUCT = 'p.q"r'  # a struct reached directly: element_path
ITEMS = "items.l\\tst"  # an array: array_path
ROWS = 'rows.l"st'  # an array of arrays: array_path and inner_array_path
CELLS = "cells.l\\nst"  # the inner array
WRAPS = 'wrap.l"st'  # an array whose elements hold a struct: struct_path
LEAF = 's.t"u'  # that struct
MAP = "m.n\\no"  # a map: map_path


def _ticks(name: str) -> str:
    """Return *name* the way a path string writes a name with a dot in it."""
    return f"`{name}`"


def _make(name: str, fields: dict[str, Any]) -> type[BaseModel]:
    """Create a model in the wire module; each value of *fields* is `(type, default)`."""
    return create_model(name, __module__=_WIRE, **fields)


def _list_of(model: type[BaseModel]) -> Any:
    """Return `list[model]`; typed `Any` because *model* is a variable, not a type."""
    return cast("Any", list)[model]


def _dict_of(model: type[BaseModel]) -> Any:
    """Return `dict[str, model]`; typed `Any` because *model* is a variable."""
    return cast("Any", dict)[str, model]


def _constrained(name: str, first: str, second: str) -> type[BaseModel]:
    """Create a model of two optional strings, at least one of which must be set."""
    fields: dict[str, Any] = {first: (str | None, None), second: (str | None, None)}
    return require_any_of(first, second)(_make(name, fields))


# One constrained model per way the generated tests address a model: through a
# struct, an array, an array inside an array, and a struct inside an array.
_Elem = _constrained("Elem", "e.f", 'g"h')
_Inner = _constrained("Inner", "x.y", 'q"r')
_Cell = require_if(["k.l"], FieldEqCondition("flag", True))(
    _make("Cell", {"k.l": (str | None, None), "flag": (bool | None, None)})
)
_Row = _make("RowOfCells", {CELLS: (_list_of(_Cell), ...)})
_Pair = _constrained("Pair", "u.v", "w.z")
_Wrapper = _make("Wrapper", {LEAF: (_Pair, ...)})
_Quoted = forbid_if(["c"], FieldEqCondition("flag", False))(
    require_if(["d.e"], FieldEqCondition("flag", True))(
        radio_group("one.flag", "two.flag")(
            require_any_of("c", "d.e")(
                _make(
                    "Quoted",
                    {
                        'a"b': (str, ...),
                        "a\\b": (str, ...),
                        "a.b": (str, ...),
                        "c": (str | None, None),
                        "d.e": (str | None, None),
                        "one.flag": (bool | None, None),
                        "two.flag": (bool | None, None),
                        "flag": (bool | None, None),
                        STRUCT: (_Inner, ...),
                        ITEMS: (_list_of(_Elem), ...),
                        ROWS: (_list_of(_Row), ...),
                        WRAPS: (_list_of(_Wrapper), ...),
                    },
                )
            )
        )
    )
)

# The columns of `_Quoted`, and every field name at every level.
_TOP_LEVEL_NAMES = {
    'a"b',
    "a\\b",
    "a.b",
    "c",
    "d.e",
    "one.flag",
    "two.flag",
    "flag",
    STRUCT,
    ITEMS,
    ROWS,
    WRAPS,
}
_QUOTED_FIELD_NAMES = _TOP_LEVEL_NAMES | {
    "x.y",
    'q"r',
    "e.f",
    'g"h',
    CELLS,
    "k.l",
    LEAF,
    "u.v",
    "w.z",
}

_PATH_KWARGS = {"element_path", "array_path", "map_path", "inner_array_path"}


def _constant_args(tree: ast.AST, is_call: Callable[[ast.Call], bool]) -> set[str]:
    """Return the string constants passed first to the calls *is_call* picks."""
    return {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and is_call(node)
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }


def _keyword_constants(tree: ast.AST, names: set[str]) -> dict[str, set[str]]:
    """Return, per keyword in *names*, the string constants passed for it."""
    found: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if (
                    keyword.arg in names
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, str)
                ):
                    found.setdefault(keyword.arg, set()).add(keyword.value.value)
    return found


def _read_columns(tree: ast.AST) -> set[str]:
    """Return the names in every `read_columns=frozenset({...})` keyword."""
    return {
        element.value
        for node in ast.walk(tree)
        if isinstance(node, ast.keyword)
        and node.arg == "read_columns"
        and isinstance(node.value, ast.Call)
        for arg in node.value.args
        if isinstance(arg, ast.Set)
        for element in arg.elts
        if isinstance(element, ast.Constant) and isinstance(element.value, str)
    }


def _is_f_col(call: ast.Call) -> bool:
    return isinstance(call.func, ast.Attribute) and call.func.attr == "col"


class TestFieldNamesThatNeedEscaping:
    """Names with quotes, backslashes and dots reach Spark as the names they are."""

    @pytest.fixture
    def output(self) -> PipelineOutput:
        spec = extract_model(_Quoted, entry_point=f"{_WIRE}:Quoted")
        return generate_pyspark_modules([spec])

    @pytest.fixture
    def tree(self, output: PipelineOutput) -> ast.AST:
        return ast.parse(output.source[0].content)

    def test_modules_compile(self, output: PipelineOutput) -> None:
        for module in [*output.source, *output.test]:
            compile(module.content, str(module.path), "exec")

    def test_columns_are_written_as_spark_reads_them(self, tree: ast.AST) -> None:
        # The values are what `ast` evaluates the source literals to, so an
        # unescaped quote or backslash would show up here as a different name.
        assert _constant_args(tree, _is_f_col) >= {
            'a"b',
            "a\\b",
            _ticks("a.b"),
            "c",
            _ticks("d.e"),
            _ticks("one.flag"),
            _ticks(STRUCT),
            f"{_ticks(STRUCT)}.{_ticks('x.y')}",
            f'{_ticks(STRUCT)}.q"r',
        }

    def test_every_column_segment_is_a_field_name(self, tree: ast.AST) -> None:
        # A dotted name written without backticks would split into segments
        # that are not field names (`a.b` -> `a`, `b`).
        columns = _constant_args(tree, _is_f_col)

        assert columns
        for column in columns:
            assert set(path_names(column)) <= _QUOTED_FIELD_NAMES, column

    def test_iterated_columns_are_quoted(self, tree: ast.AST) -> None:
        columns = _constant_args(
            tree,
            lambda call: (
                isinstance(call.func, ast.Name)
                and call.func.id in {"array_check", "nested_array_check"}
            ),
        )

        assert columns == {_ticks(ITEMS), _ticks(ROWS), _ticks(WRAPS)}

    def test_element_keys_are_the_plain_names(self, tree: ast.AST) -> None:
        keys = {
            node.slice.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
        }

        assert {"e.f", 'g"h', CELLS, LEAF, "u.v"} <= keys
        assert keys <= _QUOTED_FIELD_NAMES

    def test_read_columns_are_top_level_field_names(self, tree: ast.AST) -> None:
        # A column read is a top-level name, never quoted and never cut at a
        # dot inside the name.
        columns = _read_columns(tree)

        assert {"a.b", "d.e", STRUCT, ITEMS, ROWS} <= columns
        assert columns <= _TOP_LEVEL_NAMES

    def test_schema_lists_every_name_as_it_is(self, tree: ast.AST) -> None:
        names = _constant_args(
            tree,
            lambda call: (
                isinstance(call.func, ast.Name) and call.func.id == "StructField"
            ),
        )

        assert names == _QUOTED_FIELD_NAMES

    def test_test_module_paths_are_quoted(self, output: PipelineOutput) -> None:
        paths = _keyword_constants(ast.parse(output.test[0].content), _PATH_KWARGS)

        assert paths["array_path"] >= {
            _ticks(ITEMS),
            _ticks(ROWS),
            _ticks(WRAPS),
        }
        assert _ticks(CELLS) in paths["inner_array_path"]
        assert _ticks(STRUCT) in paths["element_path"]

    def test_every_test_module_path_reads_back_to_field_names(
        self, output: PipelineOutput
    ) -> None:
        paths = _keyword_constants(ast.parse(output.test[0].content), _PATH_KWARGS)

        for values in paths.values():
            for path in values:
                assert set(path_names(path)) <= _QUOTED_FIELD_NAMES, path

    def test_struct_path_is_the_plain_name(self, output: PipelineOutput) -> None:
        # The harness uses `struct_path` as a dict key, not as a parsed path.
        paths = _keyword_constants(ast.parse(output.test[0].content), {"struct_path"})

        assert paths["struct_path"] == {LEAF}

    def test_model_constraints_name_fields_as_paths(self) -> None:
        spec = extract_model(_Quoted, entry_point=f"{_WIRE}:Quoted")

        _, model_checks = build_checks(spec)

        root = {
            type(check.descriptor): check.descriptor
            for check in model_checks
            if not check.target.segments
        }
        assert root[RequireAnyOf].field_names == ("c", _ticks("d.e"))
        assert root[RadioGroup].field_names == (_ticks("one.flag"), _ticks("two.flag"))
        assert root[RequireIf].field_names == (_ticks("d.e"),)
        assert root[ForbidIf].field_names == ("c",)


# The constraint kinds `_Quoted` leaves out, on names that each need a different
# treatment: a backtick (quoted and doubled), a dot (quoted) and a lone `*`
# (quoted, because Spark reads a bare `*` as every column).
_Flags = min_fields_set(1)(
    forbid_if(["n.um"], FieldEqCondition("x`y", False))(
        require_any_true(
            FieldEqCondition("x`y", True),
            FieldEqCondition("t.u", True),
            FieldEqCondition("*", True),
        )(
            _make(
                "Flags",
                {
                    "x`y": (bool | None, None),
                    "t.u": (bool | None, None),
                    "*": (bool | None, None),
                    "n.um": (int | None, None),
                },
            )
        )
    )
)


class TestEveryModelConstraintOnOddNames:
    """Each descriptor names its fields as path strings, whatever the constraint."""

    @pytest.fixture
    def output(self) -> PipelineOutput:
        return generate_pyspark_modules(
            [extract_model(_Flags, entry_point=f"{_WIRE}:Flags")]
        )

    @pytest.fixture
    def descriptors(self) -> dict[type, Any]:
        spec = extract_model(_Flags, entry_point=f"{_WIRE}:Flags")
        _, model_checks = build_checks(spec)
        return {type(check.descriptor): check for check in model_checks}

    def test_modules_compile(self, output: PipelineOutput) -> None:
        for module in [*output.source, *output.test]:
            compile(module.content, str(module.path), "exec")

    def test_require_any_true_names_its_fields_as_paths(
        self, descriptors: dict[type, Any]
    ) -> None:
        check = descriptors[RequireAnyTrue]

        assert check.descriptor.field_names == ("`x``y`", "`t.u`", "`*`")
        assert check.read_columns == {"x`y", "t.u", "*"}

    def test_min_fields_set_names_its_fields_as_paths(
        self, descriptors: dict[type, Any]
    ) -> None:
        check = descriptors[MinFieldsSet]

        assert check.descriptor.field_names == ("`x``y`", "`t.u`", "`*`", "`n.um`")
        assert check.read_columns == {"x`y", "t.u", "*", "n.um"}

    def test_forbid_if_on_a_non_string_field_names_it_as_a_path(
        self, descriptors: dict[type, Any]
    ) -> None:
        check = descriptors[ForbidIf]

        assert check.descriptor.field_names == ("`n.um`",)
        assert check.read_columns == {"n.um", "x`y"}

    def test_a_lone_star_is_a_column_not_a_wildcard(
        self, output: PipelineOutput
    ) -> None:
        columns = _constant_args(ast.parse(output.source[0].content), _is_f_col)

        assert "`*`" in columns
        assert "*" not in columns

    def test_labels_are_the_path_string(self, output: PipelineOutput) -> None:
        """A name with path syntax shows in backticks, so `a.b` is never ambiguous."""
        labels = _keyword_constants(ast.parse(output.source[0].content), {"field"})

        assert "`n.um`_forbidden" in labels["field"]


class _VarBase(BaseModel):
    shared: str | None = None


_VarA = create_model(
    "VarA",
    __base__=_VarBase,
    __module__=_WIRE,
    **cast("Any", {"kind": (Literal["a"], ...), "x.y": (str, ...)}),
)
_VarB = create_model(
    "VarB",
    __base__=_VarBase,
    __module__=_WIRE,
    **cast("Any", {"kind": (Literal["b"], ...), "z`w": (str, ...)}),
)


class TestUnionExclusivityOnOddNames:
    """A variant field is required in its arm and forbidden in the others."""

    @pytest.fixture
    def output(self) -> PipelineOutput:
        union = Annotated[_VarA | _VarB, Field(discriminator="kind")]
        spec = extract_union("Var", union, entry_point=f"{_WIRE}:Var")
        return generate_pyspark_modules([spec])

    def test_modules_compile(self, output: PipelineOutput) -> None:
        for module in [*output.source, *output.test]:
            compile(module.content, str(module.path), "exec")

    def test_variant_fields_are_columns_in_every_arm(
        self, output: PipelineOutput
    ) -> None:
        columns = _constant_args(ast.parse(output.source[0].content), _is_f_col)

        assert {"`x.y`", "`z``w`"} <= columns

    def test_each_arm_requires_its_field_and_forbids_the_other(
        self, output: PipelineOutput
    ) -> None:
        labels = _keyword_constants(ast.parse(output.source[0].content), {"field"})

        assert {
            "`x.y`_required",
            "`x.y`_forbidden",
            "`z``w`_required",
            "`z``w`_forbidden",
        } <= labels["field"]


class TestMapNamedWithADot:
    """A model constraint on a map's values addresses the map by a quoted path."""

    @pytest.fixture
    def output(self) -> PipelineOutput:
        gem = _constrained("Gem", "gem.a", "gem.b")
        holder = _make("MapHolder", {MAP: (_dict_of(gem), ...)})
        return generate_pyspark_modules(
            [extract_model(holder, entry_point=f"{_WIRE}:MapHolder")]
        )

    def test_modules_compile(self, output: PipelineOutput) -> None:
        for module in [*output.source, *output.test]:
            compile(module.content, str(module.path), "exec")

    def test_map_column_is_quoted(self, output: PipelineOutput) -> None:
        tree = ast.parse(output.source[0].content)

        columns = _constant_args(tree, lambda call: "map" in ast.unparse(call.func))

        assert columns == {_ticks(MAP)}

    def test_map_path_is_quoted(self, output: PipelineOutput) -> None:
        paths = _keyword_constants(ast.parse(output.test[0].content), {"map_path"})

        assert paths == {"map_path": {_ticks(MAP)}}


class TestRequireAnyOfOnAStructWithAnOddName:
    """`require_any_of` names a struct's first required leaf, joined as a path."""

    def test_struct_and_leaf_stay_separate_segments(self) -> None:
        inner = _make("Leafy", {"x.y": (str, ...)})
        holder = _make("Holder", {"p.q": (inner | None, None), "c": (str | None, None)})
        spec = extract_model(
            require_any_of("p.q", "c")(holder), entry_point=f"{_WIRE}:Holder"
        )

        _, model_checks = build_checks(spec)

        (descriptor,) = (
            check.descriptor
            for check in model_checks
            if isinstance(check.descriptor, RequireAnyOf)
        )
        assert descriptor.field_names == ("`p.q`.`x.y`", "c")
        assert [path_names(name) for name in descriptor.field_names] == [
            ("p.q", "x.y"),
            ("c",),
        ]


class WireNamed(BaseModel):
    """Fields whose wire names are not Python identifiers, two of which clash."""

    model_config = ConfigDict(populate_by_name=True)

    at_x: str = Field(alias="@x")
    colon: str = Field(alias="a:b")
    underscore: str = Field(alias="a_b")


class TestWireNamesThatAreNotIdentifiers:
    """Aliases such as `@x` and `a:b` generate modules that compile."""

    @pytest.fixture
    def generated(self) -> GeneratedModule:
        spec = extract_model(WireNamed, entry_point="overture.schema.wire:WireNamed")
        return generate_pyspark_modules([spec]).source[0]

    def test_module_compiles(self, generated: GeneratedModule) -> None:
        compile(generated.content, str(generated.path), "exec")

    def test_each_field_has_its_own_check_function(
        self, generated: GeneratedModule
    ) -> None:
        names = [
            node.name
            for node in ast.parse(generated.content).body
            if isinstance(node, ast.FunctionDef)
            and re.fullmatch(r"_.+_check(_\d+)?", node.name)
        ]
        assert sorted(names) == ["_a_b_check", "_a_b_check_1", "_x_check"]

    def test_checks_keep_the_wire_names(self, generated: GeneratedModule) -> None:
        for wire_name in ("@x", "a:b", "a_b"):
            assert f"field='{wire_name}'" in generated.content
            assert f'F.col("{wire_name}")' in generated.content

    def test_test_module_compiles(self) -> None:
        spec = extract_model(WireNamed, entry_point="overture.schema.wire:WireNamed")

        for module in generate_pyspark_modules([spec]).test:
            compile(module.content, str(module.path), "exec")


class UnicodeNamed(BaseModel):
    """Aliases with non-ASCII characters, two pairs of which clash once sanitized."""

    model_config = ConfigDict(populate_by_name=True)

    superscript: str = Field(alias="x\u00b2")
    ligature: str = Field(alias="\ufb01x")
    plain: str = Field(alias="fix")
    accented: str = Field(alias="caf\u00e9")
    unaccented: str = Field(alias="caf")


class TestWireNamesWithNonAsciiCharacters:
    """Non-ASCII characters never reach a function name, so none can be replaced."""

    @pytest.fixture
    def generated(self) -> GeneratedModule:
        spec = extract_model(
            UnicodeNamed, entry_point="overture.schema.wire:UnicodeNamed"
        )
        return generate_pyspark_modules([spec]).source[0]

    def test_module_compiles(self, generated: GeneratedModule) -> None:
        compile(generated.content, str(generated.path), "exec")

    def test_every_field_keeps_its_own_check_function(
        self, generated: GeneratedModule
    ) -> None:
        # `ast.parse` NFKC-normalizes identifiers, as the interpreter does, so a
        # name that would merge with another one shows up here as a repeat.
        names = [
            node.name
            for node in ast.parse(generated.content).body
            if isinstance(node, ast.FunctionDef)
            and re.fullmatch(r"_.+_check(_\d+)?", node.name)
        ]
        assert sorted(names) == [
            "_caf_check",
            "_caf_check_1",
            "_fix_check",
            "_x_check",
            "_x_check_1",
        ]
        assert all(name.isascii() for name in names)


class TestDivisionAreaGeneration:
    @pytest.fixture
    def generated(self) -> GeneratedModule:
        spec = discover_feature("DivisionArea")
        return generate_pyspark_module(spec)

    def test_generates_valid_python(self, generated: GeneratedModule) -> None:
        ast.parse(generated.content)

    def test_has_builder_function(self, generated: GeneratedModule) -> None:
        assert "def division_area_checks()" in generated.content

    def test_has_schema_constant(self, generated: GeneratedModule) -> None:
        assert "DIVISION_AREA_SCHEMA" in generated.content

    def test_output_path(self, generated: GeneratedModule) -> None:
        assert generated.path.name == "division_area.py"

    def test_checks_cover_expected_fields(self, generated: GeneratedModule) -> None:
        """Generated checks should cover the fields from the hand-written module."""
        content = generated.content
        # Hand-written checks: subtype, class, country, region, require_any_true (is_land, is_territorial), admin_level
        for field in ["subtype", "class", "country", "region"]:
            assert f"field='{field}'" in content, f"Missing check for {field}"

    def test_schema_has_expected_fields(self, generated: GeneratedModule) -> None:
        """Schema should contain all expected DivisionArea fields."""
        content = generated.content
        expected_fields = [
            "id",
            "geometry",
            "bbox",
            "country",
            "version",
            "subtype",
            "class",
            "names",
            "is_land",
            "is_territorial",
            "region",
            "admin_level",
            "division_id",
            "theme",
            "type",
        ]
        for field in expected_fields:
            assert f'"{field}"' in content, f"Missing schema field: {field}"

    def test_uses_bbox_shared_struct(self, generated: GeneratedModule) -> None:
        """Should reference BBOX_STRUCT from _schema_structs (BBox is not a BaseModel)."""
        assert "BBOX_STRUCT" in generated.content

    def test_imports_constraint_expressions(self, generated: GeneratedModule) -> None:
        """Should import constraint expression functions."""
        content = generated.content
        assert (
            "from overture.schema.pyspark.expressions.constraint_expressions import"
            in content
        )

    def test_require_any_true_constraint(self, generated: GeneratedModule) -> None:
        """Should have a require_any_true check for is_land/is_territorial.

        DivisionArea uses `@require_any_true(FieldEqCondition("is_land", True),
        FieldEqCondition("is_territorial", True))` -- at least one flag true,
        both-true allowed (unlike radio_group's exactly-one).
        """
        content = generated.content
        assert "check_require_any_true" in content
        assert "is_land" in content
        assert "is_territorial" in content

    def test_subtype_has_check_enum(self, generated: GeneratedModule) -> None:
        """Subtype (ENUM-kind field) should produce a check_enum with member values."""
        assert "check_enum" in generated.content

    def test_country_uses_check_pattern(self, generated: GeneratedModule) -> None:
        """Country field (required newtype) produces both check_required and check_pattern."""
        assert "check_pattern" in generated.content
        # Bug #1 regression: check_required must not be skipped for required newtype fields.
        # With split checks, each descriptor produces its own function; both must appear.
        assert "check_required" in generated.content

    def test_region_uses_check_pattern(self, generated: GeneratedModule) -> None:
        """Region field produces check_pattern with the region-code label."""
        assert "ISO 3166-2 subdivision code" in generated.content


@pytest.mark.parametrize(
    "class_name,builder_name,schema_name",
    [
        ("DivisionArea", "division_area_checks", "DIVISION_AREA_SCHEMA"),
        ("Division", "division_checks", "DIVISION_SCHEMA"),
        ("DivisionBoundary", "division_boundary_checks", "DIVISION_BOUNDARY_SCHEMA"),
        ("Place", "place_checks", "PLACE_SCHEMA"),
    ],
)
class TestModelFeatureGeneration:
    @pytest.fixture
    def generated(self, class_name: str) -> GeneratedModule:
        spec = discover_feature(class_name)
        return generate_pyspark_module(spec)

    def test_generates_valid_python(
        self,
        generated: GeneratedModule,
        class_name: str,
        builder_name: str,
        schema_name: str,
    ) -> None:
        ast.parse(generated.content)

    def test_has_builder_function(
        self,
        generated: GeneratedModule,
        class_name: str,
        builder_name: str,
        schema_name: str,
    ) -> None:
        assert f"def {builder_name}()" in generated.content

    def test_has_schema_constant(
        self,
        generated: GeneratedModule,
        class_name: str,
        builder_name: str,
        schema_name: str,
    ) -> None:
        assert schema_name in generated.content

    def test_has_shared_bbox_struct(
        self,
        generated: GeneratedModule,
        class_name: str,
        builder_name: str,
        schema_name: str,
    ) -> None:
        assert "BBOX_STRUCT" in generated.content


class TestSegmentGeneration:
    @pytest.fixture
    def generated(self) -> GeneratedModule:
        spec = discover_feature("Segment")
        return generate_pyspark_module(spec)

    def test_generates_valid_python(self, generated: GeneratedModule) -> None:
        ast.parse(generated.content)

    def test_has_builder_and_schema(self, generated: GeneratedModule) -> None:
        assert "def segment_checks()" in generated.content
        assert "SEGMENT_SCHEMA" in generated.content

    def test_has_shared_bbox_struct(self, generated: GeneratedModule) -> None:
        assert "BBOX_STRUCT" in generated.content

    def test_has_variant_conditional_checks(self, generated: GeneratedModule) -> None:
        """Segment has subtype-gated fields using runtime values like 'road'."""
        assert "F.when" in generated.content
        assert "isin" in generated.content
        # Variant values must use the runtime string value, not the enum repr
        assert '"road"' in generated.content or "'road'" in generated.content
        assert "Subtype.ROAD" not in generated.content

    def test_array_discriminator_outside_lambda(
        self, generated: GeneratedModule
    ) -> None:
        """Top-level discriminator must wrap array_check, not appear inside the lambda."""
        # el["subtype"] must never appear — subtype is a top-level column, not an element field
        assert 'el["subtype"]' not in generated.content, (
            'el["subtype"] found — top-level discriminator placed inside array lambda'
        )
        # F.col("subtype") must appear as the discriminator reference
        assert 'F.col("subtype")' in generated.content


def test_cli_writes_pep420_tree(tmp_path: Path) -> None:
    """The CLI writes model and test modules but no `__init__.py` (PEP 420)."""
    spec = extract_model(SimpleModel, entry_point="overture.schema.simple:SimpleModel")
    out = tmp_path / "src"
    test_out = tmp_path / "tests"
    _generate_pyspark([spec], out, test_out)
    assert (out / "overture" / "schema" / "simple" / "simple_model.py").exists()
    assert (
        test_out / "overture" / "schema" / "simple" / "test_simple_model.py"
    ).exists()
    assert not list(out.rglob("__init__.py"))
    assert not list(test_out.rglob("__init__.py"))
