"""Tests for Markdown renderer."""

import re
from collections.abc import Callable
from enum import Enum
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal, NewType, Union, cast

import pytest
from annotated_types import Ge, Interval
from codegen_test_support import (
    EMAIL_STR_SPEC,
    HTTP_URL_SPEC,
    STR_TYPE,
    CommonNames,
    FeatureBase,
    FeatureWithAddress,
    FeatureWithSources,
    Instrument,
    QualifiedFormatKind,
    SimpleModel,
    SourceItem,
    Sources,
    TreeNode,
    Venue,
    make_union_spec,
    spec_for_model,
)
from pydantic import BaseModel, Field, create_model
from typing_extensions import deprecated

from overture.schema.codegen.extraction.examples import ExampleRecord
from overture.schema.codegen.extraction.model_extraction import extract_model
from overture.schema.codegen.extraction.newtype_extraction import extract_newtype
from overture.schema.codegen.extraction.specs import (
    AnnotatedField,
    EnumMemberSpec,
    EnumSpec,
    FieldSpec,
    NumericSpec,
    TypeIdentity,
)
from overture.schema.codegen.extraction.type_analyzer import ConstraintSource
from overture.schema.codegen.extraction.union_extraction import extract_union
from overture.schema.codegen.markdown.link_computation import LinkContext
from overture.schema.codegen.markdown.renderer import (
    _format_constraint,
    _format_example_value,
    _linkify_bare_urls,
    _sanitize_for_table_cell,
    render_enum,
    render_model,
    render_newtype,
    render_numeric_from_specs,
    render_pydantic_type,
)
from overture.schema.codegen.markdown.reverse_references import UsedByEntry, UsedByKind
from overture.schema.system.extension import (
    Extends,
    create_extended_model,
    extends,
    wrap_extension,
)
from overture.schema.system.field_constraint import (
    CountryCodeAlpha2Constraint,
    JsonPointerConstraint,
    UniqueItemsConstraint,
)
from overture.schema.system.model_constraint import no_extra_fields
from overture.schema.system.numeric import int32
from overture.schema.system.ref import Id
from overture.schema.system.string import HexColor, NoWhitespaceString

_FLAT_MEMBER = EnumMemberSpec(name="FLAT", value="flat", description=None)

_ROOF_SHAPE_SPEC = EnumSpec(
    name="RoofShape",
    description="The shape of the roof.",
    members=[_FLAT_MEMBER],
)


class TestSanitizeForTableCell:
    """Tests for _sanitize_for_table_cell."""

    def test_single_line_unchanged(self) -> None:
        """Single-line text passes through unchanged."""
        assert (
            _sanitize_for_table_cell("A simple description.") == "A simple description."
        )

    def test_single_newline_becomes_space(self) -> None:
        """Single newline within a paragraph becomes a space."""
        assert _sanitize_for_table_cell("Line one.\nLine two.") == "Line one. Line two."

    def test_blank_line_becomes_double_br(self) -> None:
        """Blank line (paragraph break) becomes <br/><br/>."""
        assert (
            _sanitize_for_table_cell("Para one.\n\nPara two.")
            == "Para one.<br/><br/>Para two."
        )

    def test_blank_line_with_whitespace(self) -> None:
        """Blank line containing only whitespace is treated as blank."""
        assert (
            _sanitize_for_table_cell("Para one.\n  \nPara two.")
            == "Para one.<br/><br/>Para two."
        )

    def test_multiple_blank_lines_collapsed(self) -> None:
        """Multiple consecutive blank lines collapse to one <br/><br/>."""
        assert _sanitize_for_table_cell("A.\n\n\nB.") == "A.<br/><br/>B."

    def test_pipe_escaped(self) -> None:
        """Pipe characters escaped to avoid breaking table columns."""
        assert _sanitize_for_table_cell("foo | bar") == "foo \\| bar"

    def test_pipe_and_newline_both_handled(self) -> None:
        """Pipes and newlines handled together."""
        assert _sanitize_for_table_cell("a | b\nc | d") == "a \\| b c \\| d"

    def test_strips_leading_trailing_whitespace(self) -> None:
        """Leading/trailing whitespace stripped."""
        assert _sanitize_for_table_cell("  hello  ") == "hello"


class TestLinkifyBareUrls:
    """Tests for _linkify_bare_urls."""

    def test_www_url_gets_linked(self) -> None:
        """www. URLs become Markdown links with https:// href."""
        assert (
            _linkify_bare_urls("see www.example.com for details")
            == "see [www.example.com](https://www.example.com) for details"
        )

    def test_https_url_gets_linked(self) -> None:
        """https:// URLs become self-referencing Markdown links."""
        assert (
            _linkify_bare_urls("see https://example.com/path")
            == "see [https://example.com/path](https://example.com/path)"
        )

    def test_http_url_gets_linked(self) -> None:
        """http:// URLs become self-referencing Markdown links."""
        assert (
            _linkify_bare_urls("see http://example.com")
            == "see [http://example.com](http://example.com)"
        )

    def test_existing_markdown_link_unchanged(self) -> None:
        """URLs already inside [text](url) are left alone."""
        text = "[example](https://example.com)"
        assert _linkify_bare_urls(text) == text

    def test_text_without_urls_unchanged(self) -> None:
        """Plain text passes through unchanged."""
        assert _linkify_bare_urls("no urls here") == "no urls here"

    def test_url_in_parentheses(self) -> None:
        """URL inside sentence parentheses gets linked."""
        result = _linkify_bare_urls("from the OA (www.openaddresses.io) project")
        assert "[www.openaddresses.io](https://www.openaddresses.io)" in result

    def test_trailing_period_excluded(self) -> None:
        """Trailing sentence punctuation is not part of the URL."""
        assert (
            _linkify_bare_urls("found on https://www.wikidata.org/.")
            == "found on [https://www.wikidata.org/](https://www.wikidata.org/)."
        )

    def test_trailing_comma_excluded(self) -> None:
        """Trailing comma is not part of the URL."""
        assert (
            _linkify_bare_urls("see https://example.com, and more")
            == "see [https://example.com](https://example.com), and more"
        )

    def test_url_in_backtick_code_span_unchanged(self) -> None:
        """URLs inside backtick code spans are not linkified."""
        text = "use `https://example.com` as the base"
        assert _linkify_bare_urls(text) == text

    def test_url_in_double_backtick_code_span_unchanged(self) -> None:
        """URLs inside double-backtick code spans are not linkified."""
        text = "use ``https://example.com/path`` as the base"
        assert _linkify_bare_urls(text) == text

    def test_mixed_code_span_and_bare_url(self) -> None:
        """Code-span URLs preserved while bare URLs are linkified."""
        text = "see `https://a.com` and https://b.com"
        result = _linkify_bare_urls(text)
        assert "`https://a.com`" in result
        assert "[https://b.com](https://b.com)" in result


class TestRenderFeatureBasic:
    """Tests for render_model with basic models."""

    def test_renders_title_from_model_name(self) -> None:
        """Should render model name as H1 title."""
        spec = extract_model(SimpleModel)
        result = render_model(spec)

        assert "# SimpleModel" in result

    def test_renders_description_from_docstring(self) -> None:
        """Should render model docstring as description."""

        class DescribedModel(BaseModel):
            """This is the model description."""

            value: int

        spec = extract_model(DescribedModel)
        result = render_model(spec)

        assert "This is the model description." in result

    def test_renders_fields_section(self) -> None:
        """Should include Fields section header."""

        class ModelWithField(BaseModel):
            """Model with a field."""

            name: str

        spec = extract_model(ModelWithField)
        result = render_model(spec)

        assert "## Fields" in result

    def test_renders_field_table_header(self) -> None:
        """Should render field table with proper headers."""

        class ModelWithField(BaseModel):
            """Model with a field."""

            name: str

        spec = extract_model(ModelWithField)
        result = render_model(spec)

        assert "| Name | Type | Description |" in result
        assert "| -----: | :----: | ------------- |" in result


class TestRenderFeatureFieldTable:
    """Tests for field table rendering."""

    def test_renders_required_field(self) -> None:
        """Should render required field without (optional) suffix."""

        class ModelWithRequired(BaseModel):
            """Model with required field."""

            name: str = Field(description="The name")

        spec = extract_model(ModelWithRequired)
        result = render_model(spec)

        assert "| `name` |" in result
        assert "| `string` |" in result
        assert "The name" in result

    def test_renders_optional_field(self) -> None:
        """Should render optional field with (optional) suffix."""

        class ModelWithOptional(BaseModel):
            """Model with optional field."""

            nickname: str | None = Field(None, description="Optional nickname")

        spec = extract_model(ModelWithOptional)
        result = render_model(spec)

        assert "| `nickname` |" in result
        assert "(optional)" in result
        assert "Optional nickname" in result

    def test_renders_typed_fields(self) -> None:
        """Should render field types correctly."""

        class ModelWithTypes(BaseModel):
            """Model with various types."""

            count: int
            price: float
            active: bool

        spec = extract_model(ModelWithTypes)
        result = render_model(spec)

        # Check that fields are present (exact type format may vary)
        assert "`count`" in result
        assert "`price`" in result
        assert "`active`" in result

    def test_multiline_description_sanitized_in_table(self) -> None:
        """Multiline field description rendered with <br/> in table cell."""

        class ModelWithMultilineDesc(BaseModel):
            """Model."""

            name: str = Field(description="First line.\n\nSecond paragraph.")

        spec = extract_model(ModelWithMultilineDesc)
        result = render_model(spec)

        assert "First line.<br/><br/>Second paragraph." in result
        # The table should not be broken by a blank line
        lines = result.splitlines()
        table_start = next(i for i, line in enumerate(lines) if "| Name |" in line)
        for i in range(table_start, len(lines)):
            if lines[i].strip() == "":
                break
            assert lines[i].startswith("|"), f"Table broken at line {i}: {lines[i]}"


class TestRenderFeatureExtensionFields:
    """Extension-contributed fields are visibly tagged in rendered markdown."""

    def test_extension_field_gets_badge(self) -> None:
        class Target(BaseModel):
            """A target model."""

            name: str

        @extends(Target)
        class Ext(BaseModel):
            note: str

        wrapper = wrap_extension("ext", Ext)
        assert wrapper is not None
        extended = create_extended_model(Target, {"ext": wrapper})

        spec = extract_model(extended)
        result = render_model(spec)

        assert "`ext` *(extension)*" in result
        # The native field is untagged.
        assert "`name` *(extension)*" not in result
        assert "| `name` |" in result

    def test_scalar_extension_does_not_render_extends_as_a_constraint(self) -> None:
        """Regression test: a scalar extension's `Extends` metadata must not appear as a
        rendered constraint (it previously leaked its docstring into the Constraints column).
        """

        class Place(BaseModel):
            """A place."""

            name: str

        Capacity = NewType("Capacity", Annotated[int, Field(ge=0), Extends(Place)])
        wrapper = wrap_extension("capacity", Capacity)
        assert wrapper is not None
        extended = create_extended_model(Place, {"capacity": wrapper})

        spec = extract_model(extended)
        result = render_model(spec)

        assert "`capacity` *(extension)*" in result
        assert "Extends" not in result
        assert "non-model extension targets" not in result


class TestRenderFeatureWithThemeType:
    """Tests for rendering Feature-like models with theme/type."""

    def test_renders_theme_and_type_fields(self) -> None:
        """Should render theme and type as Literal fields."""

        class Place(FeatureBase[Literal["places"], Literal["place"]]):
            """A place feature."""

            name: str

        spec = extract_model(Place)
        result = render_model(spec)

        # Theme and type should appear somewhere in output
        assert "places" in result
        assert "place" in result


class TestRenderFeatureLiteralField:
    """Tests for rendering Literal-typed fields."""

    def test_literal_field_renders_as_quoted_value(self) -> None:
        """Literal field should render as quoted string in backticks."""

        class TestFeature(FeatureBase[Literal["test_theme"], Literal["test_type"]]):
            """Test feature."""

            name: str

        spec = extract_model(TestFeature)
        result = render_model(spec)

        assert '| `"test_theme"` |' in result
        assert '| `"test_type"` |' in result


class TestRenderFeatureNewTypeDisplay:
    """Tests for NewType rendering in Markdown."""

    def test_newtype_wrapping_list_renders_name_with_list_qualifier(
        self,
    ) -> None:
        """NewType wrapping a list renders as name with (list, optional)."""

        class Item(BaseModel):
            value: str

        TestSources = NewType(
            "TestSources", Annotated[list[Item], UniqueItemsConstraint()]
        )

        class ModelWithSources(BaseModel):
            """Model with sources."""

            sources: TestSources | None = None

        result = render_model(spec_for_model(ModelWithSources))

        assert "`TestSources`" in result
        assert "(list, optional)" in result

    def test_hex_color_renders_as_newtype_name(self) -> None:
        """HexColor (unregistered NewType) renders as code-formatted name."""

        class ModelWithColor(BaseModel):
            """Model with color."""

            color: HexColor | None = None

        spec = extract_model(ModelWithColor)
        result = render_model(spec)

        assert "`HexColor`" in result
        assert "(optional)" in result

    def test_registered_primitive_renders_through_registry(self) -> None:
        """Registered primitive (int32) renders via registry, not as NewType link."""

        class ModelWithCount(BaseModel):
            """Model with count."""

            count: int32

        spec = extract_model(ModelWithCount)
        result = render_model(spec)

        assert "| `int32` |" in result
        # Should NOT be linked
        assert "](int32.md)" not in result

    def test_plain_str_renders_as_string(self) -> None:
        """Plain str field renders as 'string'."""

        class ModelWithName(BaseModel):
            """Model with name."""

            name: str

        spec = extract_model(ModelWithName)
        result = render_model(spec)

        assert "| `string` |" in result

    def test_enum_renders_as_code_without_context(self) -> None:
        """Enum fields render as inline code without LinkContext."""

        class Status(str, Enum):
            ACTIVE = "active"

        class ModelWithEnum(BaseModel):
            """Model with enum."""

            status: Status

        spec = extract_model(ModelWithEnum)
        result = render_model(spec)

        assert "| `Status` |" in result

    def test_model_field_renders_as_code_without_context(self) -> None:
        """BaseModel field renders as inline code without LinkContext."""

        class Inner(BaseModel):
            value: str

        class Outer(BaseModel):
            """Model with nested model."""

            inner: Inner

        result = render_model(spec_for_model(Outer))

        assert "| `Inner` |" in result


class TestRenderFeatureInlineExpansion:
    """Tests for inline expansion of nested model fields."""

    def test_direct_model_fields_expanded_with_dot_prefix(self) -> None:
        """Direct model field expands sub-fields with dot notation."""
        result = render_model(spec_for_model(FeatureWithAddress))

        assert "| `address.street` |" in result
        assert "| `address.city` |" in result
        assert "| `address.zip_code` |" in result

    def test_list_of_model_fields_expanded_with_bracket_dot_prefix(self) -> None:
        """List-of-model field expands sub-fields with []. notation."""
        result = render_model(spec_for_model(FeatureWithSources))

        assert "| `sources[]` |" in result
        assert "| `sources[].dataset` |" in result

    def test_cycle_detection_prevents_infinite_recursion(self) -> None:
        """Recursive model emits parent row but does not recurse."""
        result = render_model(spec_for_model(TreeNode))

        # The parent field row appears
        assert "| `parent` |" in result
        # But no recursion into parent.label
        assert "parent.label" not in result

    def test_primitive_field_unchanged(self) -> None:
        """Primitive fields produce a single row without expansion."""
        spec = extract_model(SimpleModel)
        result = render_model(spec)

        lines = [line for line in result.splitlines() if "| `name` |" in line]
        assert len(lines) == 1

    def test_parent_row_preserved_before_expansion(self) -> None:
        """The parent field row still appears before expanded sub-fields."""
        result = render_model(spec_for_model(FeatureWithAddress))

        # Parent row for 'address' itself appears
        assert "| `address` |" in result
        # And it appears before the expanded fields
        lines = result.splitlines()
        address_line = next(
            i for i, line in enumerate(lines) if "| `address` |" in line
        )
        street_line = next(
            i for i, line in enumerate(lines) if "| `address.street` |" in line
        )
        assert address_line < street_line


class TestRenderFeatureConstraints:
    """Tests for model-level constraint rendering in feature pages."""

    def test_venue_has_constraints_section(self) -> None:
        """Venue's @require_any_of renders as a Constraints section."""
        spec = extract_model(Venue)
        result = render_model(spec)

        assert "## Constraints" in result
        assert "At least one of `name`, `description` must be set" in result

    def test_constraints_section_between_fields_and_examples(self) -> None:
        """Constraints section appears after Fields, before Examples."""
        spec = extract_model(Venue)
        examples = [ExampleRecord(rows=[("name", "test")])]
        result = render_model(spec, examples=examples)

        lines = result.splitlines()
        fields_line = next(i for i, line in enumerate(lines) if "## Fields" in line)
        constraints_line = next(
            i for i, line in enumerate(lines) if "## Constraints" in line
        )
        examples_line = next(i for i, line in enumerate(lines) if "## Examples" in line)

        assert fields_line < constraints_line < examples_line

    def test_no_constraints_section_without_constraints(self) -> None:
        """Models without model-level constraints omit Constraints section."""

        class Plain(BaseModel):
            """Plain model."""

            name: str

        spec = extract_model(Plain)
        result = render_model(spec)

        assert "## Constraints" not in result

    def test_constraints_section_with_only_no_extra_fields(self) -> None:
        """Model with only @no_extra_fields lists it under Constraints."""

        @no_extra_fields
        class Strict(BaseModel):
            """Strict model."""

            name: str

        spec = extract_model(Strict)
        result = render_model(spec)

        assert (
            "## Constraints\n\n- No fields other than those listed may be present\n"
            in result
        )


class TestRenderFeatureConstraintNotes:
    """Tests for inline constraint notes in field description cells."""

    def test_venue_name_field_includes_constraint_note(self) -> None:
        """Venue's name field description cell includes constraint note in italics."""
        spec = extract_model(Venue)
        result = render_model(spec)

        # Find the row for 'name' field
        lines = result.splitlines()
        name_line = next(line for line in lines if "| `name` |" in line)
        assert "Venue name" in name_line
        assert "*At least one of `name`, `description` must be set*" in name_line
        assert "<br/>" in name_line

    def test_field_with_no_description_gets_constraint_note(self) -> None:
        """Field with no existing description still gets the constraint note."""
        spec = extract_model(Venue)
        result = render_model(spec)

        # description field on Venue has no Field(description=...)
        lines = result.splitlines()
        desc_line = next(line for line in lines if "| `description` |" in line)
        assert "*At least one of `name`, `description` must be set*" in desc_line


class TestRenderFeatureFieldConstraints:
    """Tests for field-level constraint annotation from the field's shape."""

    def test_venue_geometry_shows_allowed_types(self) -> None:
        """Venue's geometry field shows GeometryTypeConstraint as a note."""
        result = render_model(spec_for_model(Venue))

        lines = result.splitlines()
        geo_line = next(line for line in lines if "| `geometry` |" in line)
        assert "*Allowed geometry types: Point, Polygon*" in geo_line

    def test_venue_reference_links_when_context_available(self) -> None:
        """Reference constraint links the target type when LinkContext has the page."""
        ctx = LinkContext(
            page_path=PurePosixPath("music/venue.md"),
            registry={
                TypeIdentity(Instrument, "Instrument"): PurePosixPath(
                    "music/instrument.md"
                )
            },
        )
        result = render_model(spec_for_model(Venue), link_ctx=ctx)

        lines = result.splitlines()
        ref_line = next(line for line in lines if "| `resident_ensemble` |" in line)
        assert "[`Instrument`](instrument.md)" in ref_line
        assert "aggregation, part of" in ref_line

    def test_venue_reference_unlinked_without_context(self) -> None:
        """Reference constraint renders as plain code when no LinkContext."""
        result = render_model(spec_for_model(Venue))

        lines = result.splitlines()
        ref_line = next(line for line in lines if "| `resident_ensemble` |" in line)
        assert "References `Instrument`" in ref_line
        assert "aggregation, part of" in ref_line


class TestRenderFeatureDefaults:
    """A declared default renders as a note in the field's description cell.

    `None` does not: `= None` is how a Pydantic field is declared optional,
    so the `(optional)` qualifier already says what it would.
    """

    @staticmethod
    def _row(result: str, name: str) -> str:
        return next(li for li in result.splitlines() if f"| `{name}` |" in li)

    def test_literal_default_shows_note(self) -> None:
        class ModelWithLevel(BaseModel):
            """Model."""

            level: int = Field(0, description="Z-order.")

        result = render_model(extract_model(ModelWithLevel))
        assert "Z-order.<br/><br/>*Default: `0`*" in self._row(result, "level")

    def test_none_default_shows_no_note(self) -> None:
        class ModelWithOptional(BaseModel):
            """Model."""

            nickname: str | None = Field(None, description="Nickname.")

        result = render_model(extract_model(ModelWithOptional))
        assert "Default" not in self._row(result, "nickname")

    def test_field_without_default_shows_no_note(self) -> None:
        class ModelWithRequired(BaseModel):
            """Model."""

            name: str = Field(description="Name.")

        result = render_model(extract_model(ModelWithRequired))
        assert "Default" not in self._row(result, "name")

    def test_enum_default_shows_member_value(self) -> None:
        class Surface(Enum):
            PAVED = "paved"
            UNPAVED = "unpaved"

        class ModelWithEnumDefault(BaseModel):
            """Model."""

            surface: Surface = Surface.PAVED

        result = render_model(extract_model(ModelWithEnumDefault))
        assert "*Default: `paved`*" in self._row(result, "surface")

    def test_empty_string_default_is_visible(self) -> None:
        class ModelWithEmptyDefault(BaseModel):
            """Model."""

            label: str = ""

        result = render_model(extract_model(ModelWithEmptyDefault))
        assert '*Default: `""`*' in self._row(result, "label")

    def test_nested_field_default_shows_note(self) -> None:
        class Inner(BaseModel):
            """Inner."""

            level: int = 0

        class Outer(BaseModel):
            """Outer."""

            inner: Inner
            inners: list[Inner]

        result = render_model(extract_model(Outer))
        assert "*Default: `0`*" in self._row(result, "inner.level")
        assert "*Default: `0`*" in self._row(result, "inners[].level")

    def test_union_field_default_shows_note(self) -> None:
        spec = make_union_spec(
            annotated_fields=[
                AnnotatedField(
                    field_spec=FieldSpec(
                        name="flag",
                        shape=STR_TYPE,
                        is_required=False,
                        default=False,
                    ),
                    variant_sources=None,
                ),
            ],
        )
        assert "*Default: `false`*" in self._row(render_model(spec), "flag")


class TestRenderFeatureMapConstraints:
    """Tests for map key/value constraint notes in field description cells.

    Mirrors `Sources.license_priority`, whose value bound was previously
    dropped because `all_constraints` stopped at `MapOf`.
    """

    def test_map_value_bound_shows_value_note(self) -> None:
        """A directly-applied map value bound renders as a 'value:' note."""

        class ModelWithMapValueBound(BaseModel):
            """Model with a bounded map value."""

            priorities: dict[str, Annotated[int, Field(ge=0)]] = Field(
                description="Priorities."
            )

        result = render_model(extract_model(ModelWithMapValueBound))
        line = next(li for li in result.splitlines() if "| `priorities` |" in li)
        assert "*value: `≥ 0`*" in line

    def test_map_key_bound_shows_key_note(self) -> None:
        """A directly-applied map key bound renders as a 'key:' note."""

        class ModelWithMapKeyBound(BaseModel):
            """Model with a bounded map key."""

            counts: dict[Annotated[int, Field(ge=1)], str] = Field(
                description="Counts."
            )

        result = render_model(extract_model(ModelWithMapKeyBound))
        line = next(li for li in result.splitlines() if "| `counts` |" in li)
        assert "*key: `≥ 1`*" in line


class TestRenderFeatureMapModelValue:
    """A model-valued map names its value, never a bare `?`.

    `extract_model` resolves the value to a `ModelRef`, the case that
    `resolve_type_name` could not name and silently rendered as `?`.
    """

    def test_model_valued_map_names_the_model(self) -> None:
        class Inner(BaseModel):
            """An inner model."""

            x: int = Field(description="x")

        class Outer(BaseModel):
            """Outer with a model-valued map."""

            by_key: dict[str, Inner] = Field(description="Map to inner models.")

        result = render_model(extract_model(Outer))
        line = next(li for li in result.splitlines() if "| `by_key` |" in li)
        assert "map<string, Inner>" in line
        assert "?" not in line


class TestRenderEnumBasic:
    """Tests for render_enum with simple enums."""

    def test_renders_title_from_enum_name(self) -> None:
        """Should render enum name as H1 title."""
        result = render_enum(_ROOF_SHAPE_SPEC)

        assert "# RoofShape" in result

    def test_renders_description_from_docstring(self) -> None:
        """Should render enum docstring as description."""
        result = render_enum(_ROOF_SHAPE_SPEC)

        assert "The shape of the roof." in result

    def test_renders_values_section(self) -> None:
        """Should include Values section header."""
        result = render_enum(_ROOF_SHAPE_SPEC)

        assert "## Values" in result

    def test_renders_values_as_bullet_list(self) -> None:
        """Should render each value as a bullet point."""
        spec = EnumSpec(
            name="RoofShape",
            description="The shape of the roof.",
            members=[
                EnumMemberSpec(name="FLAT", value="flat", description=None),
                EnumMemberSpec(name="GABLED", value="gabled", description=None),
                EnumMemberSpec(name="DOME", value="dome", description=None),
            ],
        )

        result = render_enum(spec)

        assert "- `flat`" in result
        assert "- `gabled`" in result
        assert "- `dome`" in result


class TestRenderEnumDocumented:
    """Tests for render_enum with DocumentedEnum (per-value descriptions)."""

    def test_renders_member_descriptions(self) -> None:
        """Should render per-value descriptions after the value."""
        spec = EnumSpec(
            name="Side",
            description="The side on which something appears.",
            members=[
                EnumMemberSpec(
                    name="LEFT", value="left", description="On the left side"
                ),
                EnumMemberSpec(
                    name="RIGHT", value="right", description="On the right side"
                ),
            ],
        )

        result = render_enum(spec)

        assert "- `left` - On the left side" in result
        assert "- `right` - On the right side" in result

    def test_renders_mixed_documented_undocumented(self) -> None:
        """Should handle mix of documented and undocumented members."""
        spec = EnumSpec(
            name="ConnectionState",
            description="Connection states.",
            members=[
                EnumMemberSpec(name="CONNECTED", value="connected", description=None),
                EnumMemberSpec(
                    name="QUIESCING",
                    value="quiescing",
                    description="Gracefully shutting down",
                ),
            ],
        )

        result = render_enum(spec)

        # Undocumented: just the value
        assert "- `connected`" in result
        # Documented: value + description
        assert "- `quiescing` - Gracefully shutting down" in result


class TestRenderEnumNoDescription:
    """Tests for enums without class docstrings."""

    def test_enum_without_description(self) -> None:
        """Should render enum without description section when None."""
        spec = EnumSpec(
            name="SimpleEnum",
            description=None,
            members=[
                EnumMemberSpec(name="A", value="a", description=None),
                EnumMemberSpec(name="B", value="b", description=None),
            ],
        )

        result = render_enum(spec)

        # Should still have title and values
        assert "# SimpleEnum" in result
        assert "## Values" in result
        assert "- `a`" in result
        assert "- `b`" in result
        # Should not have empty lines where description would be
        lines = result.strip().split("\n")
        # Title should be followed by blank line then Values header
        assert lines[0] == "# SimpleEnum"


class TestRenderNewType:
    """Tests for render_newtype."""

    def test_renders_title(self) -> None:
        """Should render NewType name as H1 title."""
        spec = extract_newtype(HexColor)
        result = render_newtype(spec)

        assert "# HexColor" in result

    def test_renders_underlying_type(self) -> None:
        """Should show the resolved underlying type below the description."""
        spec = extract_newtype(HexColor)
        result = render_newtype(spec)

        assert "# HexColor\n" in result
        assert "Underlying type: `string`" in result

    def test_renders_constraints(self) -> None:
        """Should render constraints section with description and pattern."""
        spec = extract_newtype(HexColor)
        result = render_newtype(spec)

        assert "## Constraints" in result
        assert "Allows only hexadecimal color codes" in result
        assert "`HexColorConstraint`" in result
        assert "pattern:" in result

    def test_renders_id_with_provenance_without_link(self) -> None:
        """Id page shows constraints without provenance links when no context."""
        spec = extract_newtype(Id)
        result = render_newtype(spec)

        assert "# Id" in result
        assert "NoWhitespaceConstraint" in result
        # No link without LinkContext
        assert "no_whitespace_string.md" not in result

    def test_builtin_underlying_type_not_linked(self) -> None:
        """Built-in underlying type (string) stays in plain backticks."""
        spec = extract_newtype(HexColor)
        result = render_newtype(spec)

        assert "Underlying type: `string`" in result

    def test_list_model_underlying_type_without_context(self) -> None:
        """List-of-model underlying type renders without link when no context."""
        spec = extract_newtype(Sources)
        result = render_newtype(spec)

        assert "Underlying type: `list<SourceItem>`" in result

    def test_dict_underlying_types_without_context(self) -> None:
        """Dict key/value NewTypes render without links when no context."""
        spec = extract_newtype(CommonNames)
        result = render_newtype(spec)

        assert "map<LanguageTag, StrippedString>" in result


class TestPlacementAwareLinks:
    """Tests for rendering with LinkContext for cross-directory links."""

    def test_feature_links_to_shared_type_via_registry(self) -> None:
        """Feature in theme subdir links to shared type in types/ dir."""

        class ModelWithColor(BaseModel):
            """Model with color."""

            color: HexColor | None = None

        spec = extract_model(ModelWithColor)
        page_path = PurePosixPath("buildings/building/building.md")
        ctx = LinkContext(
            page_path,
            {
                TypeIdentity(HexColor, "HexColor"): PurePosixPath(
                    "types/strings/hex_color.md"
                )
            },
        )

        result = render_model(spec, link_ctx=ctx)

        assert "[`HexColor`](../../types/strings/hex_color.md)" in result

    def test_feature_links_to_theme_level_type(self) -> None:
        """Feature in subdir links to type at theme level."""

        class RoofShape(str, Enum):
            FLAT = "flat"

        class ModelWithRoof(BaseModel):
            """Model with roof."""

            roof: RoofShape

        spec = extract_model(ModelWithRoof)
        page_path = PurePosixPath("buildings/building/building.md")
        ctx = LinkContext(
            page_path,
            {
                TypeIdentity(RoofShape, "RoofShape"): PurePosixPath(
                    "buildings/roof_shape.md"
                )
            },
        )

        result = render_model(spec, link_ctx=ctx)

        assert "[`RoofShape`](../roof_shape.md)" in result

    def test_feature_links_to_sibling_in_same_subdir(self) -> None:
        """Feature links to type in its own subdirectory."""

        class BuildingClass(str, Enum):
            RESIDENTIAL = "residential"

        class ModelWithClass(BaseModel):
            """Model."""

            building_class: BuildingClass

        spec = extract_model(ModelWithClass)
        page_path = PurePosixPath("buildings/building/building.md")
        ctx = LinkContext(
            page_path,
            {
                TypeIdentity(BuildingClass, "BuildingClass"): PurePosixPath(
                    "buildings/building/building_class.md"
                )
            },
        )

        result = render_model(spec, link_ctx=ctx)

        assert "[`BuildingClass`](building_class.md)" in result

    def test_without_context_renders_as_code(self) -> None:
        """Without LinkContext, types render as inline code (no link)."""

        class ModelWithColor(BaseModel):
            """Model with color."""

            color: HexColor | None = None

        spec = extract_model(ModelWithColor)
        result = render_model(spec)

        assert "`HexColor`" in result
        assert "hex_color.md" not in result

    def test_newtype_underlying_type_linked_via_registry(self) -> None:
        """NewType header links underlying model type through placement registry."""
        spec = extract_newtype(Sources)
        page_path = PurePosixPath("types/references/sources.md")
        ctx = LinkContext(
            page_path,
            {
                TypeIdentity(SourceItem, "SourceItem"): PurePosixPath(
                    "types/references/source_item.md"
                )
            },
        )

        result = render_newtype(spec, link_ctx=ctx)

        assert "[`SourceItem`](source_item.md)" in result

    def test_newtype_underlying_type_not_linked_when_absent(self) -> None:
        """Underlying type stays backtick-only when missing from registry."""
        spec = extract_newtype(Sources)
        page_path = PurePosixPath("types/references/sources.md")
        ctx = LinkContext(page_path, {})

        result = render_newtype(spec, link_ctx=ctx)

        assert "`list<SourceItem>`" in result
        assert "[`SourceItem`]" not in result

    def test_newtype_provenance_link_uses_registry(self) -> None:
        """NewType provenance links resolve through placement registry."""
        spec = extract_newtype(Id)
        page_path = PurePosixPath("types/references/id.md")
        registry = {
            TypeIdentity(NoWhitespaceString, "NoWhitespaceString"): PurePosixPath(
                "types/strings/no_whitespace_string.md"
            ),
        }
        ctx = LinkContext(page_path, registry)

        result = render_newtype(spec, link_ctx=ctx)

        assert "../strings/no_whitespace_string.md" in result


class TestFormatExampleValue:
    """Tests for _format_example_value."""

    def test_none_renders_as_null(self) -> None:
        """None renders as backtick-quoted null."""

        assert _format_example_value(None) == "`null`"

    def test_string_null_renders_with_backticks(self) -> None:
        """String 'null' renders as a backtick-wrapped string."""

        assert _format_example_value("null") == "`null`"

    def test_bool_true_renders_lowercase(self) -> None:
        """Boolean True renders as backtick-quoted lowercase true."""

        assert _format_example_value(True) == "`true`"

    def test_bool_false_renders_lowercase(self) -> None:
        """Boolean False renders as backtick-quoted lowercase false."""

        assert _format_example_value(False) == "`false`"

    def test_empty_string_renders_empty(self) -> None:
        """Empty string renders as empty string."""

        assert _format_example_value("") == ""

    def test_short_string_has_backticks(self) -> None:
        """Non-empty strings render with backticks."""

        assert _format_example_value("OpenStreetMap") == "`OpenStreetMap`"

    def test_long_string_truncated(self) -> None:
        """Strings longer than 100 chars are truncated with ellipsis."""

        long = "x" * 150
        result = _format_example_value(long)
        assert result == f"`{'x' * 97}...`"
        assert len(result) == 100 + 2  # 100 content + 2 backticks

    def test_integer_has_backticks(self) -> None:
        """Integers render with backticks."""

        assert _format_example_value(42) == "`42`"
        assert _format_example_value(0) == "`0`"
        assert _format_example_value(-17) == "`-17`"

    def test_int_enum_member_renders_value(self) -> None:
        """An `(int, Enum)` member renders its value, not `Class.MEMBER`."""

        class Level(int, Enum):
            ONE = 1

        assert _format_example_value(Level.ONE) == "`1`"

    def test_float_has_backticks(self) -> None:
        """Floats render with backticks."""

        assert _format_example_value(3.14) == "`3.14`"
        assert _format_example_value(-2.5) == "`-2.5`"

    def test_list_renders_comma_separated(self) -> None:
        """Lists render as backtick-wrapped comma-separated values."""

        assert _format_example_value([1, 2, 3]) == "`[1, 2, 3]`"
        assert _format_example_value(["a", "b"]) == '`["a", "b"]`'
        assert _format_example_value([]) == "`[]`"

    def test_long_list_truncated(self) -> None:
        """Lists longer than truncation limit are truncated with ellipsis."""
        long_list = list(range(200))
        result = _format_example_value(long_list)
        assert result.startswith("`[0, 1, 2,")
        assert result.endswith("...`")
        inner = result[1:-1]  # strip backticks
        assert len(inner) <= 100

    def test_long_dict_truncated(self) -> None:
        """Dicts longer than truncation limit are truncated with ellipsis."""
        long_dict = {f"key_{i}": f"value_{i}" for i in range(50)}
        result = _format_example_value(long_dict)
        assert result.startswith('`{"key_0":')
        assert result.endswith("...`")
        inner = result[1:-1]
        assert len(inner) <= 100

    def test_pipe_character_not_escaped_in_backticks(self) -> None:
        """Pipe characters need no escaping inside backticks."""

        assert _format_example_value("foo|bar") == "`foo|bar`"
        assert _format_example_value("a|b|c") == "`a|b|c`"


class TestRenderFeatureWithExamples:
    """Tests for render_model with examples support."""

    def test_accepts_examples_parameter(self) -> None:
        """render_model accepts examples parameter."""
        spec = extract_model(SimpleModel)
        examples = [ExampleRecord(rows=[("name", "test")])]

        # Should not raise
        result = render_model(spec, examples=examples)
        assert "# SimpleModel" in result

    def test_renders_single_example_without_heading(self) -> None:
        """Single example renders without 'Example 1' heading."""

        class ModelWithCount(BaseModel):
            """A simple model."""

            name: str
            count: int

        spec = extract_model(ModelWithCount)
        examples = [ExampleRecord(rows=[("name", "test"), ("count", 42)])]

        result = render_model(spec, examples=examples)
        assert "## Examples" in result
        assert "| Column | Value |" in result
        assert "| `name` | `test` |" in result
        assert "| `count` | `42` |" in result
        # Should NOT have "Example 1" heading
        assert "### Example 1" not in result

    def test_enum_example_value_renders_member_value(self) -> None:
        """A validated example holds enum members; the table shows their values."""
        spec = extract_model(SimpleModel)
        examples = [ExampleRecord(rows=[("name", QualifiedFormatKind.SMALL)])]

        result = render_model(spec, examples=examples)
        assert "| `name` | `small` |" in result

    def test_renders_multiple_examples_with_headings(self) -> None:
        """Multiple examples render with 'Example N' headings."""
        spec = extract_model(SimpleModel)
        examples = [
            ExampleRecord(rows=[("name", "first")]),
            ExampleRecord(rows=[("name", "second")]),
        ]

        result = render_model(spec, examples=examples)
        assert "## Examples" in result
        assert "### Example 1" in result
        assert "### Example 2" in result
        assert "| `name` | `first` |" in result
        assert "| `name` | `second` |" in result

    def test_formats_example_values(self) -> None:
        """Example values are formatted using _format_example_value."""

        class TestModel(BaseModel):
            """Test model."""

            text: str
            count: int
            active: bool
            optional: str | None

        spec = extract_model(TestModel)
        examples = [
            ExampleRecord(
                rows=[
                    ("text", "hello"),
                    ("count", 42),
                    ("active", True),
                    ("optional", None),
                ]
            )
        ]

        result = render_model(spec, examples=examples)
        # String with backticks
        assert "| `text` | `hello` |" in result
        # Number with backticks
        assert "| `count` | `42` |" in result
        # Boolean with backticks, lowercase
        assert "| `active` | `true` |" in result
        # None as null
        assert "| `optional` | `null` |" in result

    def test_no_examples_omits_section(self) -> None:
        """When examples is None, Examples section is not rendered."""
        spec = extract_model(SimpleModel)
        result = render_model(spec, examples=None)

        assert "## Examples" not in result

    def test_empty_examples_list_omits_section(self) -> None:
        """When examples is empty list, Examples section is not rendered."""
        spec = extract_model(SimpleModel)
        result = render_model(spec, examples=[])

        assert "## Examples" not in result


class TestRenderNumericPage:
    """Tests for the aggregate numeric types page."""

    def test_contains_title(self, numeric_markdown: str) -> None:
        assert "# Numeric Types" in numeric_markdown

    def test_contains_signed_integers(self, numeric_markdown: str) -> None:
        assert "| `int8` |" in numeric_markdown
        assert "| `int16` |" in numeric_markdown
        assert "| `int32` |" in numeric_markdown
        assert "| `int64` |" in numeric_markdown

    def test_contains_unsigned_integers(self, numeric_markdown: str) -> None:
        assert "| `uint8` |" in numeric_markdown
        assert "| `uint16` |" in numeric_markdown
        assert "| `uint32` |" in numeric_markdown

    def test_contains_floats(self, numeric_markdown: str) -> None:
        assert "| `float32` |" in numeric_markdown
        assert "| `float64` |" in numeric_markdown

    def test_ranges_match_schema_constraints(self, numeric_markdown: str) -> None:
        """Range strings derive from ge/le constraints in the schema."""
        assert "-128 to 127" in numeric_markdown
        assert "-32,768 to 32,767" in numeric_markdown
        assert "-2,147,483,648 to 2,147,483,647" in numeric_markdown
        assert "-2^63 to 2^63-1" in numeric_markdown
        assert "0 to 255" in numeric_markdown
        assert "0 to 65,535" in numeric_markdown
        assert "0 to 4,294,967,295" in numeric_markdown

    def test_descriptions_from_docstrings(self, numeric_markdown: str) -> None:
        """Descriptions derive from first line of NewType docstrings."""
        assert "Portable 8-bit signed integer." in numeric_markdown
        assert "Portable 16-bit unsigned integer." in numeric_markdown
        assert "Portable IEEE 32-bit floating point number." in numeric_markdown

    def test_float_precision(self, numeric_markdown: str) -> None:
        """Float entries show IEEE 754 precision."""
        assert "~7 decimal digits" in numeric_markdown
        assert "~15 decimal digits" in numeric_markdown

    def test_pipe_in_description_escaped(self) -> None:
        """Pipe characters in numeric type descriptions are escaped."""
        specs = [
            NumericSpec(
                name="int8",
                description="Range: -128 | 127",
                bounds=Interval(ge=-128, le=127),
            ),
        ]
        result = render_numeric_from_specs(specs)
        assert "Range: -128 \\| 127" in result


class TestRenderGeometryPage:
    """Tests for the aggregate geometry page."""

    def test_contains_title(self, geometry_markdown: str) -> None:
        assert "# Geometry Types" in geometry_markdown

    def test_contains_geometry_types(self, geometry_markdown: str) -> None:
        assert "Geometry" in geometry_markdown
        assert "BBox" in geometry_markdown
        assert "GeometryType" in geometry_markdown

    def test_lists_geometry_type_values(self, geometry_markdown: str) -> None:
        assert "`point`" in geometry_markdown or "`POINT`" in geometry_markdown


class TestRenderUnionTemplate:
    """Tests for UnionSpec template rendering with synthetic specs."""

    def test_shared_fields_have_no_variant_tag(self) -> None:
        """Shared fields render without variant annotation."""
        spec = make_union_spec(
            description="A test union.",
            annotated_fields=[
                AnnotatedField(
                    field_spec=FieldSpec(
                        name="id",
                        shape=STR_TYPE,
                        description="ID",
                        is_required=True,
                    ),
                    variant_sources=None,
                ),
            ],
        )
        result = render_model(spec)
        assert "| `id` |" in result
        assert "*(" not in result  # no variant tag

    def test_variant_fields_have_inline_tag(self) -> None:
        """Variant-specific fields get *(Variant)* tag."""

        class RoadSegment(BaseModel):
            pass

        spec = make_union_spec(
            name="Segment",
            annotated_fields=[
                AnnotatedField(
                    field_spec=FieldSpec(
                        name="speed_limit",
                        shape=STR_TYPE,
                        description=None,
                        is_required=False,
                    ),
                    variant_sources=(RoadSegment,),
                ),
            ],
        )
        result = render_model(spec)
        assert "| `speed_limit` *(Road)* |" in result


class TestFormatConstraintDisplay:
    """Tests for FieldConstraint display with on-demand description/pattern extraction."""

    def test_description_and_pattern(self) -> None:
        """Constraint with docstring and pattern renders both."""
        cs = ConstraintSource(
            source_ref=None, source_name=None, constraint=CountryCodeAlpha2Constraint()
        )
        result = _format_constraint(cs, None)
        assert "Allows only ISO 3166-1 alpha-2 country codes." in result.display
        assert "`CountryCodeAlpha2Constraint`" in result.display
        assert "pattern: `^[A-Z]{2}$`" in result.display

    def test_description_without_pattern(self) -> None:
        """Constraint with docstring but no pattern renders description only."""
        cs = ConstraintSource(
            source_ref=None, source_name=None, constraint=JsonPointerConstraint()
        )
        result = _format_constraint(cs, None)
        assert "Allows only valid JSON Pointer values (RFC 6901)." in result.display
        assert "`JsonPointerConstraint`" in result.display
        assert "pattern" not in result.display

    def test_no_description_falls_through(self) -> None:
        """Plain string metadata has no docstring and falls through."""
        cs = ConstraintSource(
            source_ref=None, source_name=None, constraint="plain string metadata"
        )
        result = _format_constraint(cs, None)
        assert result.display == "`plain string metadata`"

    def test_annotated_types_uses_operator_notation_not_docstring(self) -> None:
        """annotated-types constraints use operator notation, not their __doc__."""
        cs = ConstraintSource(source_ref=None, source_name=None, constraint=Ge(ge=0))
        result = _format_constraint(cs, None)
        assert result.display == "`≥ 0`"
        assert "Ge(ge=x)" not in result.display

    def test_constraint_class_not_linked(self) -> None:
        """Constraint class name stays in backticks (no pages generated for constraints)."""
        cs = ConstraintSource(
            source_ref=None, source_name=None, constraint=CountryCodeAlpha2Constraint()
        )
        result = _format_constraint(cs, None)
        assert "`CountryCodeAlpha2Constraint`" in result.display
        assert "[`CountryCodeAlpha2Constraint`](" not in result.display


def _model_spec() -> object:
    return extract_model(SimpleModel)


def _enum_spec() -> object:
    return _ROOF_SHAPE_SPEC


def _newtype_spec() -> object:
    return extract_newtype(HexColor)


_USED_BY_CASES = [
    pytest.param(_model_spec, render_model, id="feature"),
    pytest.param(_enum_spec, render_enum, id="enum"),
    pytest.param(_newtype_spec, render_newtype, id="newtype"),
]


class TestUsedByRendering:
    """Tests for rendering 'Used By' section across all render functions."""

    @pytest.mark.parametrize(("spec_factory", "render_fn"), _USED_BY_CASES)
    def test_entries_render_without_links_when_no_context(
        self,
        spec_factory: Callable[[], object],
        render_fn: Callable[..., str],
    ) -> None:
        """Without LinkContext, 'Used By' entries render as inline code."""
        _building = object()
        _building_id = object()
        used_by = [
            UsedByEntry(
                identity=TypeIdentity(_building, "Building"), kind=UsedByKind.MODEL
            ),
            UsedByEntry(
                identity=TypeIdentity(_building_id, "BuildingId"),
                kind=UsedByKind.NEWTYPE,
            ),
        ]

        result = render_fn(spec_factory(), used_by=used_by)

        assert "## Used By" in result
        assert "- `Building`" in result
        assert "- `BuildingId`" in result

    @pytest.mark.parametrize(
        ("spec_factory", "render_fn", "page_path", "expected_link"),
        [
            pytest.param(
                _model_spec,
                render_model,
                PurePosixPath("types/strings/hex_color.md"),
                "../../buildings/building/building.md",
                id="feature",
            ),
            pytest.param(
                _enum_spec,
                render_enum,
                PurePosixPath("buildings/roof_shape.md"),
                "building/building.md",
                id="enum",
            ),
            pytest.param(
                _newtype_spec,
                render_newtype,
                PurePosixPath("types/strings/hex_color.md"),
                "../../buildings/building/building.md",
                id="newtype",
            ),
        ],
    )
    def test_link_context_uses_registry(
        self,
        spec_factory: Callable[[], object],
        render_fn: Callable[..., str],
        page_path: PurePosixPath,
        expected_link: str,
    ) -> None:
        """Used-by entries resolve links through placement registry."""
        _building = object()
        _building_identity = TypeIdentity(_building, "Building")
        registry = {
            _building_identity: PurePosixPath("buildings/building/building.md"),
        }
        ctx = LinkContext(page_path, registry)
        used_by = [UsedByEntry(identity=_building_identity, kind=UsedByKind.MODEL)]

        result = render_fn(spec_factory(), link_ctx=ctx, used_by=used_by)

        assert "## Used By" in result
        assert f"[`Building`]({expected_link})" in result

    @pytest.mark.parametrize(("spec_factory", "render_fn"), _USED_BY_CASES)
    def test_no_used_by_omits_section(
        self,
        spec_factory: Callable[[], object],
        render_fn: Callable[..., str],
    ) -> None:
        """When used_by is None, 'Used By' section is not rendered."""
        result = render_fn(spec_factory(), used_by=None)

        assert "## Used By" not in result

    @pytest.mark.parametrize(("spec_factory", "render_fn"), _USED_BY_CASES)
    def test_empty_used_by_omits_section(
        self,
        spec_factory: Callable[[], object],
        render_fn: Callable[..., str],
    ) -> None:
        """When used_by is empty list, 'Used By' section is not rendered."""
        result = render_fn(spec_factory(), used_by=[])

        assert "## Used By" not in result


class TestRenderPydanticType:
    """Tests for render_pydantic_type."""

    def test_heading_is_pascal_case(self) -> None:
        result = render_pydantic_type(HTTP_URL_SPEC)
        assert result.startswith("# HttpUrl\n")

    def test_description_rendered(self) -> None:
        result = render_pydantic_type(HTTP_URL_SPEC)
        assert "A type that will accept any http or https URL." in result

    def test_no_description_omits_paragraph(self) -> None:
        result = render_pydantic_type(EMAIL_STR_SPEC)
        lines = result.strip().split("\n")
        assert lines[0] == "# EmailStr"

    def test_pydantic_docs_link(self) -> None:
        result = render_pydantic_type(HTTP_URL_SPEC)
        assert (
            "https://docs.pydantic.dev/latest/api/networks/#pydantic.networks.HttpUrl"
            in result
        )

    def test_used_by_section(self) -> None:
        place_cls = type("Place", (), {})
        place_id = TypeIdentity(place_cls, "Place")
        used_by = [UsedByEntry(place_id, UsedByKind.MODEL)]
        ctx = LinkContext(
            page_path=PurePosixPath("pydantic/networks/http_url.md"),
            registry={place_id: PurePosixPath("places/place/place.md")},
        )
        result = render_pydantic_type(HTTP_URL_SPEC, link_ctx=ctx, used_by=used_by)
        assert "## Used By" in result
        assert "Place" in result


class TestRenderFeatureDeprecation:
    """Tests for deprecation rendering.

    One deprecated field and one deprecated model, defined locally so
    neither reaches the published schema. Each positive assertion is
    paired with a control on an undeprecated sibling field or model, so
    the undeprecated case renders unchanged.
    """

    def test_field_with_deprecation_message_renders_note_and_tag(self) -> None:
        """A `Field(deprecated="...")` field gets the note and the `(deprecated)` tag."""

        class ModelWithDeprecatedField(BaseModel):
            """Model with one deprecated field and one current field."""

            old_field: str | None = Field(
                default=None,
                deprecated="Use `new_field` instead. Deprecated in v1.18.0.",
            )
            new_field: str | None = Field(default=None, description="The replacement.")

        spec = extract_model(ModelWithDeprecatedField)
        result = render_model(spec)

        lines = result.splitlines()
        old_line = next(line for line in lines if "| `old_field` |" in line)
        new_line = next(line for line in lines if "| `new_field` |" in line)

        assert "(optional, deprecated)" in old_line
        assert (
            "**Deprecated:** Use `new_field` instead. Deprecated in v1.18.0."
            in old_line
        )
        # Control: the current field gets neither the tag nor a note.
        assert "deprecated" not in new_line
        assert "Deprecated" not in new_line

    def test_bare_deprecated_true_renders_generic_message(self) -> None:
        """`deprecated=True` with no message still renders a note, not silence."""

        class ModelWithBareDeprecation(BaseModel):
            """Model with a bare-flagged deprecated field."""

            old_field: str | None = Field(default=None, deprecated=True)

        spec = extract_model(ModelWithBareDeprecation)
        result = render_model(spec)

        lines = result.splitlines()
        old_line = next(line for line in lines if "| `old_field` |" in line)

        assert "(optional, deprecated)" in old_line
        assert "**Deprecated:** This field is deprecated." in old_line

    def test_deprecated_model_renders_banner(self) -> None:
        """A `@deprecated(...)`-decorated model renders a banner at the page top.

        Docusaurus renders the generated reference, so the banner is an
        admonition. Blank lines inside the directive keep Prettier from
        collapsing it into invalid syntax.
        """

        @deprecated("Use `NewFeature` instead. Deprecated in v1.18.0.")
        class OldFeature(BaseModel):
            """An old feature, kept only to be deprecated."""

            name: str

        spec = extract_model(OldFeature)
        result = render_model(spec)

        assert (
            ":::warning[Deprecated]\n\n"
            "Use `NewFeature` instead. Deprecated in v1.18.0.\n\n"
            ":::" in result
        )
        # The banner precedes the docstring description.
        banner_idx = result.index(":::warning[Deprecated]")
        description_idx = result.index("An old feature, kept only to be deprecated.")
        assert banner_idx < description_idx

    def test_current_model_renders_no_banner(self) -> None:
        """The control: an undeprecated model gets no banner at all."""

        class CurrentFeature(BaseModel):
            """A current feature."""

            name: str

        spec = extract_model(CurrentFeature)
        result = render_model(spec)

        assert ":::warning[Deprecated]" not in result
        assert "Deprecated" not in result

    def test_deprecation_message_is_sanitized_for_the_table_cell(self) -> None:
        """A message with a pipe or newlines cannot break the row it sits in.

        The message goes through the same sanitizer as descriptions: pipes are
        escaped, a single newline unwraps to a space, and a paragraph break
        becomes `<br/><br/>`. Inline Markdown passes through, as it does in
        descriptions, so a backticked replacement name still renders as code.
        """

        class ModelWithUnsafeMessage(BaseModel):
            """Model whose deprecation message would break a table cell."""

            old_field: str | None = Field(
                default=None,
                deprecated="Use `a|b` instead\nof this.\n\nGone in v2.",
            )

        result = render_model(extract_model(ModelWithUnsafeMessage))

        old_line = next(
            line for line in result.splitlines() if "| `old_field` |" in line
        )
        assert (
            "**Deprecated:** Use `a\\|b` instead of this.<br/><br/>Gone in v2."
            in old_line
        )
        # Escaped pipes only: the row still has exactly four cell delimiters.
        assert old_line.replace("\\|", "").count("|") == 4


class TestRenderUnionMemberBanner:
    """A deprecated union member is announced on the union's page."""

    def test_each_deprecated_member_gets_a_banner_naming_it(self) -> None:
        """One admonition per deprecated member, above the union's description."""

        class ShapeBase(BaseModel):
            kind: str

        @deprecated("Use `Disc` instead.")
        class CircleShape(ShapeBase):
            kind: Literal["circle"]

        @deprecated("Use `Rect` instead.")
        class SquareShape(ShapeBase):
            kind: Literal["square"]

        class TriangleShape(ShapeBase):
            kind: Literal["triangle"]

        union = Annotated[
            CircleShape | SquareShape | TriangleShape,
            Field(description="Any shape."),
        ]

        result = render_model(extract_union("Shape", union))

        assert result.count(":::warning[") == 2
        circle = ":::warning[Deprecated: CircleShape]\n\nUse `Disc` instead.\n\n:::"
        square = ":::warning[Deprecated: SquareShape]\n\nUse `Rect` instead.\n\n:::"
        assert result.index(circle) < result.index(square) < result.index("Any shape.")

    def test_deprecated_common_base_banners_no_member(self) -> None:
        """Members of a deprecated base are not deprecated, so nothing is announced."""

        @deprecated("Gone.")
        class ShapeBase(BaseModel):
            kind: str

        with pytest.warns(DeprecationWarning):

            class CircleShape(ShapeBase):
                kind: Literal["circle"]

        with pytest.warns(DeprecationWarning):

            class SquareShape(ShapeBase):
                kind: Literal["square"]

        union = Annotated[CircleShape | SquareShape, Field()]

        assert ":::warning" not in render_model(extract_union("Shape", union))


class _ShapeBase(BaseModel):
    """Common base for the deprecation union fixtures."""

    kind: str


def _shape_member(
    class_name: str, kind: str, deprecation: str | None
) -> type[_ShapeBase]:
    """Build a union member declaring `width`, deprecated with *deprecation*."""
    width = (
        Field(default=None)
        if deprecation is None
        else Field(default=None, deprecated=deprecation)
    )
    member = type(
        class_name,
        (_ShapeBase,),
        {
            "__annotations__": {"kind": Literal[kind], "width": float | None},
            "width": width,
        },
    )
    return cast(type[_ShapeBase], member)


def _render_union_rows(members: list[type[BaseModel]]) -> list[str]:
    """Render the union of *members* as `Shape` and return its field-table rows."""
    # Built at runtime from *members*, so mypy cannot see it as a type form.
    union = cast(Any, Annotated[Union[tuple(members)], Field()])  # noqa: UP007
    result = render_model(extract_union("Shape", union))
    return [line for line in result.splitlines() if line.startswith("| `")]


def _tagged_rows(members: list[type[BaseModel]], field: str) -> dict[str, str]:
    """Map each variant-tagged row for *field* to its line, keyed by the tag."""
    rows = {}
    for line in _render_union_rows(members):
        match = re.match(rf"\| `{field}` \*\(([^)]*)\)\* \|", line)
        if match:
            rows[match.group(1)] = line
    return rows


def _width_rows(members: list[type[_ShapeBase]]) -> dict[str, str]:
    """Map each variant-tagged `width` row to its line, keyed by the tag."""
    return _tagged_rows(list(members), "width")


class TestRenderUnionDeprecation:
    """A field several union members declare shows each member's deprecation.

    Members that agree on a field's deprecation share a row; members that
    disagree get one row each, tagged with the members it covers -- the same
    split diverging constraints get. No row's deprecation depends on which
    member came last.
    """

    @pytest.mark.parametrize(
        "order",
        [["Circle", "Square", "Triangle"], ["Square", "Triangle", "Circle"]],
        ids=["deprecated-first", "deprecated-last"],
    )
    def test_one_deprecated_member_gets_its_own_row(self, order: list[str]) -> None:
        """Only the deprecating member's row says so, whatever the member order."""
        deprecations = {"Circle": "Use `radius` instead.", "Square": None}
        members = [
            _shape_member(f"{name}Shape", name.lower(), deprecations.get(name))
            for name in order
        ]

        rows = _width_rows(members)

        assert set(rows) == {"Circle", "Square, Triangle"}
        assert "(optional, deprecated)" in rows["Circle"]
        assert "**Deprecated:** Use `radius` instead." in rows["Circle"]
        # Control: the members that do not deprecate `width` say nothing of it.
        assert "deprecated" not in rows["Square, Triangle"].lower()

    def test_members_with_different_messages_each_show_their_own(self) -> None:
        """Every distinct message renders, each beside the member that states it."""
        members = [
            _shape_member("CircleShape", "circle", "Use `radius` instead."),
            _shape_member("SquareShape", "square", "Use `side` instead."),
            _shape_member("TriangleShape", "triangle", "Use `side` instead."),
        ]

        rows = _width_rows(members)

        assert set(rows) == {"Circle", "Square, Triangle"}
        assert "**Deprecated:** Use `radius` instead." in rows["Circle"]
        assert "**Deprecated:** Use `side` instead." in rows["Square, Triangle"]
        assert "side" not in rows["Circle"]
        assert "radius" not in rows["Square, Triangle"]

    @pytest.mark.parametrize("deprecating_first", [True, False])
    def test_redeclared_base_field_keeps_the_member_deprecation(
        self, deprecating_first: bool
    ) -> None:
        """A member deprecating a field it inherits gets its own deprecated row.

        The field is on the common base, so without a deprecation of its own
        it would render as one untagged row; the members that keep the base's
        declaration share a row tagged with their names.
        """

        class ShapeBase(BaseModel):
            kind: str
            shared: int | None = None

        class CircleShape(ShapeBase):
            kind: Literal["circle"]
            shared: int | None = Field(default=None, deprecated="Circles drop it.")

        class SquareShape(ShapeBase):
            kind: Literal["square"]

        members: list[type[BaseModel]] = [CircleShape, SquareShape]
        if not deprecating_first:
            members.reverse()

        rows = _tagged_rows(members, "shared")

        assert set(rows) == {"Circle", "Square"}
        assert "**Deprecated:** Circles drop it." in rows["Circle"]
        assert "deprecated" not in rows["Square"].lower()
        untagged = [r for r in _render_union_rows(members) if "| `shared` |" in r]
        assert untagged == []

    def test_split_model_field_expands_its_sub_model_once_beside_its_rows(
        self,
    ) -> None:
        """Rows split only by deprecation stay adjacent and share one expansion."""

        class Addr(BaseModel):
            street: str

        class ShapeBase(BaseModel):
            kind: str

        class CircleShape(ShapeBase):
            kind: Literal["circle"]
            addr: Addr | None = None
            n: int | None = None

        class SquareShape(ShapeBase):
            kind: Literal["square"]
            addr: Addr | None = Field(default=None, deprecated="Gone.")

        names = [
            row.split("|")[1].strip()
            for row in _render_union_rows([CircleShape, SquareShape])
        ]

        assert names == [
            "`kind`",
            "`addr` *(Circle)*",
            "`addr` *(Square)*",
            "`addr.street`",
            "`n` *(Circle)*",
        ]

    def test_same_model_at_different_list_depths_expands_at_each_depth(self) -> None:
        """Members nesting one model at different depths each expand at their own."""

        class Addr(BaseModel):
            street: str

        class ShapeBase(BaseModel):
            kind: str

        class CircleShape(ShapeBase):
            kind: Literal["circle"]
            addr: Addr | None = None

        class SquareShape(ShapeBase):
            kind: Literal["square"]
            addr: list[Addr] | None = None

        names = [
            row.split("|")[1].strip()
            for row in _render_union_rows([CircleShape, SquareShape])
        ]

        assert names == [
            "`kind`",
            "`addr` *(Circle)*",
            "`addr.street`",
            "`addr[]` *(Square)*",
            "`addr[].street`",
        ]

    def test_same_named_models_each_expand_their_own_fields(self) -> None:
        """Members nesting different classes that share a name each expand."""
        circle_addr = create_model("Addr", street=(str, ...))
        square_addr = create_model("Addr", postcode=(str, ...), city=(str, ...))

        class ShapeBase(BaseModel):
            kind: str

        class CircleShape(ShapeBase):
            kind: Literal["circle"]
            addr: Annotated[list[circle_addr], Field(min_length=1)] | None = None

        class SquareShape(ShapeBase):
            kind: Literal["square"]
            addr: Annotated[list[square_addr], Field(min_length=2)] | None = None

        names = [
            row.split("|")[1].strip()
            for row in _render_union_rows([CircleShape, SquareShape])
        ]

        assert names == [
            "`kind`",
            "`addr[]` *(Circle)*",
            "`addr[].street`",
            "`addr[]` *(Square)*",
            "`addr[].postcode`",
            "`addr[].city`",
        ]

    def test_cyclic_member_listed_first_does_not_suppress_the_others_expansion(
        self,
    ) -> None:
        """A self-referential member's row does not stand in for another member's."""

        class ShapeBase(BaseModel):
            kind: str

        class CircleShape(ShapeBase):
            kind: Literal["circle"]
            peer: "CircleShape | None" = None

        class SquareShape(ShapeBase):
            kind: Literal["square"]
            peer: CircleShape | None = Field(default=None, deprecated="Gone.")

        names = [
            row.split("|")[1].strip()
            for row in _render_union_rows([CircleShape, SquareShape])
        ]

        # Control: the cyclic row itself expands nothing; only Square's does.
        assert names.count("`peer.kind`") == 1
