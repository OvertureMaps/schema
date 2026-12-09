"""Pydantic model extraction into `RecordSpec`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, cast

from pydantic import MISSING, BaseModel, Field
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined
from typing_extensions import TypeForm

from overture.schema.system.extension import applied_extensions
from overture.schema.system.model_constraint import ModelConstraint

from .docstring import clean_docstring
from .field import (
    ModelRef,
    UnionRef,
)
from .specs import UNDEFINED, FieldSpec, RecordSpec, is_model_class
from .type_analyzer import (
    ModelResolver,
    UnionResolver,
    analyze_type,
    attach_field_metadata,
    unwrap_list,
)

__all__ = [
    "extract_model",
    "resolve_field_alias",
]


def resolve_field_alias(field_name: str, field_info: FieldInfo) -> str:
    """Return the data-dict key for a Pydantic field.

    Prefers `validation_alias`, falls back to `alias`, then the
    Python field name. Only string aliases are supported; AliasPath
    and AliasChoices are ignored.
    """
    validation_alias = field_info.validation_alias
    if isinstance(validation_alias, str):
        return validation_alias
    alias = field_info.alias
    if isinstance(alias, str):
        return alias
    return field_name


def _field_default(field_info: FieldInfo) -> object:
    """Return the field's declared default, or `UNDEFINED`.

    Two sentinels mean "no declared default", not one. `PydanticUndefined` is
    Pydantic's, which `UNDEFINED` re-exports. `MISSING` is the one
    `Omitable[T]` installs (`Field(default=MISSING)`) to get JSON Schema
    omissibility instead of Pydantic nullability -- see
    `overture.schema.system.optionality`. It is machinery for "this key may be
    absent", never a value anyone declared, so carrying it through as a default
    makes every `Omitable` field claim a default it does not have. `Feature.bbox`
    and `Feature.id` are both `Omitable`, and every feature model inherits them,
    so a check built on this carrier to warn on declared defaults would warn on
    every feature type twice over.
    """
    if field_info.default is MISSING:
        return UNDEFINED
    return field_info.default


def _reject_default_factory(
    model_class: type[BaseModel], field_name: str, field_info: FieldInfo
) -> None:
    """Refuse a `default_factory`, naming the field that declared one.

    A factory is a Python callable, and no target this IR feeds can render
    one. Invoking it here would freeze one sample of a value meant to be
    produced per instance, and recording it as "no default" would hide a
    declared default from every consumer, including any check looking for
    declared defaults. Refusing is the only one of the three that the author
    can see.
    """
    if field_info.default_factory is None:
        return
    raise TypeError(
        f"{model_class.__name__}.{field_name} declares default_factory, which "
        "the extraction IR does not carry: a factory is a callable and no "
        "target can render one. Declare a literal default, or none."
    )


def _field_deprecation(field_info: FieldInfo) -> tuple[bool, str | None]:
    """Return `(is_deprecated, message)` from Pydantic's `deprecated`.

    `FieldInfo.deprecation_message` already resolves a message string and a
    [PEP 702](https://peps.python.org/pep-0702/) `deprecated(...)` marker to
    their prose. It reports a bare `deprecated=True` as the placeholder
    `"deprecated"`, which is not prose the field's author wrote, so that case
    returns no message and the renderer supplies its own. A blank message is
    no prose either and extracts the same way.
    """
    message = field_info.deprecation_message
    if message is None:
        return False, None
    if field_info.deprecated is True or not message.strip():
        return True, None
    return True, message


def _model_deprecation(model_class: type[BaseModel]) -> str | None:
    """Return the class's own `@deprecated` message, or None.

    [PEP 702](https://peps.python.org/pep-0702/)'s `@deprecated("message")`
    sets `__deprecated__` on the decorated class, and `message` is a required
    argument, so there is no bare-flag form to normalize. Deprecation belongs
    to the class that declares it, as at runtime: instantiating a subclass of
    a deprecated class raises no warning. So read from `__dict__` rather than
    with `getattr`, which walks the MRO and would report a parent's message
    on a subclass that never declared one. A decorator that returns a new
    subclass (`@no_extra_fields`, `@scoped`) re-declares its input's
    deprecation, so decorator order does not change the answer.
    """
    deprecated = model_class.__dict__.get("__deprecated__")
    return deprecated if isinstance(deprecated, str) else None


def _is_field_required(field_info: FieldInfo, is_optional: bool) -> bool:
    """Determine whether a field is required (no default and not Optional).

    `default_factory` is not consulted: `_reject_default_factory` has already
    refused any field declaring one, so a factory cannot reach here. Restore
    the check if that refusal is ever relaxed.

    `MISSING` counts as a default here even though `_field_default` reports it
    as none: `Omitable[T]` means the key may be absent, so the field is not
    required, but the sentinel is not a value the author declared, so it is not
    a default either. It compares against `PydanticUndefined` rather than the
    `UNDEFINED` that re-exports it, because what it reads is a `FieldInfo`,
    not a `FieldSpec`.
    """
    has_default = field_info.default is not PydanticUndefined
    return not has_default and not is_optional


def _basemodel_bases(cls: type) -> list[type[BaseModel]]:
    """Return direct BaseModel bases, excluding BaseModel itself."""
    return [b for b in cls.__bases__ if is_model_class(b) and b is not BaseModel]


def _class_order(model_class: type[BaseModel]) -> list[type]:
    """Return MRO classes in documentation order, recursively.

    For single-inheritance: reversed MRO (base first, derived last).
    For multiple-inheritance: primary chain → self → mixins, where
    primary chain and each mixin are themselves recursively ordered.
    """
    bases = _basemodel_bases(model_class)

    if len(bases) <= 1:
        return [
            cls
            for cls in reversed(model_class.__mro__)
            if issubclass(cls, BaseModel) and cls is not BaseModel
        ]

    primary = _class_order(bases[0])
    mixins = [cls for base in bases[1:] for cls in _class_order(base)]
    return primary + [model_class] + mixins


def _field_order(model_class: type[BaseModel]) -> list[str]:
    """Return `model_fields` keys in documentation order.

    Walks the class hierarchy recursively. At each level of multiple
    inheritance, the first base is the primary chain and the rest are
    mixins. Primary chain and own fields come first, then mixin fields
    in declaration order. Single-inheritance levels use Pydantic's
    default reversed-MRO order.
    """
    valid_names = set(model_class.model_fields.keys())
    result: list[str] = []
    seen: set[str] = set()
    for cls in _class_order(model_class):
        for name in getattr(cls, "__annotations__", {}):
            if name not in seen and name in valid_names:
                result.append(name)
                seen.add(name)
    return result


def extract_model(
    model_class: type[BaseModel],
    *,
    entry_point: str | None = None,
    partitions: Mapping[str, str] | None = None,
) -> RecordSpec:
    """Extract a fully-resolved `RecordSpec` from a Pydantic model class.

    Recurses into sub-models and unions, producing `ModelRef` /
    `UnionRef` terminals with their specs resolved. Cycles in the
    model graph (a field whose source type is an ancestor on the
    current extraction stack) produce a `ModelRef` pointing at the
    in-progress ancestor spec with `starts_cycle=True` so consumers
    stop recursion at the back-edge.

    The caller must not pass a `RootModel`: it serializes as its bare
    root value and has no record structure, so walking its fields yields
    only a spurious `root` column. `extract_model_spec` filters RootModel
    entry points before they reach here, and a RootModel reached as a
    field is unwrapped to its bare shape by `analyze_type`.
    """
    return _extract_model_recursive(
        model_class,
        entry_point=entry_point,
        partitions=partitions or {},
        cache={},
        ancestors=frozenset(),
    )


def _extract_model_recursive(
    model_class: type[BaseModel],
    *,
    entry_point: str | None,
    partitions: Mapping[str, str],
    cache: dict[type, RecordSpec],
    ancestors: frozenset[type],
) -> RecordSpec:
    """Inner recursive helper for `extract_model`.

    Inserts the (partial) `RecordSpec` into `cache` before populating
    its fields so cycles can find it. `ancestors` is the set of types
    currently on the recursion stack -- a sub-field whose source type
    appears there is a back-edge and gets `starts_cycle=True`.
    """
    spec = RecordSpec(
        name=model_class.__name__,
        description=clean_docstring(model_class.__doc__),
        fields=[],
        source_type=model_class,
        entry_point=entry_point,
        partitions=partitions,
        constraints=ModelConstraint.get_model_constraints(model_class),
        deprecated=_model_deprecation(model_class),
    )
    cache[model_class] = spec
    descendant_ancestors = ancestors | {model_class}

    model_resolver, union_resolver = _make_resolvers(cache, descendant_ancestors)
    extensions = applied_extensions(model_class)

    fields: list[FieldSpec] = []
    for field_name in _field_order(model_class):
        field_info = model_class.model_fields[field_name]
        _reject_default_factory(model_class, field_name, field_info)
        annotation = field_info.annotation
        if annotation is None:
            continue
        # Pydantic hoists a field-level discriminator out of the annotation
        # onto `field_info.discriminator` (for a bare alias field or when the
        # `None` arm sits inside the `Annotated`); `analyze_type` then sees a
        # bare union and the extracted `UnionSpec` would silently lose its
        # discriminator. Rewrap so the annotation carries it again.
        if field_info.discriminator is not None:
            annotation = Annotated[  # type: ignore[assignment]
                annotation, Field(discriminator=field_info.discriminator)
            ]
        shape, is_optional, ti_description = analyze_type(
            annotation,
            owner=model_class,
            model_resolver=model_resolver,
            union_resolver=union_resolver,
        )
        # Pydantic strips the outermost Annotated wrapper from some fields
        # (non-optional, non-union) and moves its metadata to
        # `field_info.metadata`; `analyze_type` then sees a bare type and
        # misses those constraints. Reattach them at the topmost
        # constraint-bearing layer.
        shape = attach_field_metadata(shape, field_info)
        is_deprecated, deprecation_message = _field_deprecation(field_info)
        fields.append(
            FieldSpec(
                name=resolve_field_alias(field_name, field_info),
                shape=shape,
                description=field_info.description or ti_description,
                is_required=_is_field_required(field_info, is_optional),
                is_optional=is_optional,
                default=_field_default(field_info),
                is_deprecated=is_deprecated,
                deprecation_message=deprecation_message,
                is_extension=field_name in extensions,
            )
        )

    spec.fields = fields
    return spec


def _make_resolvers(
    cache: dict[type, RecordSpec],
    ancestors: frozenset[type],
) -> tuple[ModelResolver, UnionResolver]:
    """Build the resolvers that recursively extract sub-models / sub-unions.

    `cache` shares already-extracted sub-specs across a single
    extraction so sub-models referenced more than once share a
    `RecordSpec`. `ancestors` carries the recursion stack for cycle
    detection -- a back-edge produces a `ModelRef` pointing at the
    in-progress ancestor spec with `starts_cycle=True`.
    """

    def resolve_model(cls: type[BaseModel]) -> ModelRef:
        if cls in ancestors:
            return ModelRef(model=cache[cls], starts_cycle=True)
        cached = cache.get(cls)
        if cached is not None:
            return ModelRef(model=cached)
        sub_spec = _extract_model_recursive(
            cls,
            entry_point=None,
            partitions={},
            cache=cache,
            ancestors=ancestors,
        )
        return ModelRef(model=sub_spec)

    def resolve_union(
        annotation: object,
        members: tuple[type[BaseModel], ...],
        _description: str | None,
    ) -> UnionRef:
        # Late import: extract_union calls back into extract_model for
        # member classes. A module-level import would be a cycle.
        from .union_extraction import extract_union  # noqa: PLC0415

        # Recover the union alias name: `analyze_type` reaches the
        # union via `members[0].__name__` when the alias name is lost
        # (plain `Foo = Annotated[...]` doesn't preserve it pre-PEP-695).
        # Convention: members extend `<Alias>Base`.
        placeholder = members[0].__name__ if members else ""
        # `analyze_type` resolves a union only once every arm is a model class.
        union = cast(TypeForm[BaseModel], unwrap_list(annotation))
        sub_union = extract_union(placeholder, union)
        return UnionRef(union=sub_union)

    return resolve_model, resolve_union
