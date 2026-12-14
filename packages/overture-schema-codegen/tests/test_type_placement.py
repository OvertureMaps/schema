"""Tests for type placement module."""

import sys
import types
from pathlib import PurePosixPath
from typing import Any

import pytest
from codegen_test_support import (
    EMAIL_STR_SPEC,
    HTTP_URL_SPEC,
    STR_TYPE,
    flat_specs_from_discovery,
    lookup_by_name,
    make_union_spec,
    spec_for_model,
)
from pydantic import BaseModel, create_model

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
    generate_markdown_pages,
    partition_numeric_and_geometry_types,
)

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


_COLLIDE = "overture.schema.collide"


def _register_module(monkeypatch: pytest.MonkeyPatch, leaf: str) -> str:
    """Register an empty file module under the collision package and return its name."""
    name = f"{_COLLIDE}.{leaf}"
    monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    return name


def _model_using(
    module: str, model_name: str, **field_types: type[BaseModel]
) -> tuple[type[BaseModel], str]:
    """Create a model in *module* with a field per *field_types*, plus its entry point."""
    fields: dict[str, Any] = {
        name: (field_type, ...) for name, field_type in field_types.items()
    }
    model = create_model(model_name, __module__=module, **fields)
    return model, f"{module}:{model_name}"


def _thing(module: str, field: str) -> type[BaseModel]:
    """Create a class named `Thing` in *module* with a single int field."""
    fields: dict[str, Any] = {field: (int, ...)}
    return create_model("Thing", __module__=module, **fields)


class TestSameNamedTypesInSiblingModules:
    """Two types with one class name in sibling file modules get separate pages."""

    @pytest.fixture
    def specs(self, monkeypatch: pytest.MonkeyPatch) -> tuple[RecordSpec, RecordSpec]:
        a, b = (_register_module(monkeypatch, leaf) for leaf in ("a", "b"))
        only_a = create_model("OnlyA", __module__=a, extra=(int, ...))
        model_a, entry_a = _model_using(
            a, "ModelA", thing=_thing(a, "one"), only_a=only_a
        )
        model_b, entry_b = _model_using(b, "ModelB", thing=_thing(b, "two"))
        return (
            spec_for_model(model_a, entry_point=entry_a),
            spec_for_model(model_b, entry_point=entry_b),
        )

    def test_each_type_gets_its_own_page(
        self, specs: tuple[RecordSpec, RecordSpec]
    ) -> None:
        registry, _ = _build_registry(list(specs))

        things = sorted(path for tid, path in registry.items() if tid.name == "Thing")
        assert things == [
            PurePosixPath("collide/types/a/thing.md"),
            PurePosixPath("collide/types/b/thing.md"),
        ]

    def test_types_that_do_not_collide_keep_their_paths(
        self, specs: tuple[RecordSpec, RecordSpec]
    ) -> None:
        registry, _ = _build_registry(list(specs))

        assert lookup_by_name(registry, "ModelA") == PurePosixPath("collide/model_a.md")
        assert lookup_by_name(registry, "OnlyA") == PurePosixPath(
            "collide/types/only_a.md"
        )

    def test_rendered_pages_have_their_own_fields_and_links(
        self, specs: tuple[RecordSpec, RecordSpec]
    ) -> None:
        pages = {
            page.path: page.content
            for page in generate_markdown_pages(list(specs), _SCHEMA_ROOT)
        }

        thing_a = pages[PurePosixPath("collide/types/a/thing.md")]
        thing_b = pages[PurePosixPath("collide/types/b/thing.md")]
        assert "`one`" in thing_a
        assert "`two`" not in thing_a
        assert "`two`" in thing_b
        assert "`one`" not in thing_b
        assert "ModelA" in thing_a
        assert "ModelB" not in thing_a
        assert "ModelB" in thing_b
        assert "(types/a/thing.md)" in pages[PurePosixPath("collide/model_a.md")]
        assert "(types/b/thing.md)" in pages[PurePosixPath("collide/model_b.md")]

    def test_every_page_is_written_once(
        self, specs: tuple[RecordSpec, RecordSpec]
    ) -> None:
        paths = [
            page.path for page in generate_markdown_pages(list(specs), _SCHEMA_ROOT)
        ]

        assert len(paths) == len(set(paths))


class TestSameNamedModelsInSiblingModules:
    """Two models with one class name in sibling file modules get separate pages."""

    def test_each_model_gets_its_own_page(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a, b = (_register_module(monkeypatch, leaf) for leaf in ("a", "b"))
        specs = [
            spec_for_model(
                create_model("Place", __module__=module, value=(int, ...)),
                entry_point=f"{module}:Place",
            )
            for module in (a, b)
        ]

        registry, _ = _build_registry(specs)

        assert sorted(registry.values())[:2] == [
            PurePosixPath("collide/a/place.md"),
            PurePosixPath("collide/b/place.md"),
        ]


class TestCollisionThatCannotBeSeparated:
    """Types that share a name and a module cannot get separate pages."""

    def test_error_names_both_types_and_the_module(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a = _register_module(monkeypatch, "a")
        b = _register_module(monkeypatch, "b")
        model_one, entry_one = _model_using(a, "ModelOne", thing=_thing(a, "one"))
        model_two, entry_two = _model_using(b, "ModelTwo", thing=_thing(a, "two"))
        specs = [
            spec_for_model(model_one, entry_point=entry_one),
            spec_for_model(model_two, entry_point=entry_two),
        ]

        with pytest.raises(ValueError, match="same page") as raised:
            _build_registry(specs)

        message = str(raised.value)
        assert message.count("Thing (module overture.schema.collide.a)") == 2
        assert "collide/types/a/thing.md" in message
