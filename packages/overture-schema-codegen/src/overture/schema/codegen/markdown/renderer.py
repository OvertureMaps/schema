"""Markdown renderer for Pydantic model documentation."""

import datetime
import functools
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from annotated_types import Interval
from jinja2 import Environment, FileSystemLoader

from overture.schema.system import plain_value

from ..extraction.examples import ExampleRecord
from ..extraction.field import ConstraintSource
from ..extraction.field_constraints import constraint_display_text
from ..extraction.field_walk import (
    all_constraints,
    list_depth,
    map_key_value_constraints,
    terminal_model_ref,
)
from ..extraction.model_constraints import analyze_model_constraints
from ..extraction.specs import (
    UNDEFINED,
    AnnotatedField,
    EnumSpec,
    FieldSpec,
    ModelSpec,
    NewTypeSpec,
    NumericSpec,
    PydanticTypeSpec,
    RecordSpec,
    TypeIdentity,
    UnionSpec,
)
from .link_computation import LinkContext
from .reverse_references import UsedByEntry
from .type_format import (
    format_type,
    format_underlying_type,
    resolve_type_link,
)

__all__ = [
    "render_enum",
    "render_geometry_from_values",
    "render_model",
    "render_newtype",
    "render_numeric_from_specs",
    "render_pydantic_type",
]


_LinkFn = Callable[[TypeIdentity], str]

_TEMPLATES_DIR = Path(__file__).parent / "templates"

_BARE_URL_RE = re.compile(
    r"(?<!\]\()"  # not preceded by ](  (already a Markdown link target)
    r"(https?://[^\s<>)]+|www\.[^\s<>)]+)"
)
_TRAILING_PUNCT_RE = re.compile(r"[.,;:!?]+$")
# (.+?) deliberately does not match newlines -- CommonMark code spans are inline.
_CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1")


def _linkify_bare_urls(text: str) -> str:
    """Wrap bare URLs in Markdown link syntax.

    Turns `www.example.com` into `[www.example.com](https://www.example.com)`
    and `https://example.com` into `[https://example.com](https://example.com)`.
    URLs already inside `[text](url)` or backtick code spans are left
    untouched. Trailing sentence punctuation (`.`, `,`, etc.) is excluded
    from the link.

    Two-pass approach: extract code spans first, linkify the remaining
    text, then restore code spans.
    """
    # Extract code spans, replacing with placeholders
    spans: list[str] = []

    def _stash_span(m: re.Match[str]) -> str:
        spans.append(m.group(0))
        return f"\x00CODESPAN{len(spans) - 1}\x00"

    text = _CODE_SPAN_RE.sub(_stash_span, text)

    # Linkify bare URLs in non-code text
    def _to_link(m: re.Match[str]) -> str:
        raw = m.group(0)
        url = _TRAILING_PUNCT_RE.sub("", raw)
        trailing = raw[len(url) :]
        href = url if url.startswith("http") else f"https://{url}"
        return f"[{url}]({href}){trailing}"

    text = _BARE_URL_RE.sub(_to_link, text)

    # Restore code spans
    for i, span in enumerate(spans):
        text = text.replace(f"\x00CODESPAN{i}\x00", span)

    return text


@functools.lru_cache(maxsize=1)
def _get_jinja_env() -> Environment:
    """Return the Jinja2 environment, creating it on first use."""
    env = Environment(
        loader=FileSystemLoader(_TEMPLATES_DIR),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["linkify_urls"] = _linkify_bare_urls
    return env


_EXAMPLE_TRUNCATION_LIMIT = 100


class _FieldRow(TypedDict):
    """Template context for a single field table row.

    `pre_formatted` indicates the `name` already contains backticks
    and variant tags, so the template should render it verbatim.
    """

    name: str
    type_str: str
    description: str | None
    pre_formatted: NotRequired[bool]


_PARAGRAPH_BREAK_RE = re.compile(r"\n(?:[ \t]*\n)+")


def _unwrap_paragraphs(text: str) -> str:
    r"""Unwrap hard-wrapped lines within paragraphs, preserving paragraph breaks.

    Splits on blank lines (paragraph boundaries), replaces single newlines
    within each paragraph with spaces, then rejoins with `\n\n`.
    Matches markdown's treatment of newlines within paragraphs.
    """
    paragraphs = _PARAGRAPH_BREAK_RE.split(text)
    return "\n\n".join(p.replace("\n", " ") for p in paragraphs)


def _sanitize_for_table_cell(text: str) -> str:
    """Sanitize text for embedding in a markdown table cell.

    Unwraps within-paragraph newlines to spaces, then converts paragraph
    breaks to `<br/><br/>`. Escapes pipe characters for table safety.
    Uses `<br/>` (not `<br>`) for MDX/Docusaurus compatibility.
    """
    text = text.strip()
    text = _unwrap_paragraphs(text)
    text = text.replace("\n\n", "<br/><br/>")
    return text.replace("|", "\\|")


def _truncate(text: str) -> str:
    """Truncate text to `_EXAMPLE_TRUNCATION_LIMIT` chars, adding ellipsis."""
    if len(text) > _EXAMPLE_TRUNCATION_LIMIT:
        return text[: _EXAMPLE_TRUNCATION_LIMIT - 3] + "..."
    return text


def _format_example_value(value: object) -> str:
    """Format an example value for display in a markdown Column | Value table.

    All non-empty values render in backticks for consistent monospace
    formatting. Long representations are truncated before wrapping.
    """
    value = plain_value(value)
    if value is None:
        return "`null`"

    if isinstance(value, bool):
        return "`true`" if value else "`false`"

    if isinstance(value, datetime.date):
        return f"`{value.isoformat()}`"

    if isinstance(value, str):
        if value == "":
            return ""
        return f"`{_truncate(value)}`"

    if isinstance(value, list):
        items = ", ".join(json.dumps(item, default=str) for item in value)
        return f"`{_truncate(f'[{items}]')}`"

    if isinstance(value, dict):
        pairs = ", ".join(
            f"{json.dumps(k, default=str)}: {json.dumps(v, default=str)}"
            for k, v in value.items()
        )
        return f"`{_truncate(f'{{{pairs}}}')}`"

    return f"`{_truncate(str(value))}`"


_GENERIC_FIELD_DEPRECATION_MESSAGE = "This field is deprecated."


def _field_deprecation_note(field: FieldSpec) -> str:
    """Render a field's deprecation as a note for `_annotate_notes`.

    A bare `deprecated=True` carries no prose of its own, so the generic
    message stands in rather than letting a message-less flag render as
    nothing at all. The message lands in a table cell, so it is sanitized
    as a description is.
    """
    message = _sanitize_for_table_cell(
        field.deprecation_message or _GENERIC_FIELD_DEPRECATION_MESSAGE
    )
    return f"**Deprecated:** {message}"


def _field_template_context(
    field: FieldSpec,
    ctx: LinkContext | None = None,
) -> _FieldRow:
    """Build template context dict for a field."""
    description = (
        _sanitize_for_table_cell(field.description) if field.description else None
    )
    row = _FieldRow(
        name=field.name,
        type_str=format_type(field, ctx),
        description=description,
    )
    if field.is_deprecated:
        # Through the same appender default and constraint notes use: a
        # deprecation note is one more thing said about the field, not a
        # separate rendering mechanism.
        _annotate_notes(row, [_field_deprecation_note(field)])
    return row


def _annotate_notes(
    row: _FieldRow,
    notes: list[str],
) -> None:
    """Append italic notes to a field's description cell."""
    formatted = "<br/>".join(f"*{note}*" for note in notes)
    if row["description"]:
        row["description"] = f"{row['description']}<br/><br/>{formatted}"
    else:
        row["description"] = formatted


def _format_default(value: object) -> str:
    """Format a declared default as the value a record would carry.

    An enum member shows its value, which is what appears in data. An empty
    string shows as `""`, where an example cell would be left blank.
    """
    if isinstance(value, Enum):
        value = value.value
    if value == "":
        return '`""`'
    return _format_example_value(value)


def _annotate_default(row: _FieldRow, field: FieldSpec) -> None:
    """Annotate a field row with its declared default.

    A default of `None` is not shown: `= None` is how a Pydantic field is
    declared optional, and the `(optional)` qualifier already says so.
    """
    if field.default is UNDEFINED or field.default is None:
        return
    _annotate_notes(row, [f"Default: {_format_default(field.default)}"])


def _link_fn_from_ctx(ctx: LinkContext | None) -> _LinkFn:
    r"""Build a TypeIdentity-to-markdown-link resolver from a LinkContext.

    Returns a function that resolves a TypeIdentity to ``[`Name`](href)``
    when the identity has a page in the registry, or plain ``\`Name\``` otherwise.
    """
    return functools.partial(resolve_type_link, ctx=ctx)


def _annotate_field_constraints(
    row: _FieldRow, field: FieldSpec, ctx: LinkContext | None
) -> None:
    """Annotate a field row with constraints from the field's own annotation.

    Shows constraints where source is None -- those applied directly to
    the field, not inherited from NewType chains. NewType-inherited
    constraints appear on the NewType's own page instead.
    """
    link_fn = _link_fn_from_ctx(ctx)

    def directly_applied(prefix: str, sources: Iterable[ConstraintSource]) -> list[str]:
        return [
            f"{prefix}{constraint_display_text(cs, link_fn=link_fn)}"
            for cs in sources
            if cs.source_ref is None
        ]

    key_constraints, value_constraints = map_key_value_constraints(field.shape)
    notes = directly_applied("", all_constraints(field.shape))
    notes += directly_applied("key: ", key_constraints)
    notes += directly_applied("value: ", value_constraints)
    if notes:
        _annotate_notes(row, notes)


def _expandable_list_suffix(field_spec: FieldSpec) -> str:
    """Return `"[]"` per nesting level for list-of-model fields expanded inline."""
    model_ref = terminal_model_ref(field_spec.shape)
    if model_ref is None or model_ref.starts_cycle:
        return ""
    depth = list_depth(field_spec.shape)
    return "[]" * depth if depth > 0 else ""


def _extension_tag(field_spec: FieldSpec) -> str:
    """Return an italic ` *(extension)*` tag for extension-contributed fields, else ""."""
    return " *(extension)*" if field_spec.is_extension else ""


def _expand_sub_model(
    field_spec: FieldSpec,
    name: str,
    ctx: LinkContext | None,
    result: list[_FieldRow],
) -> None:
    """Expand sub-model fields inline, appending child rows to *result*."""
    model_ref = terminal_model_ref(field_spec.shape)
    if model_ref is None or model_ref.starts_cycle:
        return
    child_prefix = f"{name}{_expandable_list_suffix(field_spec)}."
    result.extend(
        _expand_model_fields(model_ref.model.fields, ctx, prefix=child_prefix)
    )


def _annotate_top_level_constraints(
    rows: list[_FieldRow],
    constraint_notes: dict[str, list[str]] | None,
) -> None:
    """Annotate top-level field rows with model-constraint notes.

    Top-level rows are those without dot-notation prefixes.
    """
    if not constraint_notes:
        return
    for row in rows:
        name = row["name"]
        if "." in name:
            continue
        field_name = name.split("[")[0]
        if field_name in constraint_notes:
            _annotate_notes(row, constraint_notes[field_name])


def _expand_model_fields(
    fields: list[FieldSpec],
    ctx: LinkContext | None,
    prefix: str = "",
) -> list[_FieldRow]:
    """Flatten nested model fields into dot-notation rows for display.

    Walks the pre-populated FieldSpec.model tree. Stops recursion at
    fields marked with starts_cycle.
    """
    result: list[_FieldRow] = []
    for field_spec in fields:
        row = _field_template_context(field_spec, ctx)
        name = f"{prefix}{field_spec.name}" if prefix else field_spec.name
        display_name = f"{name}{_expandable_list_suffix(field_spec)}"
        tag = _extension_tag(field_spec)
        if tag:
            row["name"] = f"`{display_name}`{tag}"
            row["pre_formatted"] = True
        else:
            row["name"] = display_name
        _annotate_default(row, field_spec)
        if not prefix:
            _annotate_field_constraints(row, field_spec, ctx)
        result.append(row)

        _expand_sub_model(field_spec, name, ctx, result)
    return result


def _short_variant_name(class_name: str, union_name: str) -> str:
    """Strip common suffix to produce short variant name.

    Parameters
    ----------
    class_name : str
        The variant class name.
    union_name : str
        The union name whose suffix `class_name` may share.

    Returns
    -------
    str
        `class_name` without the shared suffix.

    Examples
    --------
    >>> _short_variant_name("RoadSegment", "Segment")
    'Road'
    >>> _short_variant_name("WaterSegment", "Segment")
    'Water'
    >>> _short_variant_name("Building", "Building")
    'Building'
    """
    if class_name.endswith(union_name):
        short = class_name[: -len(union_name)]
        if short:
            return short
    return class_name


def _variant_tag(annotated: AnnotatedField, union_name: str) -> str:
    """Return an italic variant tag like `*(Road, Water)*`, or "" for shared fields."""
    if annotated.variant_sources is None:
        return ""
    short_names = [
        _short_variant_name(v.__name__, union_name) for v in annotated.variant_sources
    ]
    return f" *({', '.join(short_names)})*"


def _expand_union_fields(
    spec: UnionSpec,
    ctx: LinkContext | None,
    constraint_notes: dict[str, list[str]] | None = None,
) -> list[_FieldRow]:
    """Expand UnionSpec fields with inline variant tags.

    Shared fields (variant_sources=None) render normally. Variant-specific
    fields get *(ShortName)* tag after the field name. A field split into
    several rows -- members disagreeing on its constraints or deprecation --
    expands its sub-model once, after the rows that reference it, rather
    than repeating the same sub-rows under each.
    """
    by_name: dict[str, dict[object, list[AnnotatedField]]] = {}
    for annotated in spec.annotated_fields:
        model_ref = terminal_model_ref(annotated.field_spec.shape)
        model_key = (
            None
            if model_ref is None or model_ref.starts_cycle
            else (
                model_ref.model.identity,
                _expandable_list_suffix(annotated.field_spec),
            )
        )
        by_name.setdefault(annotated.field_spec.name, {}).setdefault(
            model_key, []
        ).append(annotated)

    result: list[_FieldRow] = []
    for name, by_model in by_name.items():
        for rows in by_model.values():
            for annotated in rows:
                result.append(
                    _union_field_row(annotated, spec.name, ctx, constraint_notes)
                )
            _expand_sub_model(rows[0].field_spec, name, ctx, result)
    return result


def _union_field_row(
    annotated: AnnotatedField,
    union_name: str,
    ctx: LinkContext | None,
    constraint_notes: dict[str, list[str]] | None,
) -> _FieldRow:
    """Build one union field row, variant-tagged when only some members declare it."""
    field_spec = annotated.field_spec
    row = _field_template_context(field_spec, ctx)
    name = field_spec.name
    suffix = _expandable_list_suffix(field_spec)

    _annotate_default(row, field_spec)
    _annotate_field_constraints(row, field_spec, ctx)
    if constraint_notes and name in constraint_notes:
        _annotate_notes(row, constraint_notes[name])

    tags = _variant_tag(annotated, union_name) + _extension_tag(field_spec)
    if tags:
        row["name"] = f"`{name}{suffix}`{tags}"
        row["pre_formatted"] = True
    else:
        row["name"] = f"{name}{suffix}"
    return row


class _DeprecationBanner(TypedDict):
    """Template context for one deprecation admonition."""

    title: str
    message: str


def _deprecation_banners(spec: ModelSpec) -> list[_DeprecationBanner]:
    """Return the admonitions announcing deprecation on a feature page.

    A model announces its own deprecation. A union has no page per member, so
    its page announces each deprecated member by name.
    """
    if isinstance(spec, UnionSpec):
        titled = [
            (f"Deprecated: {m.spec.name}", m.spec.deprecated) for m in spec.member_specs
        ]
    else:
        titled = [("Deprecated", spec.deprecated)]
    return [
        {"title": title, "message": message}
        for title, message in titled
        if message is not None
    ]


def render_model(
    spec: ModelSpec,
    link_ctx: LinkContext | None = None,
    examples: list[ExampleRecord] | None = None,
    used_by: list[UsedByEntry] | None = None,
) -> str:
    """Render a feature spec as Markdown documentation.

    For UnionSpec, adds inline variant tags to variant-specific fields.
    """
    template = _get_jinja_env().get_template("feature.md.jinja2")

    constraint_descriptions, field_notes = analyze_model_constraints(spec.constraints)

    if isinstance(spec, UnionSpec):
        fields = _expand_union_fields(spec, link_ctx, constraint_notes=field_notes)
    elif isinstance(spec, RecordSpec):
        fields = _expand_model_fields(spec.fields, link_ctx)
        _annotate_top_level_constraints(fields, field_notes)
    else:
        raise TypeError(f"Unsupported spec type: {type(spec).__name__}")

    formatted_examples: list[list[dict[str, str]]] | None = None
    if examples:
        formatted_examples = [
            [
                {"column": key, "value": _format_example_value(val)}
                for key, val in record.rows
            ]
            for record in examples
        ]

    return template.render(
        model=spec,
        deprecation_banners=_deprecation_banners(spec),
        fields=fields,
        constraints=constraint_descriptions,
        examples=formatted_examples,
        used_by=_build_used_by_context(used_by, link_ctx),
    )


def render_enum(
    enum_spec: EnumSpec,
    link_ctx: LinkContext | None = None,
    used_by: list[UsedByEntry] | None = None,
) -> str:
    """Render an EnumSpec as Markdown documentation."""
    template = _get_jinja_env().get_template("enum.md.jinja2")
    return template.render(
        enum=enum_spec, used_by=_build_used_by_context(used_by, link_ctx)
    )


@dataclass
class _NewTypeConstraintRow:
    """Rendered constraint for template."""

    display: str
    source: str | None = None
    source_link: str | None = None


def _format_constraint(
    cs: ConstraintSource,
    newtype_ref: object,
    ctx: LinkContext | None = None,
) -> _NewTypeConstraintRow:
    """Format a ConstraintSource for display in a NewType page."""
    display = constraint_display_text(cs)

    if cs.source_ref is None or cs.source_ref is newtype_ref:
        return _NewTypeConstraintRow(display=display)

    # source_ref and source_name are always set together
    if cs.source_name is None:
        return _NewTypeConstraintRow(display=display)
    source_identity = TypeIdentity(cs.source_ref, cs.source_name)
    source_link = ctx.resolve_link(source_identity) if ctx else None
    return _NewTypeConstraintRow(
        display=display, source=cs.source_name, source_link=source_link
    )


class _UsedByContext(TypedDict):
    """Template context for a used-by entry."""

    name: str
    link: str | None


def _build_used_by_context(
    used_by: list[UsedByEntry] | None,
    link_ctx: LinkContext | None,
) -> list[_UsedByContext] | None:
    """Build template context for used-by entries."""
    if not used_by:
        return None
    return [
        {
            "name": entry.identity.name,
            "link": link_ctx.resolve_link(entry.identity) if link_ctx else None,
        }
        for entry in used_by
    ]


def render_newtype(
    newtype_spec: NewTypeSpec,
    link_ctx: LinkContext | None = None,
    used_by: list[UsedByEntry] | None = None,
) -> str:
    """Render a `NewTypeSpec` as Markdown documentation."""
    template = _get_jinja_env().get_template("newtype.md.jinja2")
    shape = newtype_spec.shape
    underlying = format_underlying_type(shape, link_ctx)
    constraints = [
        _format_constraint(cs, newtype_spec.source_type, link_ctx)
        for cs in all_constraints(shape)
    ]

    return template.render(
        newtype=newtype_spec,
        underlying_type=underlying,
        constraints=constraints,
        used_by=_build_used_by_context(used_by, link_ctx),
    )


def render_pydantic_type(
    spec: PydanticTypeSpec,
    link_ctx: LinkContext | None = None,
    used_by: list[UsedByEntry] | None = None,
) -> str:
    """Render a PydanticTypeSpec as Markdown documentation."""
    template = _get_jinja_env().get_template("pydantic_type.md.jinja2")
    return template.render(
        pydantic_type=spec,
        used_by=_build_used_by_context(used_by, link_ctx),
    )


# Matches the ge/le bounds of the int64 NewType in overture.schema.system.numeric.
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1

_NumericBound = int | float | None

# IEEE 754 precision by bit width — formatting knowledge, not schema data.
_FLOAT_PRECISION: dict[int, str] = {32: "~7 decimal digits", 64: "~15 decimal digits"}


def _format_bound(value: float) -> str:
    """Format a numeric bound for display.

    Uses `2^63` notation for int64-scale values to avoid unreadable
    numbers; otherwise formats with thousands separators for ints.
    """
    if value == _INT64_MIN:
        return "-2^63"
    if value == _INT64_MAX:
        return "2^63-1"
    if isinstance(value, float):
        return str(value)
    return f"{value:,}"


def _format_interval(bounds: Interval) -> str:
    """Format an Interval as a range string, or empty if unconstrained.

    Two inclusive bounds render as `lower to upper`. All other
    combinations use explicit comparison operators so the
    inclusivity/exclusivity is unambiguous.
    """
    # Interval fields are typed as Supports* protocols; narrow to numeric
    # since we only encounter int/float constraints from the schema.
    ge = cast(_NumericBound, bounds.ge)
    gt = cast(_NumericBound, bounds.gt)
    le = cast(_NumericBound, bounds.le)
    lt = cast(_NumericBound, bounds.lt)

    # Both bounds inclusive: compact "lower to upper" form
    if ge is not None and le is not None:
        return f"{_format_bound(ge)} to {_format_bound(le)}"

    # Any other two-bound combination: use explicit operators
    parts: list[str] = []
    if ge is not None:
        parts.append(f">= {_format_bound(ge)}")
    elif gt is not None:
        parts.append(f"> {_format_bound(gt)}")

    if le is not None:
        parts.append(f"<= {_format_bound(le)}")
    elif lt is not None:
        parts.append(f"< {_format_bound(lt)}")

    return ", ".join(parts)


def _bit_width_key(name: str) -> tuple[str, int]:
    """Sort key: prefix then numeric bit width."""
    prefix = name.rstrip("0123456789")
    digits = name[len(prefix) :]
    return (prefix, int(digits) if digits else 0)


def render_numeric_from_specs(specs: list[NumericSpec]) -> str:
    """Render the numeric.md page from pre-extracted NumericSpecs."""
    template = _get_jinja_env().get_template("numeric.md.jinja2")

    signed_ints: list[dict[str, str | None]] = []
    unsigned_ints: list[dict[str, str | None]] = []
    floats: list[dict[str, str | None]] = []

    for spec in sorted(specs, key=lambda s: _bit_width_key(s.name)):
        if spec.name.startswith(("int", "uint")):
            target = signed_ints if spec.name.startswith("int") else unsigned_ints
            target.append(
                {
                    "name": spec.name,
                    "range": _format_interval(spec.bounds),
                    "description": _sanitize_for_table_cell(spec.description or ""),
                }
            )
        elif spec.name.startswith("float"):
            precision = (
                _FLOAT_PRECISION.get(spec.float_bits, "") if spec.float_bits else ""
            )
            floats.append(
                {
                    "name": spec.name,
                    "precision": precision,
                    "description": _sanitize_for_table_cell(spec.description or ""),
                }
            )

    return template.render(
        signed_ints=signed_ints,
        unsigned_ints=unsigned_ints,
        floats=floats,
    )


def render_geometry_from_values(geometry_type_values: list[str]) -> str:
    """Render the geometric.md page from pre-extracted geometry type values."""
    template = _get_jinja_env().get_template("geometric.md.jinja2")
    geometry_types = ", ".join(f"`{v}`" for v in geometry_type_values)
    return template.render(geometry_types=geometry_types)
