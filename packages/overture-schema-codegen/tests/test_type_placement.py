"""Tests for type placement module."""

from pathlib import PurePosixPath

import pytest
from codegen_test_support import (
    EMAIL_STR_SPEC,
    HTTP_URL_SPEC,
    STR_TYPE,
    FeatureWithDict,
    flat_specs_from_discovery,
    lookup_by_name,
    make_union_spec,
)
from pydantic import BaseModel, RootModel

import overture.schema.system.geometric as _system_geometric
import overture.schema.system.numeric as _system_numeric
from overture.schema.codegen.extraction.specs import (
    AnnotatedField,
    FieldSpec,
    ModelSpec,
    RecordSpec,
    SupplementarySpec,
    TypeIdentity,
)
from overture.schema.codegen.layout.type_collection import (
    collect_all_supplementary_types,
)
from overture.schema.codegen.markdown.link_computation import LinkContext, relative_link
from overture.schema.codegen.markdown.path_assignment import (
    GEOMETRIC_PAGE,
    NUMERIC_PAGE,
    build_placement_registry,
)
from overture.schema.codegen.markdown.pipeline import (
    partition_numeric_and_geometry_types,
)
from overture.schema.codegen.spec_discovery import extract_model_spec
from overture.schema.system.discovery import ModelKey

_NUMERIC_NAMES, _GEOMETRY_NAMES = partition_numeric_and_geometry_types(
    _system_numeric, _system_geometric
)

_SCHEMA_ROOT = "overture.schema"


def _build_registry(
    model_specs: list[RecordSpec],
) -> tuple[dict[TypeIdentity, PurePosixPath], dict[TypeIdentity, SupplementarySpec]]:
    """Build placement registry with standard aggregate names."""
    all_specs = collect_all_supplementary_types(model_specs)
    registry = build_placement_registry(
        model_specs, all_specs, _NUMERIC_NAMES, _GEOMETRY_NAMES, _SCHEMA_ROOT
    )
    return registry, all_specs


class TestRelativeLink:
    """Test relative path computation between pages."""

    def test_same_directory(self) -> None:
        source = PurePosixPath("buildings/building.md")
        target = PurePosixPath("buildings/facade_material.md")
        assert relative_link(source, target) == "facade_material.md"

    def test_sibling_directory(self) -> None:
        source = PurePosixPath("buildings/building.md")
        target = PurePosixPath("common/names/names.md")
        assert relative_link(source, target) == "../common/names/names.md"

    def test_within_common(self) -> None:
        source = PurePosixPath("common/names/names.md")
        target = PurePosixPath("common/sources/sources.md")
        assert relative_link(source, target) == "../sources/sources.md"

    def test_to_aggregate_page(self) -> None:
        source = PurePosixPath("common/names/names.md")
        target = PurePosixPath("system/numeric.md")
        assert relative_link(source, target) == "../../system/numeric.md"


class TestBuildPlacementRegistry:
    """Test the full placement registry builder with module-mirrored paths."""

    def test_features_at_theme_level(self) -> None:
        """Features land directly in their theme directory."""
        specs = flat_specs_from_discovery("buildings")
        registry, _ = _build_registry(specs)

        assert lookup_by_name(registry, "Building") == PurePosixPath(
            "buildings/building.md"
        )
        assert lookup_by_name(registry, "BuildingPart") == PurePosixPath(
            "buildings/building_part.md"
        )

    def test_shared_types_mirror_source_modules(self) -> None:
        """Shared types land in directories matching their module path."""
        specs = flat_specs_from_discovery("buildings")
        registry, _ = _build_registry(specs)

        names = {tid.name for tid in registry}
        if "Names" in names:
            assert str(lookup_by_name(registry, "Names")).startswith("common/")

    def test_no_duplicate_paths(self) -> None:
        """No two individual types share an output path."""
        specs = flat_specs_from_discovery()
        registry, _ = _build_registry(specs)

        aggregate_pages = {
            PurePosixPath("system/numeric.md"),
            PurePosixPath("system/geometric.md"),
        }
        individual = [p for p in registry.values() if p not in aggregate_pages]
        assert len(individual) == len(set(individual)), (
            "Duplicate output paths detected"
        )

    def test_aggregate_pages_under_system(self) -> None:
        """Numeric and geometry aggregate pages sit directly under system/."""
        assert NUMERIC_PAGE == PurePosixPath("system/numeric.md")
        assert GEOMETRIC_PAGE == PurePosixPath("system/geometric.md")

    def test_supplementary_types_nested_under_types(self) -> None:
        """Supplementary types in a feature directory go under types/."""
        specs = flat_specs_from_discovery("buildings")
        registry, _ = _build_registry(specs)

        # BuildingClass is a supplementary type from the buildings module
        assert lookup_by_name(registry, "BuildingClass") == PurePosixPath(
            "buildings/types/building_class.md"
        )

    def test_shared_types_not_nested(self) -> None:
        """Common/system supplementary types stay at their module-mirrored path."""
        specs = flat_specs_from_discovery("buildings")
        registry, _ = _build_registry(specs)

        # Names is from overture.schema.common -- no features there, no nesting
        names = {tid.name for tid in registry}
        if "Names" in names:
            path = str(lookup_by_name(registry, "Names"))
            assert path.startswith("common/")
            assert "/types/" not in path


class TestPlacementWithUnionSpec:
    """Tests for placement registry with UnionSpec."""

    def test_union_spec_gets_placement(self) -> None:
        """UnionSpec is placed alongside RecordSpec in the registry."""

        class Base(BaseModel):
            name: str

        class A(Base):
            x: int

        union_spec = make_union_spec(
            annotated_fields=[
                AnnotatedField(
                    field_spec=FieldSpec(
                        name="name",
                        shape=STR_TYPE,
                        description=None,
                        is_required=True,
                    ),
                    variant_sources=None,
                ),
            ],
            members=[A],
            common_base=Base,
            entry_point="test.package:TestUnion",
        )

        model_specs: list[ModelSpec] = [union_spec]
        all_specs = collect_all_supplementary_types(model_specs)
        registry = build_placement_registry(
            model_specs, all_specs, [], [], "test.package"
        )
        assert any(tid.name == "TestUnion" for tid in registry)


class TestLinkContextWithTypeIdentity:
    """Tests for LinkContext using TypeIdentity keys."""

    def test_same_name_different_identity_separate_paths(self) -> None:
        """Two types with the same name but different objects resolve to different paths."""
        obj_a = type("Address", (), {})
        obj_b = type("Address", (), {})
        registry = {
            TypeIdentity(obj_a, "Address"): PurePosixPath("places/types/address.md"),
            TypeIdentity(obj_b, "Address"): PurePosixPath("addresses/address.md"),
        }
        ctx = LinkContext(page_path=PurePosixPath("places/place.md"), registry=registry)
        assert ctx.resolve_link(TypeIdentity(obj_a, "Address")) == "types/address.md"
        assert (
            ctx.resolve_link(TypeIdentity(obj_b, "Address"))
            == "../addresses/address.md"
        )


class TestPydanticTypePlacement:
    """Tests for placement of Pydantic built-in types."""

    def test_pydantic_type_placed_under_module_dir(self) -> None:
        registry = build_placement_registry(
            model_specs=[],
            all_specs={HTTP_URL_SPEC.identity: HTTP_URL_SPEC},
            numeric_names=[],
            geometry_names=[],
            schema_root="overture.schema",
        )
        assert lookup_by_name(registry, "HttpUrl") == PurePosixPath(
            "pydantic/networks/http_url.md"
        )

    def test_multiple_pydantic_types_same_module(self) -> None:
        specs: dict[TypeIdentity, SupplementarySpec] = {
            HTTP_URL_SPEC.identity: HTTP_URL_SPEC,
            EMAIL_STR_SPEC.identity: EMAIL_STR_SPEC,
        }
        registry = build_placement_registry(
            model_specs=[],
            all_specs=specs,
            numeric_names=[],
            geometry_names=[],
            schema_root="overture.schema",
        )
        assert lookup_by_name(registry, "HttpUrl") == PurePosixPath(
            "pydantic/networks/http_url.md"
        )
        assert lookup_by_name(registry, "EmailStr") == PurePosixPath(
            "pydantic/networks/email_str.md"
        )


class _WrappedFeatureWithDict(RootModel[FeatureWithDict]):
    """A RootModel over a model registered on its own as well."""


class TestDuplicateFeatureIdentity:
    """Two features with one identity would share a registry entry."""

    def test_model_and_its_rootmodel_wrapper_raise(self) -> None:
        """A model and a RootModel over it are one identity, so placement raises.

        The model-rooted wrapper extracts as the model's `RecordSpec` under
        the wrapper's name. Registering both would place two pages under
        one key, and the second would silently replace the first.
        """
        model_specs: list[ModelSpec] = [
            spec
            for key, entry in [
                (_key("FeatureWithDict"), FeatureWithDict),
                (_key("_WrappedFeatureWithDict"), _WrappedFeatureWithDict),
            ]
            if (spec := extract_model_spec(key, entry)) is not None
        ]

        with pytest.raises(
            ValueError, match="FeatureWithDict.*_WrappedFeatureWithDict"
        ):
            build_placement_registry(model_specs, {}, [], [], "codegen_test_support")


def _key(name: str) -> ModelKey:
    return ModelKey(
        name=name.lower(), entry_point=f"codegen_test_support:{name}", tags=frozenset()
    )
