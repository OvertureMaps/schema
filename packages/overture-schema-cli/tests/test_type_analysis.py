"""Tests for type analysis and structural tuple functionality."""

from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, Discriminator, Field, TypeAdapter, ValidationError
from typing_extensions import TypeAliasType, TypeForm

from overture.schema.cli.type_analysis import (
    StructuralTuple,
    create_structural_tuple,
    extract_discriminator_path,
    get_or_create_structural_tuple,
    introspect_union,
)
from overture.schema.system.doc import DocumentedEnum
from overture.schema.transportation.segment import RoadSegment, Segment


def _error_tags(union: TypeForm[object], data: dict[str, object]) -> set[object]:
    """Return the discriminator tags Pydantic writes into *data*'s error locations."""
    with pytest.raises(ValidationError) as excinfo:
        TypeAdapter(union).validate_python(data)
    return {error["loc"][0] for error in excinfo.value.errors()}


class TestStructuralTuples:
    """Tests for creating structural tuples from error loc paths."""

    def test_simple_discriminated_union_structural_tuple(self) -> None:
        """Test structural tuple for simple discriminated union errors."""

        class ModelA(BaseModel):
            type: Literal["a"]
            required_a: int

        class ModelB(BaseModel):
            type: Literal["b"]
            required_b: int

        UnionType = Annotated[ModelA | ModelB, Field(discriminator="type")]

        loc = ("a", "required_a")
        metadata = introspect_union(UnionType)
        structural = create_structural_tuple(loc, metadata)
        assert structural == ("discriminator", "field")

    def test_mixed_union_structural_tuple(self) -> None:
        """Test structural tuple for mixed discriminated/non-discriminated union."""

        class ModelA(BaseModel):
            type: Literal["a"]
            required_a: int

        class Sources(BaseModel):
            datasets: list[str]

        DiscriminatedUnion = Annotated[ModelA, Field(discriminator="type")]
        MixedUnion = DiscriminatedUnion | Sources
        metadata = introspect_union(MixedUnion)

        # Test discriminated side
        loc1 = ("tagged-union[ModelA]", "a", "required_a")
        structural1 = create_structural_tuple(loc1, metadata)
        assert structural1 == ("union", "discriminator", "field")

        # Test non-discriminated side
        loc2 = ("Sources", "datasets")
        structural2 = create_structural_tuple(loc2, metadata)
        assert structural2 == ("model", "field")

    def test_list_context_structural_tuple(self) -> None:
        """Test structural tuple for union in list context."""

        class ModelA(BaseModel):
            type: Literal["a"]
            required_a: int

        UnionType = Annotated[ModelA, Field(discriminator="type")]

        loc = (1, "a", "required_a")
        metadata = introspect_union(list[UnionType])
        structural = create_structural_tuple(loc, metadata)
        assert structural == ("list_index", "discriminator", "field")

    def test_nested_discriminated_structural_tuple(self) -> None:
        """Test structural tuple for nested discriminated unions."""

        class Building(BaseModel):
            type: Literal["building"]
            height: float

        class RoadSegment(BaseModel):
            type: Literal["segment"]
            subtype: Literal["road"]
            road_class: str

        class RailSegment(BaseModel):
            type: Literal["segment"]
            subtype: Literal["rail"]
            rail_class: str

        class Sources(BaseModel):
            datasets: list[str]

        # Create nested discriminated unions
        SegmentUnion = Annotated[
            RoadSegment | RailSegment, Field(discriminator="subtype")
        ]
        FeatureUnion = Annotated[Building | SegmentUnion, Field(discriminator="type")]
        MixedUnion = FeatureUnion | Sources

        loc = ("tagged-union[SegmentUnion]", "segment", "road", "road_class")
        metadata = introspect_union(MixedUnion)
        structural = create_structural_tuple(loc, metadata)
        assert structural == ("union", "discriminator", "discriminator", "field")


class TestExtractDiscriminatorPath:
    """Tests for extract_discriminator_path function."""

    @pytest.mark.parametrize(
        "loc,structural,expected_path",
        [
            # Simple cases
            pytest.param(
                ("a", "field_name"),
                ("discriminator", "field"),
                ("a",),
                id="simple_discriminator",
            ),
            pytest.param(
                ("ModelA", "field_name"),
                ("model", "field"),
                ("ModelA",),
                id="simple_model",
            ),
            pytest.param(
                ("field_name",),
                ("field",),
                (),
                id="no_discriminator",
            ),
            # With list indices (should be excluded)
            pytest.param(
                (0, "a", "field_name"),
                ("list_index", "discriminator", "field"),
                ("a",),
                id="list_then_discriminator",
            ),
            pytest.param(
                (0, 1, "a", "field_name"),
                ("list_index", "list_index", "discriminator", "field"),
                ("a",),
                id="nested_list_then_discriminator",
            ),
            # Union markers (should be excluded)
            pytest.param(
                ("tagged-union[A]", "a", "field_name"),
                ("union", "discriminator", "field"),
                ("a",),
                id="union_with_discriminator",
            ),
            # Nested discriminators
            pytest.param(
                ("tagged-union[A]", "a", "b", "field_name"),
                ("union", "discriminator", "discriminator", "field"),
                ("a", "b"),
                id="nested_discriminators",
            ),
            # Complex case with list, union, and multiple discriminators
            pytest.param(
                (0, "tagged-union[A]", "a", "b", "field_name"),
                ("list_index", "union", "discriminator", "discriminator", "field"),
                ("a", "b"),
                id="complex_with_list_union_nested",
            ),
        ],
    )
    def test_extract_discriminator_path_variations(
        self,
        loc: tuple[str | int, ...],
        structural: StructuralTuple,
        expected_path: tuple[str | int, ...],
    ) -> None:
        """Test extract_discriminator_path with various input patterns."""
        result = extract_discriminator_path(loc, structural)
        assert result == expected_path


class _NamedA(BaseModel):
    type: Literal["a"]


class _NamedB(BaseModel):
    type: Literal["b"]


class _Unnamed(BaseModel):
    other: int


_Named = TypeAliasType(
    "_Named", Annotated[_NamedA | _NamedB, Field(discriminator="type")]
)


class TestIntrospectUnion:
    """Tests for introspect_union function."""

    def test_introspect_simple_discriminated_union(self) -> None:
        """Test introspection of a simple discriminated union."""

        class ModelA(BaseModel):
            type: Literal["a"]
            value: int

        class ModelB(BaseModel):
            type: Literal["b"]
            value: str

        UnionType = Annotated[ModelA | ModelB, Field(discriminator="type")]
        metadata = introspect_union(UnionType)

        assert metadata.is_discriminated is True
        assert metadata.discriminator_field == "type"
        assert "a" in metadata.discriminator_to_model
        assert "b" in metadata.discriminator_to_model
        assert metadata.discriminator_to_model["a"] == ModelA
        assert metadata.discriminator_to_model["b"] == ModelB

    def test_introspect_named_union(self) -> None:
        """A union named with `TypeAliasType` introspects as the union it names."""
        metadata = introspect_union(_Named)

        assert metadata.discriminator_field == "type"
        assert metadata.discriminator_to_model == {"a": _NamedA, "b": _NamedB}

    def test_introspect_named_union_as_a_member(self) -> None:
        """A named union inside a larger union is introspected as a nested union."""
        metadata = introspect_union(_Unnamed | _Named)

        assert len(metadata.nested_unions) == 1
        assert metadata.discriminator_to_model == {"a": _NamedA, "b": _NamedB}

    def test_introspect_non_discriminated_union(self) -> None:
        """Test introspection of a non-discriminated union."""

        class ModelA(BaseModel):
            field_a: int

        class ModelB(BaseModel):
            field_b: str

        UnionType = ModelA | ModelB
        metadata = introspect_union(UnionType)

        assert metadata.is_discriminated is False
        assert metadata.discriminator_field is None
        assert "ModelA" in metadata.model_name_to_model
        assert "ModelB" in metadata.model_name_to_model

    def test_introspect_list_of_union(self) -> None:
        """Test introspection unwraps list types correctly."""

        class ModelA(BaseModel):
            type: Literal["a"]

        UnionType = Annotated[ModelA, Field(discriminator="type")]
        ListType = list[UnionType]

        metadata = introspect_union(ListType)

        # Should unwrap the list and introspect the inner union
        assert metadata.is_discriminated is True
        assert metadata.discriminator_field == "type"
        assert "a" in metadata.discriminator_to_model


class TestDiscriminatorDiscovery:
    """Tests for runtime discriminator field discovery (not hardcoded)."""

    def test_nonstandard_discriminator_field_name(self) -> None:
        """Discriminator field not named type/theme/subtype is discovered at runtime."""

        class Cat(BaseModel):
            kind: Literal["cat"]
            indoor: bool

        class Dog(BaseModel):
            kind: Literal["dog"]
            breed: str

        UnionType = Annotated[Cat | Dog, Field(discriminator="kind")]
        metadata = introspect_union(UnionType)

        assert metadata.is_discriminated is True
        assert metadata.discriminator_field == "kind"
        assert metadata.discriminator_to_model["cat"] == Cat
        assert metadata.discriminator_to_model["dog"] == Dog

    def test_enum_discriminator_keyed_by_error_location_tag(self) -> None:
        """An enum-valued arm is keyed by the value Pydantic puts in error locations.

        `Kind` formats as `Class.MEMBER` through `str()` and `format()`, so the
        key matches the location only if it is built from the member's value.
        """

        class Kind(str, DocumentedEnum):
            CAT = ("cat", "A cat.")
            DOG = ("dog", "A dog.")

            def __str__(self) -> str:
                return f"{type(self).__name__}.{self.name}"

            def __format__(self, format_spec: str) -> str:
                return str(self)

        class Cat(BaseModel):
            kind: Literal[Kind.CAT]
            indoor: bool

        class Dog(BaseModel):
            kind: Literal[Kind.DOG]
            breed: str

        UnionType = Annotated[Cat | Dog, Field(discriminator="kind")]
        metadata = introspect_union(UnionType)

        assert _error_tags(UnionType, {"kind": "cat"}) == {"cat"}
        assert metadata.discriminator_to_model.get("cat") is Cat
        assert metadata.discriminator_to_model.get("dog") is Dog

    def test_segment_subtype_keyed_by_error_location_tag(self) -> None:
        """Segment's arms are keyed `road`, the tag in a road segment's error locations."""
        metadata = introspect_union(Segment)

        assert _error_tags(Segment, {"subtype": "road"}) == {"road"}
        assert metadata.discriminator_to_model.get("road") is RoadSegment

    def test_non_discriminator_literal_fields_excluded(self) -> None:
        """Literal fields that aren't the discriminator are not in the mapping."""

        class Building(BaseModel):
            type: Literal["building"]
            status: Literal["active"]

        class Place(BaseModel):
            type: Literal["place"]
            status: Literal["active"]

        UnionType = Annotated[Building | Place, Field(discriminator="type")]
        metadata = introspect_union(UnionType)

        assert "building" in metadata.discriminator_to_model
        assert "place" in metadata.discriminator_to_model
        assert "active" not in metadata.discriminator_to_model

    def test_callable_discriminator_extracts_field_name(self) -> None:
        """Callable discriminators (Feature.field_discriminator) are supported."""

        class ModelA(BaseModel):
            kind: Literal["a"]

        class ModelB(BaseModel):
            kind: Literal["b"]

        def get_kind(data: object) -> str | None:
            return data.get("kind") if isinstance(data, dict) else None

        get_kind._field_name = "kind"  # type: ignore[attr-defined]

        UnionType = Annotated[
            ModelA | ModelB, Field(discriminator=Discriminator(get_kind))
        ]
        metadata = introspect_union(UnionType)

        assert metadata.is_discriminated is True
        assert metadata.discriminator_field == "kind"
        assert metadata.discriminator_to_model["a"] == ModelA
        assert metadata.discriminator_to_model["b"] == ModelB


class TestStructuralTupleCaching:
    """Tests for structural tuple caching functionality."""

    def test_cache_reduces_redundant_computation(self) -> None:
        """Test that cache prevents redundant structural tuple computation."""

        class Building(BaseModel):
            type: Literal["building"]
            height: float

        UnionType = Annotated[Building, Field(discriminator="type")]
        metadata = introspect_union(UnionType)

        # Simulate systematic errors - same pattern with different indices
        locs = [
            (0, "tagged-union[type]", "building", "height"),
            (1, "tagged-union[type]", "building", "height"),
            (2, "tagged-union[type]", "building", "height"),
            (3, "tagged-union[type]", "building", "height"),
        ]

        cache: dict = {}

        # Process all locations with caching
        for loc in locs:
            structural = get_or_create_structural_tuple(loc, metadata, cache)
            assert structural == ("list_index", "union", "discriminator", "field")

        # Cache should contain all 4 unique locations
        assert len(cache) == 4
        assert all(loc in cache for loc in locs)

    def test_cache_handles_identical_patterns(self) -> None:
        """Test that identical error patterns are cached efficiently."""

        class Place(BaseModel):
            type: Literal["place"]
            name: str

        UnionType = Annotated[Place, Field(discriminator="type")]
        metadata = introspect_union(UnionType)

        # Same location tuple used multiple times
        loc = ("tagged-union[type]", "place", "name")

        cache: dict = {}

        # First call - cache miss
        structural1 = get_or_create_structural_tuple(loc, metadata, cache)
        assert len(cache) == 1

        # Second call - cache hit
        structural2 = get_or_create_structural_tuple(loc, metadata, cache)
        assert len(cache) == 1  # Still only one entry

        # Results should be identical
        assert structural1 == structural2
        assert structural1 == ("union", "discriminator", "field")

    def test_cache_optional(self) -> None:
        """Test that caching is optional and None cache works."""

        class Connector(BaseModel):
            type: Literal["connector"]
            connectors: list[str]

        UnionType = Annotated[Connector, Field(discriminator="type")]
        metadata = introspect_union(UnionType)

        loc = ("tagged-union[type]", "connector", "connectors", 0)

        # Should work without cache
        structural = get_or_create_structural_tuple(loc, metadata, None)
        assert structural == ("union", "discriminator", "field", "list_index")
