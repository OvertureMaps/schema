"""Bridge discovered models to extracted specs.

`discover_models` yields `(ModelKey, entry)` pairs where each entry is either
a concrete Pydantic model class, a discriminated-union type alias, or a
`RootModel`. This module turns one such pair into a spec, splitting by output:
`extract_model_spec` yields the feature/union `ModelSpec` the pipelines
generate from, while `extract_alias_spec` documents a scalar- or
container-rooted `RootModel` as a named alias for markdown. A `RootModel`
whose root is a union or a model is that feature, published under the
wrapper's name.

Its only caller outside tests is `cli`, which hands the specs built here to
the Markdown or PySpark pipeline. It imports `extraction` and `layout` only.
It must not import `cli`, which imports it, nor `markdown` or `pyspark`:
both pipelines consume these specs, so building one must not depend on
either output format.
"""

from __future__ import annotations

import dataclasses
import inspect
import types
from collections.abc import Iterator, Mapping
from typing import Annotated, Union, get_args, get_origin

from pydantic import BaseModel, RootModel
from pydantic.fields import FieldInfo

from overture.schema.system.discovery import ModelKey
from overture.schema.system.typing_util import alias_value, denoted_type

from .extraction.docstring import clean_docstring
from .extraction.model_extraction import extract_model
from .extraction.newtype_extraction import extract_rootmodel_alias
from .extraction.specs import (
    ModelSpec,
    NewTypeSpec,
    is_model_class,
    is_rootmodel,
    is_union_alias,
    partitions_from_tags,
)
from .extraction.union_extraction import extract_union
from .layout.module_layout import entry_point_class

__all__ = ["extract_alias_spec", "extract_model_spec"]


def extract_model_spec(key: ModelKey, entry: object) -> ModelSpec | None:
    """Extract the feature/union `ModelSpec` for a discovered `(key, entry)`.

    A plain model class, bare or under `Annotated`, extracts as its
    `RecordSpec` and a union alias as a `UnionSpec`; a `TypeAliasType` entry
    extracts as the type it names. A `RootModel` is
    extracted as what its root denotes, under the entry point's name: a
    union root as a `UnionSpec`, a model root as that model's `RecordSpec`.
    Its description is the first one its layers offer, outermost first
    (`_layer_descriptions`), falling back to the root type's own.
    Returns None for any other entry, including a RootModel whose root is a
    scalar, a container or an optional union, which has no record structure
    -- extracting it as a `RecordSpec` would invent a spurious `root` column
    -- and which `extract_alias_spec` documents instead.
    """
    entry = alias_value(entry)
    partitions = partitions_from_tags(key.tags)
    if not is_rootmodel(entry):
        return _extract_feature(key, entry, partitions)
    root = _feature_root(entry)
    if root is None:
        return None
    name = entry_point_class(key.entry_point)
    spec = _extract_feature(key, root, partitions)
    if spec is None:
        return None
    return dataclasses.replace(
        spec,
        name=name,
        description=next(_layer_descriptions(entry), spec.description),
    )


def extract_alias_spec(entry: object) -> NewTypeSpec | None:
    """Extract the markdown alias spec for a non-feature `RootModel`.

    A RootModel whose root is a scalar, a container or an optional union is
    a named alias over its bare root value -- like a NewType -- so it
    documents as a `NewTypeSpec`. Returns None for any other entry; a
    union- or model-rooted RootModel is a feature, which
    `extract_model_spec` extracts.
    """
    entry = alias_value(entry)
    if is_rootmodel(entry) and _feature_root(entry) is None:
        return extract_rootmodel_alias(entry)
    return None


def _extract_feature(
    key: ModelKey, annotation: object, partitions: Mapping[str, str]
) -> ModelSpec | None:
    """Extract *annotation* as a record or union, or None if it is neither.

    Only a union is named by the entry point, so only it needs the entry
    point to be `module:Class`; a model is named by its class. A plain
    model under `Annotated` is that model, described by the outermost
    `Field` description when there is one.
    """
    model, metadata = _annotated_model(annotation)
    if model is not None:
        spec = extract_model(model, entry_point=key.entry_point, partitions=partitions)
        descriptions = (
            m.description
            for m in reversed(metadata)
            if isinstance(m, FieldInfo) and m.description
        )
        return dataclasses.replace(
            spec, description=next(descriptions, spec.description)
        )
    if is_union_alias(annotation):
        return extract_union(
            entry_point_class(key.entry_point),
            annotation,
            entry_point=key.entry_point,
            partitions=partitions,
        )
    return None


def _layer_descriptions(root_model: type[RootModel]) -> Iterator[str]:
    """Yield each description *root_model*'s layers offer, outermost first.

    A layer offers a `Field` description declared on its own root, then its
    docstring, then the description of a `Field` in its root annotation,
    which describes the root rather than the wrapper. Pydantic merges the
    annotation's `Field` into the root `FieldInfo`, so the layer's own is
    the merged description where it differs from the annotation's. An alias
    and an inline `Annotated` root cannot be told apart at runtime; both
    count as the annotation's. Pydantic does not merge a `Field` inside a
    `TypeAliasType` root, so that one is read from the alias's value.
    """
    layer: object = root_model
    while is_rootmodel(layer):
        root = layer.model_fields["root"]
        aliased = alias_value(root.annotation)
        declared = inspect.get_annotations(layer, eval_str=True).get("root")
        if declared is None and aliased is not root.annotation:
            declared = root.annotation
        annotated = (
            root.description
            if declared is None
            else FieldInfo.from_annotation(alias_value(declared)).description
        )
        own = root.description if root.description != annotated else None
        yield from filter(None, (own, clean_docstring(layer.__doc__), annotated))
        layer = aliased


def _annotated_model(
    annotation: object,
) -> tuple[type[BaseModel] | None, tuple[object, ...]]:
    """Split *annotation* into a plain model class and its `Annotated` metadata.

    Returns `(None, ())` when *annotation* is not a plain model, bare or
    under `Annotated`. A `RootModel` is a model class but not a plain model:
    extracting it as one would invent a spurious `root` column. Nested
    `Annotated` flattens, so the metadata lists the outermost layer last.
    """
    inner, *metadata = (
        get_args(annotation) if get_origin(annotation) is Annotated else (annotation,)
    )
    plain = is_model_class(inner) and not is_rootmodel(inner)
    return (inner, tuple(metadata)) if plain else (None, ())


def _feature_root(root_model: type[RootModel]) -> object | None:
    """Return the feature *root_model* denotes, or None if it denotes none.

    A model root is returned as the bare model class, with the `Annotated`
    layer `denoted_type` wraps it in removed. A union root is returned
    whole, since that layer holds its discriminator. Only a root that is
    itself a union with no `None` arm counts: `is_union_alias` also looks
    through `list`, `dict` and `| None`, and none of those is a row of the
    union.
    """
    denoted = denoted_type(root_model)
    inner = get_args(denoted)[0] if get_origin(denoted) is Annotated else denoted
    if is_model_class(inner):
        return inner
    if (
        get_origin(inner) in (Union, types.UnionType)
        and types.NoneType not in get_args(inner)
        and is_union_alias(denoted)
    ):
        return denoted
    return None
