"""Tests for the discovery-to-spec bridge.

A RootModel entry point is routed by what its root denotes. A union or a
model root is a feature: `extract_model_spec` extracts it under the
wrapper's name. A scalar or container root has no record structure, so
`extract_model_spec` skips it and `extract_alias_spec` documents it as a
named alias for markdown.
"""

from typing import Annotated, get_args

import pytest
from codegen_test_support import (
    FeatureWithDict,
    NamedVehicleUnion,
    RenamedVehicleUnion,
    TestEnumDiscriminatorUnion,
    TollChargesByVehicleType,
)
from pydantic import Field, RootModel
from typing_extensions import TypeAliasType

from overture.schema.codegen.extraction.field import MapOf
from overture.schema.codegen.extraction.specs import (
    NewTypeSpec,
    RecordSpec,
    UnionSpec,
)
from overture.schema.codegen.extraction.type_analyzer import UnsupportedUnionError
from overture.schema.codegen.spec_discovery import (
    extract_alias_spec,
    extract_model_spec,
)
from overture.schema.system.discovery import ModelKey

_ROOTMODEL_KEY = ModelKey(
    name="toll_charges",
    entry_point="codegen_test_support:TollChargesByVehicleType",
    tags=frozenset(),
)
_MODEL_KEY = ModelKey(
    name="dictfeat",
    entry_point="codegen_test_support:FeatureWithDict",
    tags=frozenset(),
)


def test_rootmodel_entry_point_is_not_a_model_spec() -> None:
    """A RootModel produces no `ModelSpec`, so expression generation skips it.

    A RootModel serializes as its bare root value and has no record
    structure, so extracting it as a top-level `RecordSpec` would invent a
    spurious `root` column. `extract_model_spec` returns None so it drops
    out of the feature/union specs the pipelines consume.
    """
    assert extract_model_spec(_ROOTMODEL_KEY, TollChargesByVehicleType) is None


def test_rootmodel_entry_point_extracts_alias_spec() -> None:
    """A RootModel entry point documents as a `NewTypeSpec` alias.

    Entry points contribute custom classes, not only tables: an extension
    may register a RootModel as a type used as a field elsewhere. So the
    markdown side documents it as a named alias over its bare root shape.
    """
    spec = extract_alias_spec(TollChargesByVehicleType)

    assert isinstance(spec, NewTypeSpec)
    assert spec.name == "TollChargesByVehicleType"
    assert isinstance(spec.shape, MapOf)


def test_non_rootmodel_entry_point_has_no_alias() -> None:
    """A plain model contributes no alias -- it is a feature, not an alias."""
    assert extract_alias_spec(FeatureWithDict) is None
    assert isinstance(extract_model_spec(_MODEL_KEY, FeatureWithDict), RecordSpec)


def _key(cls: type) -> ModelKey:
    return _key_named(cls.__name__)


def _key_named(name: str) -> ModelKey:
    return ModelKey(
        name=name.lower(),
        entry_point=f"codegen_test_support:{name}",
        tags=frozenset(),
    )


class WrappedFeatureWithDict(RootModel[FeatureWithDict]):
    """A feature, named by a RootModel over a plain model."""


def test_union_rooted_entry_point_extracts_as_the_union() -> None:
    """A RootModel over a discriminated union is that union, named by the wrapper."""
    spec = extract_model_spec(_key(NamedVehicleUnion), NamedVehicleUnion)
    bare = extract_model_spec(_key(NamedVehicleUnion), TestEnumDiscriminatorUnion)

    assert isinstance(spec, UnionSpec)
    assert isinstance(bare, UnionSpec)
    assert spec.name == "NamedVehicleUnion"
    assert spec.description == NamedVehicleUnion.__doc__
    assert spec.members == bare.members
    assert spec.discriminator_field == bare.discriminator_field == "subtype"
    assert spec.discriminator_mapping == bare.discriminator_mapping
    assert extract_alias_spec(NamedVehicleUnion) is None


NamedVehicleAlias = TypeAliasType("NamedVehicleAlias", TestEnumDiscriminatorUnion)


def test_union_alias_entry_point_extracts_as_the_union() -> None:
    """A `TypeAliasType` over a discriminated union is that union, named by its entry point."""
    spec = extract_model_spec(_key_named("NamedVehicleAlias"), NamedVehicleAlias)
    bare = extract_model_spec(_key(NamedVehicleUnion), TestEnumDiscriminatorUnion)

    assert isinstance(spec, UnionSpec)
    assert isinstance(bare, UnionSpec)
    assert spec.name == "NamedVehicleAlias"
    assert (
        spec.description == bare.description == "Union with enum-valued discriminator"
    )
    assert spec.members == bare.members
    assert spec.discriminator_mapping == bare.discriminator_mapping
    assert spec.source_annotation is TestEnumDiscriminatorUnion


class RootModelOverVehicleAlias(RootModel[NamedVehicleAlias]):
    """A vehicle segment, named by a RootModel over a named union."""


def test_rootmodel_over_a_union_alias_extracts_as_the_union() -> None:
    spec = extract_model_spec(
        _key(RootModelOverVehicleAlias), RootModelOverVehicleAlias
    )

    assert isinstance(spec, UnionSpec)
    assert spec.name == "RootModelOverVehicleAlias"
    assert spec.description == RootModelOverVehicleAlias.__doc__
    assert spec.discriminator_field == "subtype"
    assert extract_alias_spec(RootModelOverVehicleAlias) is None


NamedFeatureWithDict = TypeAliasType(
    "NamedFeatureWithDict",
    Annotated[FeatureWithDict, Field(description="A named feature with dicts.")],
)


class RootModelOverModelAlias(RootModel[NamedFeatureWithDict]):
    pass


@pytest.mark.parametrize("entry", [NamedFeatureWithDict, RootModelOverModelAlias])
def test_model_alias_extracts_as_the_model(entry: object) -> None:
    """A `TypeAliasType` over a model is that model, bare or under a RootModel."""
    spec = extract_model_spec(_MODEL_KEY, entry)

    assert isinstance(spec, RecordSpec)
    assert spec.source_type is FeatureWithDict
    assert spec.description == "A named feature with dicts."
    assert extract_alias_spec(entry) is None


def test_nested_rootmodel_extracts_as_the_innermost_root() -> None:
    spec = extract_model_spec(_key(RenamedVehicleUnion), RenamedVehicleUnion)

    assert isinstance(spec, UnionSpec)
    assert spec.name == "RenamedVehicleUnion"
    assert spec.discriminator_field == "subtype"


def test_model_rooted_entry_point_extracts_as_the_model() -> None:
    """A RootModel over a model serializes as that model, so it is a feature."""
    spec = extract_model_spec(_key(WrappedFeatureWithDict), WrappedFeatureWithDict)
    bare = extract_model_spec(_MODEL_KEY, FeatureWithDict)

    assert isinstance(spec, RecordSpec)
    assert isinstance(bare, RecordSpec)
    assert spec.name == "WrappedFeatureWithDict"
    assert spec.description == WrappedFeatureWithDict.__doc__
    assert [f.name for f in spec.fields] == [f.name for f in bare.fields]
    assert extract_alias_spec(WrappedFeatureWithDict) is None


class UndocumentedFeatureWithDict(RootModel[FeatureWithDict]):
    pass


class UndocumentedVehicleUnion(RootModel[TestEnumDiscriminatorUnion]):
    pass


def test_undocumented_model_rooted_entry_point_keeps_the_model_description() -> None:
    """A wrapper without a docstring falls back to its root's description.

    A class does not inherit `__doc__`, so pydantic's `RootModel` docstring
    does not count as the wrapper's.
    """
    spec = extract_model_spec(
        _key(UndocumentedFeatureWithDict), UndocumentedFeatureWithDict
    )
    bare = extract_model_spec(_MODEL_KEY, FeatureWithDict)

    assert isinstance(spec, RecordSpec)
    assert isinstance(bare, RecordSpec)
    assert spec.description == bare.description == "A feature with dict fields."


def test_undocumented_union_rooted_entry_point_keeps_the_union_description() -> None:
    spec = extract_model_spec(_key(UndocumentedVehicleUnion), UndocumentedVehicleUnion)
    bare = extract_model_spec(
        _key(UndocumentedVehicleUnion), TestEnumDiscriminatorUnion
    )

    assert isinstance(spec, UnionSpec)
    assert isinstance(bare, UnionSpec)
    assert bare.description is not None
    assert spec.description == bare.description


class VehicleUnionList(RootModel[list[TestEnumDiscriminatorUnion]]):
    """A list of vehicle segments."""


class VehicleUnionMap(RootModel[dict[str, TestEnumDiscriminatorUnion]]):
    """Vehicle segments keyed by name."""


class OptionalVehicleUnion(RootModel[TestEnumDiscriminatorUnion | None]):
    """A vehicle segment, or None."""


@pytest.mark.parametrize(
    "wrapper", [VehicleUnionList, VehicleUnionMap, OptionalVehicleUnion]
)
def test_container_or_optional_union_root_is_not_the_union(
    wrapper: type[RootModel],
) -> None:
    """Only a root that is itself a union, with no `None` arm, is a union feature.

    A list or dict of union arms, or an optional union, is not a row of the
    union, so it takes the alias path. That path cannot document a union of
    models and raises, as it does for every RootModel on `main`, rather than
    generating the union's checks against a shape they do not fit.
    """
    assert extract_model_spec(_key(wrapper), wrapper) is None
    with pytest.raises(UnsupportedUnionError):
        extract_alias_spec(wrapper)


class ScalarUnion(RootModel[int | str]):
    """A value that is an integer or a string."""


class ModelOrScalarUnion(RootModel[FeatureWithDict | int]):
    """A feature, or an integer."""


@pytest.mark.parametrize("wrapper", [ScalarUnion, ModelOrScalarUnion])
def test_non_model_union_root_is_not_the_union(wrapper: type[RootModel]) -> None:
    """A union of arms that are not all models is not a union feature.

    It is a union by shape, but `extract_union` cannot resolve its arms to
    models, so it takes the alias path, which raises as it does on `main`.
    """
    assert extract_model_spec(_key(wrapper), wrapper) is None
    with pytest.raises(UnsupportedUnionError):
        extract_alias_spec(wrapper)


def test_annotated_model_entry_point_extracts_as_the_model() -> None:
    """An `Annotated[Model, Field(...)]` entry point is that model.

    It is named by the model class, not the entry point, and its `Field`
    description replaces the model's docstring. It is not an alias.
    """
    entry = Annotated[FeatureWithDict, Field(description="An annotated feature.")]

    spec = extract_model_spec(_key(WrappedFeatureWithDict), entry)
    bare = extract_model_spec(_MODEL_KEY, FeatureWithDict)

    assert isinstance(spec, RecordSpec)
    assert isinstance(bare, RecordSpec)
    assert spec.name == "FeatureWithDict"
    assert spec.description == "An annotated feature."
    assert [f.name for f in spec.fields] == [f.name for f in bare.fields]
    assert extract_alias_spec(entry) is None


def test_undescribed_annotated_model_entry_point_keeps_the_model_description() -> None:
    entry = Annotated[FeatureWithDict, Field(min_length=1)]

    spec = extract_model_spec(_MODEL_KEY, entry)

    assert isinstance(spec, RecordSpec)
    assert spec.description == "A feature with dict fields."


class ScalarRooted(RootModel[int]):
    """A count."""


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(Annotated[ScalarRooted, Field(description="x")], id="scalar"),
        pytest.param(
            Annotated[TollChargesByVehicleType, Field(description="x")], id="map"
        ),
        pytest.param(
            Annotated[WrappedFeatureWithDict, Field(description="x")], id="model"
        ),
    ],
)
def test_annotated_rootmodel_entry_point_is_not_a_record(entry: object) -> None:
    """`Annotated` does not make a RootModel a plain model.

    A RootModel is a model class, so extracting it under `Annotated` as one
    would invent a spurious `root` column. A scalar-, map- or model-rooted
    RootModel under `Annotated` produces no spec, as on `main`.
    """
    wrapper = get_args(entry)[0]

    assert extract_model_spec(_key(wrapper), entry) is None


def test_annotated_union_rooted_entry_point_extracts_as_on_main() -> None:
    """A union-rooted RootModel under `Annotated` is a union, as on `main`.

    `is_union_alias` looks through the RootModel to the arms of its root, so
    the entry extracts as a `UnionSpec` named by the entry point -- without
    the discriminator, which the root's own `Annotated` layer holds and the
    outer `Annotated` does not.
    """
    entry = Annotated[NamedVehicleUnion, Field(description="An annotated union.")]

    spec = extract_model_spec(_key(NamedVehicleUnion), entry)
    bare = extract_model_spec(_key(NamedVehicleUnion), TestEnumDiscriminatorUnion)

    assert isinstance(spec, UnionSpec)
    assert isinstance(bare, UnionSpec)
    assert spec.name == "NamedVehicleUnion"
    assert spec.members == bare.members
    assert spec.discriminator_field is None


def test_plain_model_needs_no_wellformed_entry_point() -> None:
    """Only a union alias or a RootModel is named by its entry point.

    A plain model is named by its class, so a key whose entry point is not
    `module:Class` extracts as it does on `main` rather than raising.
    """
    key = ModelKey(name="x", entry_point="nocolon", tags=frozenset())

    spec = extract_model_spec(key, FeatureWithDict)

    assert isinstance(spec, RecordSpec)
    assert spec.name == "FeatureWithDict"


def test_scalar_rooted_entry_point_needs_no_wellformed_entry_point() -> None:
    """A RootModel that is no feature is skipped before its name is needed."""
    key = ModelKey(name="x", entry_point="nocolon", tags=frozenset())

    assert extract_model_spec(key, VehicleUnionList) is None


class UndocumentedRenamedVehicleUnion(RootModel[NamedVehicleUnion]):
    pass


class OwnFieldVehicleUnion(RootModel[TestEnumDiscriminatorUnion]):
    """The wrapper's docstring, which its own root `Field` outranks."""

    root: TestEnumDiscriminatorUnion = Field(description="The wrapper's own field.")


class DocumentedOverOwnField(RootModel[OwnFieldVehicleUnion]):
    """The outer wrapper's docstring."""


class UndocumentedDescribedModelRoot(
    RootModel[Annotated[FeatureWithDict, Field(description="The root's field.")]]
):
    pass


class DocumentedDescribedModelRoot(
    RootModel[Annotated[FeatureWithDict, Field(description="The root's field.")]]
):
    """The wrapper's docstring."""


@pytest.mark.parametrize(
    ("wrapper", "description"),
    [
        # An undocumented outer layer falls through to the inner wrapper's
        # docstring, not to the union alias's description.
        (UndocumentedRenamedVehicleUnion, NamedVehicleUnion.__doc__),
        # A documented wrapper outranks the description of the alias it wraps.
        (NamedVehicleUnion, NamedVehicleUnion.__doc__),
        # A `Field` the wrapper declares on its own root outranks its docstring.
        (OwnFieldVehicleUnion, "The wrapper's own field."),
        # Outside in: an outer docstring outranks an inner layer's own `Field`.
        (DocumentedOverOwnField, "The outer wrapper's docstring."),
        # A `Field` in the root annotation describes the root, inside the wrapper.
        (UndocumentedDescribedModelRoot, "The root's field."),
        (DocumentedDescribedModelRoot, "The wrapper's docstring."),
    ],
)
def test_description_is_read_outside_in(
    wrapper: type[RootModel], description: str
) -> None:
    """Each layer offers its own `Field`, its docstring, then its root annotation's `Field`.

    The outermost layer that offers one wins; the root type's own description
    is the last resort. Pydantic merges the root annotation's `Field` into the
    root `FieldInfo`, so a wrapper's own `Field` is told apart by comparing the
    two: an alias and an inline `Annotated` root are the same at runtime.
    """
    spec = extract_model_spec(_key(wrapper), wrapper)

    assert spec is not None
    assert spec.description == description


class OwnFieldScalarRoot(RootModel[int]):
    """The wrapper's docstring, which its own root `Field` outranks."""

    root: int = Field(description="The wrapper's own field.")


class UndocumentedOverScalarWrapper(RootModel[OwnFieldScalarRoot]):
    pass


class DocumentedOverScalarWrapper(RootModel[OwnFieldScalarRoot]):
    """The outer wrapper's docstring."""


class UndocumentedOverDocumentedScalar(RootModel[DocumentedOverScalarWrapper]):
    pass


class DocumentedDescribedScalarRoot(
    RootModel[Annotated[int, Field(description="The root's field.")]]
):
    """The wrapper's docstring."""


class UndocumentedDescribedScalarRoot(
    RootModel[Annotated[int, Field(description="The root's field.")]]
):
    pass


@pytest.mark.parametrize(
    ("wrapper", "description"),
    [
        (OwnFieldScalarRoot, "The wrapper's own field."),
        (UndocumentedOverScalarWrapper, "The wrapper's own field."),
        (DocumentedOverScalarWrapper, "The outer wrapper's docstring."),
        (UndocumentedOverDocumentedScalar, "The outer wrapper's docstring."),
        (DocumentedDescribedScalarRoot, "The wrapper's docstring."),
        (UndocumentedDescribedScalarRoot, "The root's field."),
    ],
)
def test_alias_description_is_read_outside_in(
    wrapper: type[RootModel], description: str
) -> None:
    """A scalar-rooted RootModel reads its layers in the order a feature does."""
    spec = extract_alias_spec(wrapper)

    assert spec is not None
    assert spec.description == description
