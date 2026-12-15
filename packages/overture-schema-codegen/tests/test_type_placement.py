"""Tests for type placement module."""

import sys
import types
from collections.abc import Sequence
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
    NewTypeSpec,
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
from overture.schema.codegen.spec_discovery import extract_model_spec
from overture.schema.system.discovery import discover_models

_NUMERIC_NAMES, _GEOMETRY_NAMES = partition_numeric_and_geometry_types(
    _system_numeric, _system_geometric
)

_SCHEMA_ROOT = "overture.schema"


def _build_registry(
    model_specs: Sequence[ModelSpec],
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

    def test_aggregate_pages_under_system(self) -> None:
        """Numeric and geometry aggregate pages sit directly under system/."""
        assert NUMERIC_PAGE == PurePosixPath("system/numeric.md")
        assert GEOMETRIC_PAGE == PurePosixPath("system/geometric.md")

    def test_supplementary_types_nested_under_types(self) -> None:
        """Supplementary types in a feature directory go under types/."""
        specs = flat_specs_from_discovery("buildings")
        registry, _ = _build_registry(specs)

        # BuildingClass is defined in overture.schema.buildings.building
        assert lookup_by_name(registry, "BuildingClass") == PurePosixPath(
            "buildings/types/building/building_class.md"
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


def _register_module(
    monkeypatch: pytest.MonkeyPatch, leaf: str, *, package: bool = False
) -> str:
    """Register an empty module under the collision package and return its name."""
    name = f"{_COLLIDE}.{leaf}"
    module = types.ModuleType(name)
    if package:
        module.__path__ = []
    monkeypatch.setitem(sys.modules, name, module)
    return name


def _make_class(module: str, name: str, **field_types: Any) -> type[BaseModel]:
    """Create a model class *name* in *module*; each field_types value is a type."""
    fields: dict[str, Any] = {key: (value, ...) for key, value in field_types.items()}
    return create_model(name, __module__=module, **fields)


def _model_spec(module: str, name: str, **field_types: Any) -> RecordSpec:
    """Extract a model defined in *module*, with the entry point `module:name`."""
    return spec_for_model(
        _make_class(module, name, **field_types), entry_point=f"{module}:{name}"
    )


def _paths_named(
    registry: dict[TypeIdentity, PurePosixPath], name: str
) -> list[PurePosixPath]:
    """Return the sorted pages of every type called *name*."""
    return sorted(path for tid, path in registry.items() if tid.name == name)


class TestTypePathsIncludeTheirModule:
    """A type's directory is its whole module path, file module included."""

    @pytest.fixture
    def specs(self, monkeypatch: pytest.MonkeyPatch) -> list[RecordSpec]:
        a, b = (_register_module(monkeypatch, leaf) for leaf in ("a", "b"))
        return [
            _model_spec(
                a,
                "ModelA",
                thing=_make_class(a, "Thing", one=int),
                only_a=_make_class(a, "OnlyA", extra=int),
            ),
            _model_spec(b, "ModelB", thing=_make_class(b, "Thing", two=int)),
        ]

    def test_same_named_types_get_their_own_pages(
        self, specs: list[RecordSpec]
    ) -> None:
        registry, _ = _build_registry(specs)

        assert _paths_named(registry, "Thing") == [
            PurePosixPath("collide/types/a/thing.md"),
            PurePosixPath("collide/types/b/thing.md"),
        ]

    def test_a_type_without_a_namesake_is_in_its_module_too(
        self, specs: list[RecordSpec]
    ) -> None:
        registry, _ = _build_registry(specs)

        assert lookup_by_name(registry, "OnlyA") == PurePosixPath(
            "collide/types/a/only_a.md"
        )

    def test_models_stay_in_their_package_directory(
        self, specs: list[RecordSpec]
    ) -> None:
        registry, _ = _build_registry(specs)

        assert lookup_by_name(registry, "ModelA") == PurePosixPath("collide/model_a.md")
        assert lookup_by_name(registry, "ModelB") == PurePosixPath("collide/model_b.md")

    def test_a_path_does_not_depend_on_other_types(
        self, specs: list[RecordSpec]
    ) -> None:
        """Adding a same-named type in a sibling module moves nothing."""
        alone, _ = _build_registry(specs[:1])
        together, _ = _build_registry(specs)

        assert alone == {tid: together[tid] for tid in alone}

    def test_a_model_package_decides_where_types_nest(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`types/` goes after the nearest model package, so adding one moves types."""
        feature = _register_module(monkeypatch, "m")
        leaf = _register_module(monkeypatch, "sub.leaf")
        sub = _register_module(monkeypatch, "sub", package=True)
        spec = _model_spec(feature, "ModelM", thing=_make_class(leaf, "Thing", one=int))
        other = _model_spec(sub, "ModelS", one=int)

        alone, _ = _build_registry([spec])
        together, _ = _build_registry([spec, other])

        assert lookup_by_name(alone, "Thing") == PurePosixPath(
            "collide/types/sub/leaf/thing.md"
        )
        assert lookup_by_name(together, "Thing") == PurePosixPath(
            "collide/sub/types/leaf/thing.md"
        )

    def test_rendered_pages_have_their_own_fields_and_links(
        self, specs: list[RecordSpec]
    ) -> None:
        pages = {
            page.path: page.content
            for page in generate_markdown_pages(specs, _SCHEMA_ROOT)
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

    def test_every_page_is_written_once(self, specs: list[RecordSpec]) -> None:
        pages = generate_markdown_pages(specs, _SCHEMA_ROOT)

        paths = [page.path for page in pages]
        assert len(paths) == len(set(paths))

    def test_three_modules(self, monkeypatch: pytest.MonkeyPatch) -> None:
        modules = [_register_module(monkeypatch, leaf) for leaf in ("a", "b", "c")]
        specs = [
            _model_spec(m, f"Model{i}", thing=_make_class(m, "Thing", value=int))
            for i, m in enumerate(modules)
        ]

        registry, _ = _build_registry(specs)

        assert _paths_named(registry, "Thing") == [
            PurePosixPath(f"collide/types/{leaf}/thing.md") for leaf in "abc"
        ]


class TestPackagesAndFileModules:
    """A package's own types sit in its directory; a file module adds one level."""

    def test_package_type_and_file_type(self, monkeypatch: pytest.MonkeyPatch) -> None:
        feature = _register_module(monkeypatch, "m")
        package = _register_module(monkeypatch, "sub", package=True)
        in_file = _register_module(monkeypatch, "sub.a")
        spec = _model_spec(
            feature,
            "ModelM",
            package_thing=_make_class(package, "Thing", one=int),
            file_thing=_make_class(in_file, "Thing", two=int),
        )

        registry, _ = _build_registry([spec])

        assert _paths_named(registry, "Thing") == [
            PurePosixPath("collide/types/sub/a/thing.md"),
            PurePosixPath("collide/types/sub/thing.md"),
        ]

    def test_package_that_is_also_the_feature_directory(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`x/__init__.py`, `x/a.py` and `x/x.py` each define a `Thing`."""
        x = _register_module(monkeypatch, "x", package=True)
        x_a = _register_module(monkeypatch, "x.a")
        x_x = _register_module(monkeypatch, "x.x")
        specs = [
            _model_spec(x, "M1", thing=_make_class(x, "Thing", one=int)),
            _model_spec(x_a, "M2", thing=_make_class(x_a, "Thing", two=int)),
            _model_spec(x_x, "M3", thing=_make_class(x_x, "Thing", three=int)),
        ]

        registry, _ = _build_registry(specs)

        assert _paths_named(registry, "Thing") == [
            PurePosixPath("collide/x/types/a/thing.md"),
            PurePosixPath("collide/x/types/thing.md"),
            PurePosixPath("collide/x/types/x/thing.md"),
        ]

    def test_file_module_named_like_its_package(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`sub/__init__.py` and `sub/sub.py` each define a `Thing`."""
        feature = _register_module(monkeypatch, "m")
        sub = _register_module(monkeypatch, "sub", package=True)
        sub_sub = _register_module(monkeypatch, "sub.sub")
        spec = _model_spec(
            feature,
            "ModelM",
            outer=_make_class(sub, "Thing", one=int),
            inner=_make_class(sub_sub, "Thing", two=int),
        )

        registry, _ = _build_registry([spec])

        assert _paths_named(registry, "Thing") == [
            PurePosixPath("collide/types/sub/sub/thing.md"),
            PurePosixPath("collide/types/sub/thing.md"),
        ]


class TestLeadingUnderscores:
    """Docusaurus skips `_`-prefixed directories, so paths never contain one."""

    def test_private_module_becomes_a_plain_directory(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        feature = _register_module(monkeypatch, "m")
        common = _register_module(monkeypatch, "_common")
        spec = _model_spec(
            feature, "ModelM", roof=_make_class(common, "RoofShape", one=int)
        )

        registry, _ = _build_registry([spec])

        assert lookup_by_name(registry, "RoofShape") == PurePosixPath(
            "collide/types/common/roof_shape.md"
        )

    def test_modules_that_meet_once_stripped_fail(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        feature = _register_module(monkeypatch, "m")
        private = _register_module(monkeypatch, "_common")
        public = _register_module(monkeypatch, "common")
        spec = _model_spec(
            feature,
            "ModelM",
            first=_make_class(private, "Thing", one=int),
            second=_make_class(public, "Thing", two=int),
        )

        with pytest.raises(ValueError, match="same page") as raised:
            _build_registry([spec])

        assert "module overture.schema.collide._common" in str(raised.value)
        assert "module overture.schema.collide.common" in str(raised.value)
        assert "Leading underscores are dropped" in str(raised.value)

    def test_private_class_name_becomes_a_plain_page_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a = _register_module(monkeypatch, "a")
        spec = _model_spec(a, "ModelA", thing=_make_class(a, "_Hidden", one=int))

        registry, _ = _build_registry([spec])

        assert lookup_by_name(registry, "_Hidden") == PurePosixPath(
            "collide/types/a/hidden.md"
        )

    def test_class_names_that_meet_once_stripped_fail(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a = _register_module(monkeypatch, "a")
        spec = _model_spec(
            a,
            "ModelA",
            first=_make_class(a, "_Thing", one=int),
            second=_make_class(a, "Thing", two=int),
        )

        with pytest.raises(ValueError, match="same page") as raised:
            _build_registry([spec])

        assert "Leading underscores are dropped" in str(raised.value)
        assert "snake_case" in str(raised.value)

    def test_class_named_only_with_underscores_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a = _register_module(monkeypatch, "a")
        spec = _model_spec(a, "ModelA", thing=_make_class(a, "_", one=int))

        with pytest.raises(ValueError, match="page would have no name"):
            _build_registry([spec])

    def test_model_in_a_private_package_and_its_types(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        private = _register_module(monkeypatch, "_private", package=True)
        spec = _model_spec(
            private, "ModelP", thing=_make_class(private, "Thing", one=int)
        )

        registry, _ = _build_registry([spec])

        assert lookup_by_name(registry, "ModelP") == PurePosixPath(
            "collide/private/model_p.md"
        )
        assert lookup_by_name(registry, "Thing") == PurePosixPath(
            "collide/private/types/thing.md"
        )

    def test_module_named_only_with_underscores_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        feature = _register_module(monkeypatch, "m")
        odd = _register_module(monkeypatch, "__")
        spec = _model_spec(feature, "ModelM", thing=_make_class(odd, "Thing", one=int))

        with pytest.raises(ValueError, match="Cannot place Thing"):
            _build_registry([spec])


class TestSameNamedModels:
    """Models that would share a page fail generation; they are not moved."""

    def test_record_models(self, monkeypatch: pytest.MonkeyPatch) -> None:
        a, b = (_register_module(monkeypatch, leaf) for leaf in ("a", "b"))
        specs = [_model_spec(a, "Place", one=int), _model_spec(b, "Place", two=int)]

        with pytest.raises(ValueError, match="same page") as raised:
            _build_registry(specs)

        message = str(raised.value)
        assert "Place (model overture.schema.collide.a:Place)" in message
        assert "Place (model overture.schema.collide.b:Place)" in message
        assert "snake_case" not in message

    def test_union_models(self, monkeypatch: pytest.MonkeyPatch) -> None:
        a, b = (_register_module(monkeypatch, leaf) for leaf in ("a", "b"))
        specs = [
            make_union_spec("Place", entry_point=f"{a}:Place"),
            make_union_spec("Place", entry_point=f"{b}:Place"),
        ]

        with pytest.raises(ValueError, match="same page") as raised:
            _build_registry(specs)

        assert "Place (model overture.schema.collide.a:Place)" in str(raised.value)
        assert "typing" not in str(raised.value)

    def test_models_in_different_packages_are_fine(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a = _register_module(monkeypatch, "a", package=True)
        b = _register_module(monkeypatch, "b", package=True)
        specs = [_model_spec(a, "Place", one=int), _model_spec(b, "Place", two=int)]

        registry, _ = _build_registry(specs)

        assert _paths_named(registry, "Place") == [
            PurePosixPath("collide/a/place.md"),
            PurePosixPath("collide/b/place.md"),
        ]


class TestTypesThatCannotHaveTheirOwnPage:
    """Types that would still share a page fail generation, naming each one."""

    @pytest.mark.parametrize("name", ["Numeric", "Geometric"])
    def test_a_type_on_an_aggregate_page(
        self, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """Only the aggregated types share `system/numeric.md` and `geometric.md`."""
        system = _make_class("overture.schema.system", name, one=int)
        spec = _model_spec(_register_module(monkeypatch, "a"), "ModelA", thing=system)

        with pytest.raises(ValueError, match="same page") as raised:
            _build_registry([spec])

        assert f"system/{name.lower()}.md" in str(raised.value)
        assert f"{name} (module overture.schema.system)" in str(raised.value)
        assert "aggregate page" in str(raised.value)

    def test_a_type_without_a_module(self) -> None:
        orphan = NewTypeSpec(
            name="Orphan", description=None, shape=STR_TYPE, source_type=object()
        )

        with pytest.raises(ValueError, match="Cannot place Orphan"):
            build_placement_registry(
                [], {orphan.identity: orphan}, [], [], _SCHEMA_ROOT
            )

    def test_same_name_in_one_module(self, monkeypatch: pytest.MonkeyPatch) -> None:
        a = _register_module(monkeypatch, "a")
        b = _register_module(monkeypatch, "b")
        specs = [
            _model_spec(a, "ModelOne", thing=_make_class(a, "Thing", one=int)),
            _model_spec(b, "ModelTwo", thing=_make_class(a, "Thing", two=int)),
        ]

        with pytest.raises(ValueError, match="same page") as raised:
            _build_registry(specs)

        message = str(raised.value)
        assert message.count("Thing (module overture.schema.collide.a)") == 2
        assert "collide/types/a/thing.md" in message
        assert "Rename one of them" in message
        assert "snake_case" not in message
        assert "underscore" not in message

    def test_names_that_are_the_same_in_snake_case(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a = _register_module(monkeypatch, "a")
        spec = _model_spec(
            a,
            "ModelA",
            first=_make_class(a, "HTTPUrl", one=int),
            second=_make_class(a, "HttpUrl", two=int),
        )

        with pytest.raises(ValueError, match="same page") as raised:
            _build_registry([spec])

        message = str(raised.value)
        assert "HTTPUrl" in message
        assert "HttpUrl" in message
        assert "snake_case" in message

    def test_names_that_are_the_same_in_snake_case_in_different_modules(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a, b = (_register_module(monkeypatch, leaf) for leaf in ("a", "b"))
        specs = [
            _model_spec(a, "ModelA", thing=_make_class(a, "HTTPUrl", one=int)),
            _model_spec(b, "ModelB", thing=_make_class(b, "HttpUrl", two=int)),
        ]

        registry, _ = _build_registry(specs)

        assert sorted(
            path for tid, path in registry.items() if tid.name.lower() == "httpurl"
        ) == [
            PurePosixPath("collide/types/a/http_url.md"),
            PurePosixPath("collide/types/b/http_url.md"),
        ]


# Model pages of the theme packages, unchanged by the type placement rule.
_THEME_MODEL_PAGES = [
    "addresses/address.md",
    "base/bathymetry.md",
    "base/infrastructure.md",
    "base/land.md",
    "base/land_cover.md",
    "base/land_use.md",
    "base/water.md",
    "buildings/building.md",
    "buildings/building_part.md",
    "divisions/division.md",
    "divisions/division_area.md",
    "divisions/division_boundary.md",
    "places/place.md",
    "transportation/connector.md",
    "transportation/segment.md",
]


@pytest.fixture(scope="module")
def placed() -> tuple[dict[TypeIdentity, PurePosixPath], list[ModelSpec]]:
    """The placement of every discovered theme model and the types it uses."""
    specs = [
        spec
        for key, cls in discover_models().items()
        if (spec := extract_model_spec(key, cls)) is not None
    ]
    registry, _ = _build_registry(specs)
    return registry, specs


class TestThemePlacement:
    """Invariants checked on the discovered theme models."""

    def test_model_pages_do_not_move(
        self, placed: tuple[dict[TypeIdentity, PurePosixPath], list[ModelSpec]]
    ) -> None:
        registry, specs = placed

        assert sorted(str(registry[s.identity]) for s in specs) == _THEME_MODEL_PAGES

    def test_every_page_has_one_type(
        self, placed: tuple[dict[TypeIdentity, PurePosixPath], list[ModelSpec]]
    ) -> None:
        registry, specs = placed
        pages = [
            p for p in registry.values() if p not in (NUMERIC_PAGE, GEOMETRIC_PAGE)
        ]

        assert len(pages) == len(set(pages))
        assert all(spec.identity in registry for spec in specs)

    def test_no_directory_starts_with_an_underscore(
        self, placed: tuple[dict[TypeIdentity, PurePosixPath], list[ModelSpec]]
    ) -> None:
        registry, _ = placed

        assert [
            p for p in registry.values() if any(x.startswith("_") for x in p.parts)
        ] == []

    def test_types_from_file_modules_are_under_their_module(
        self, placed: tuple[dict[TypeIdentity, PurePosixPath], list[ModelSpec]]
    ) -> None:
        registry, _ = placed

        roof = next(p for tid, p in registry.items() if tid.name == "RoofShape")
        assert roof == PurePosixPath("buildings/types/common/roof_shape.md")
