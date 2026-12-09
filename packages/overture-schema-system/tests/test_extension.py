"""Unit tests for the generic model extension mechanism.

These tests deliberately use local, non-Feature models to prove the mechanism is generic over any
pydantic `BaseModel`, not tied to Overture's `Feature` base class.
"""

import logging
from typing import Annotated, ForwardRef, Literal, NewType, Union, cast, get_args

import pytest
import typing_extensions as te
from pydantic import (
    BaseModel,
    Field,
    RootModel,
    Tag,
    TypeAdapter,
    ValidationError,
    computed_field,
)
from typing_extensions import TypeForm

from overture.schema.system.extension import (
    SelfReferentialRootError,
    applied_extension_names,
    applied_extensions,
    create_extended_model,
    extends,
    extension_targets,
    validate_extension_name,
)
from overture.schema.system.typing_util import (
    is_newtype,
    model_types,
    union_discriminator,
)


class Target(BaseModel):
    name: str


class OtherTarget(BaseModel):
    label: str


class Unrelated(BaseModel):
    value: int


# ---------------------------------------------------------------------------
# Target validation
# ---------------------------------------------------------------------------


def test_extends_accepts_basemodel_targets() -> None:
    @extends(Target)
    class Single(BaseModel):
        x: int

    @extends(Target, OtherTarget)
    class Multi(BaseModel):
        x: int

    assert extension_targets(Single) == (Target,)
    assert extension_targets(Multi) == (Target, OtherTarget)


def test_extends_accepts_union_and_newtype_targets() -> None:
    Aliased = NewType("Aliased", Target)

    @extends(Target | OtherTarget)
    class OnUnion(BaseModel):
        x: int

    @extends(Aliased)
    class OnAlias(BaseModel):
        x: int

    assert extension_targets(OnUnion) == (Target | OtherTarget,)
    assert extension_targets(OnAlias) == (Aliased,)


def test_extends_rejects_non_model_targets() -> None:
    # The ignores feed deliberately invalid targets past `ExtensionTarget` to
    # exercise the runtime gate that backs the static one.
    with pytest.raises(TypeError):
        extends(int)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        extends("not a model")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        extends()  # at least one target required


def test_extends_rejects_non_basemodel_decoratee() -> None:
    class PlainClass:
        pass

    with pytest.raises(TypeError, match="can only be applied to pydantic `BaseModel`"):
        extends(Target)(PlainClass)  # type: ignore[type-var]


def test_extends_rejects_partial_model_union() -> None:
    with pytest.raises(TypeError):
        extends(Target | int)  # type: ignore[arg-type]


def test_extends_rejects_rootmodel_with_non_model_root() -> None:
    class IntRoot(RootModel[int]):
        pass

    # A RootModel target is an alias over its root; a scalar root resolves to no
    # models, so there is nothing to extend.
    with pytest.raises(TypeError):
        extends(IntRoot)
    with pytest.raises(TypeError):
        extends(Target | IntRoot)


def test_extends_accepts_rootmodel_over_models() -> None:
    class Pair(RootModel[Target | OtherTarget]):
        pass

    @extends(Pair)
    class PairExt(BaseModel):
        x: int

    # Alias semantics: a RootModel whose root resolves to models is a valid target.
    assert extension_targets(PairExt) == (Pair,)


# ---------------------------------------------------------------------------
# extension_targets detection across BaseModel and RootModel extensions
# ---------------------------------------------------------------------------


def test_extension_targets_on_decorated_model() -> None:
    @extends(Target)
    class Ext(BaseModel):
        extra: str

    assert extension_targets(Ext) == (Target,)


def test_extension_targets_on_decorated_rootmodel() -> None:
    @extends(Target, OtherTarget)
    class Scalar(RootModel[Annotated[int, Field(ge=0)]]):
        pass

    assert extension_targets(Scalar) == (Target, OtherTarget)


def test_extension_targets_returns_empty_for_non_extension() -> None:
    ScalarNewType = NewType("ScalarNewType", Annotated[int, Field(ge=0)])
    assert extension_targets(Target) == ()
    assert extension_targets(int) == ()
    assert extension_targets(ScalarNewType) == ()
    assert extension_targets(Annotated[int, Field(ge=0)]) == ()


# ---------------------------------------------------------------------------
# validate_extension_name
# ---------------------------------------------------------------------------


def test_validate_extension_name_accepts_valid_identifiers() -> None:
    validate_extension_name("operating_hours")
    validate_extension_name("capacity2")


@pytest.mark.parametrize(
    "name", ["_secret", "model_stuff", "not-an-identifier", "class", "copy"]
)
def test_validate_extension_name_rejects_unsafe_field_names(name: str) -> None:
    @extends(Target)
    class Ext(BaseModel):
        note: str

    # Underscore names would silently become private attributes, `model_` names hit
    # Pydantic's protected namespace, `BaseModel` attribute names would shadow
    # inherited behavior on every model, and the rest cannot be referenced by
    # generated code.
    with pytest.raises(ValueError, match="cannot be used as a field name"):
        validate_extension_name(name)
    with pytest.raises(ValueError, match="cannot be used as a field name"):
        create_extended_model(Target, {name: Ext})


# ---------------------------------------------------------------------------
# create_extended_model
# ---------------------------------------------------------------------------


def _as_model_class(extended: object) -> type[BaseModel]:
    """Narrow a rewritten type expression back to a model class for assertions.

    `create_extended_model` is deliberately `object -> object`; tests that
    assert model behaviour narrow the result first, like any caller that
    knows it supplied a model class must.
    """
    assert isinstance(extended, type) and issubclass(extended, BaseModel)
    return extended


def _field(model: BaseModel, name: str) -> object:
    return cast(object, getattr(model, name))


def test_create_extended_model_adds_field_to_target() -> None:
    @extends(Target)
    class Ext(BaseModel):
        note: str

    extended = _as_model_class(create_extended_model(Target, {"ext": Ext}))

    assert extended is not Target
    assert issubclass(extended, Target)
    assert "ext" in extended.model_fields
    # Field is optional with default None.
    assert _field(extended(name="x"), "ext") is None
    instance = extended(name="x", ext=Ext(note="hello"))
    ext = _field(instance, "ext")
    assert isinstance(ext, Ext)
    assert ext.note == "hello"


def test_create_extended_model_identity_for_non_matching_target() -> None:
    @extends(Target)
    class Ext(BaseModel):
        note: str

    # Unrelated is not a Target subclass — returned unchanged.
    assert create_extended_model(Unrelated, {"ext": Ext}) is Unrelated


def test_create_extended_model_double_application_is_noop() -> None:
    @extends(Target)
    class Ext(BaseModel):
        note: str

    extensions = {"ext": Ext}
    once = create_extended_model(Target, extensions)
    twice = create_extended_model(once, extensions)
    # Already applied — no new subclass is created.
    assert twice is once


def test_create_extended_model_skips_field_name_collision() -> None:
    class HasName(BaseModel):
        name: str

    @extends(HasName)
    class Ext(BaseModel):
        note: str

    # Extension field name collides with an existing field on the target.
    assert create_extended_model(HasName, {"name": Ext}) is HasName


def test_create_extended_model_no_collision_warning_for_non_target(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class HasNote(BaseModel):
        note: str

    @extends(Target)
    class Ext(BaseModel):
        x: int

    # HasNote shares a field name with the extension but is not one of its targets --
    # it must pass through silently, without a spurious collision warning.
    with caplog.at_level(logging.WARNING):
        assert create_extended_model(HasNote, {"note": Ext}) is HasNote
    assert "collides" not in caplog.text


def test_create_extended_model_skips_alias_collision(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Aliased(BaseModel):
        internal: str = Field(alias="ext")

    @extends(Aliased)
    class Ext(BaseModel):
        x: int

    # The extension field name matches an existing field's payload-level alias.
    with caplog.at_level(logging.WARNING):
        assert create_extended_model(Aliased, {"ext": Ext}) is Aliased
    assert "collides" in caplog.text


def test_create_extended_model_skips_computed_field_collision() -> None:
    class WithComputed(BaseModel):
        first: str

        @computed_field  # type: ignore[prop-decorator]
        @property
        def ext(self) -> str:
            return self.first

    @extends(WithComputed)
    class Ext(BaseModel):
        x: int

    assert create_extended_model(WithComputed, {"ext": Ext}) is WithComputed


def test_create_extended_model_skips_computed_field_alias_collision() -> None:
    # A computed field's serialization alias occupies its payload key just as a
    # regular field alias does; applying an extension over it would produce
    # duplicate keys in `model_dump_json(by_alias=True)`.
    class WithAliasedComputed(BaseModel):
        first: str

        @computed_field(alias="ext")  # type: ignore[prop-decorator]
        @property
        def something(self) -> str:
            return self.first

    @extends(WithAliasedComputed)
    class Ext(BaseModel):
        x: int

    assert (
        create_extended_model(WithAliasedComputed, {"ext": Ext}) is WithAliasedComputed
    )


def test_create_extended_model_preserves_forward_ref_union_arms() -> None:
    # `X | Y` raises on arms that don't implement `|` (an unresolved
    # ForwardRef); the union rebuild must extend the model arms without
    # crashing on the unresolved ones.
    @extends(Target)
    class Ext(BaseModel):
        note: str

    alias = Union[Target, "NeverDefined"]  # type: ignore[name-defined] # noqa: F821

    extended = create_extended_model(alias, {"ext": Ext})
    assert extended is not alias
    arms = get_args(extended)
    extended_target = next(
        a for a in arms if isinstance(a, type) and issubclass(a, Target)
    )
    assert "ext" in extended_target.model_fields
    assert any(isinstance(a, ForwardRef) for a in arms)


def test_create_extended_model_skips_class_attribute_collision() -> None:
    class WithMethod(BaseModel):
        first: str

        def ext(self) -> str:
            return self.first

    @extends(WithMethod)
    class Ext(BaseModel):
        x: int

    # `ext` is a method on the target; a field with that name would shadow it.
    assert create_extended_model(WithMethod, {"ext": Ext}) is WithMethod


def test_create_extended_model_leaves_scalar_rootmodel_unchanged() -> None:
    class IntRoot(RootModel[int]):
        pass

    @extends(Target)
    class Ext(BaseModel):
        x: int

    # A scalar root contains nothing to extend: the exact same class comes back, so
    # code constructing it via `root=` is untouched.
    assert create_extended_model(IntRoot, {"ext": Ext}) is IntRoot


def test_create_extended_model_rewrites_rootmodel_union_root() -> None:
    class Road(BaseModel):
        kind: Literal["road"] = "road"

    class Rail(BaseModel):
        kind: Literal["rail"] = "rail"

    class Segment(RootModel[Annotated[Road | Rail, Field(discriminator="kind")]]):
        def which(self) -> str:
            return self.root.kind

    @extends(Road)
    class Ext(BaseModel):
        note: str

    rebuilt = _as_model_class(create_extended_model(Segment, {"ext": Ext}))

    # Rebuilt as a subclass: identity changes, construction and methods survive.
    assert rebuilt is not Segment
    assert issubclass(rebuilt, Segment)
    assert rebuilt.__name__ == Segment.__name__
    assert rebuilt.model_fields["root"].discriminator == "kind"
    # The targeted arm accepts extension data through the root; the other arm and
    # `root=` construction still work.
    v = rebuilt.model_validate({"kind": "road", "ext": {"note": "hi"}})
    assert isinstance(v, Segment)
    assert v.which() == "road"
    assert v.model_dump()["ext"]["note"] == "hi"
    rail_instance = rebuilt(root=Rail())
    assert isinstance(rail_instance, Segment)
    assert rail_instance.which() == "rail"


def test_create_extended_model_rootmodel_identity_when_nothing_applies() -> None:
    class Pair(RootModel[Target | OtherTarget]):
        pass

    @extends(Unrelated)
    class Ext(BaseModel):
        x: int

    # No arm is targeted -- the exact same class comes back.
    assert create_extended_model(Pair, {"ext": Ext}) is Pair


def test_create_extended_model_rootmodel_double_application_is_noop() -> None:
    class Pair(RootModel[Target | OtherTarget]):
        pass

    @extends(Target)
    class Ext(BaseModel):
        x: int

    extensions = {"ext": Ext}
    once = create_extended_model(Pair, extensions)
    assert once is not Pair
    twice = create_extended_model(once, extensions)
    assert twice is once


def test_create_extended_model_rootmodel_target_applies_to_arms() -> None:
    class Pair(RootModel[Target | OtherTarget]):
        pass

    # Alias semantics: targeting the RootModel targets its root's models, wherever
    # they appear -- including as individually registered entries.
    @extends(Pair)
    class Ext(BaseModel):
        x: int

    extensions = {"ext": Ext}
    extended_target = _as_model_class(create_extended_model(Target, extensions))
    assert extended_target is not Target
    assert "ext" in extended_target.model_fields
    assert create_extended_model(Unrelated, extensions) is Unrelated


def test_create_extended_model_self_referential_rootmodel_raises() -> None:
    class Loop(RootModel):
        root: "Loop | Target"

    Loop.model_rebuild()

    @extends(Target)
    class Ext(BaseModel):
        x: int

    with pytest.raises(TypeError, match="self-referential"):
        create_extended_model(Loop, {"ext": Ext})


def test_create_extended_model_accepts_rootmodel_extension() -> None:
    # An extension may itself be a RootModel: the added field holds it and
    # validates as its bare root value.
    @extends(Target)
    class Hours(RootModel[list[str]]):
        pass

    extended = _as_model_class(create_extended_model(Target, {"hours": Hours}))
    v = extended.model_validate({"name": "x", "hours": ["09:00-17:00"]})
    assert v.model_dump()["hours"] == ["09:00-17:00"]


def test_create_extended_model_recurses_into_union() -> None:
    @extends(Target)
    class Ext(BaseModel):
        note: str

    union = Target | Unrelated
    extended = create_extended_model(union, {"ext": Ext})

    arms = {arm.__name__: arm for arm in get_args(extended)}
    # The Target arm gains the field; the Unrelated arm is untouched.
    assert "ext" in arms["Target"].model_fields
    assert arms["Unrelated"] is Unrelated


def test_extends_union_alias_target_end_to_end() -> None:
    class RoadSeg(BaseModel):
        kind: Literal["road"] = "road"

    class RailSeg(BaseModel):
        kind: Literal["rail"] = "rail"

    # A Segment-shaped discriminated union alias used as the extension *target*.
    SegmentAlias = Annotated[
        Annotated[RoadSeg, Tag("road")] | Annotated[RailSeg, Tag("rail")],
        Field(discriminator="kind"),
    ]

    @extends(SegmentAlias)
    class Ext(BaseModel):
        note: str

    extensions = {"ext": Ext}

    # Each member model gains the field, matched through the union-alias target.
    for member in (RoadSeg, RailSeg):
        extended_member = _as_model_class(create_extended_model(member, extensions))
        assert "ext" in extended_member.model_fields

    # Rebuilding the alias itself keeps its shape: discriminator and per-arm tags survive.
    extended_alias = create_extended_model(SegmentAlias, extensions)
    assert union_discriminator(extended_alias) == "kind"
    assert all("ext" in model.model_fields for model in model_types(extended_alias))

    # A discriminated payload carrying the extension field validates against the alias.
    segment: object = TypeAdapter(
        cast("TypeForm[object]", extended_alias)
    ).validate_python({"kind": "rail", "ext": {"note": "hi"}})
    assert isinstance(segment, RailSeg)
    ext = _field(segment, "ext")
    assert isinstance(ext, Ext)
    assert ext.note == "hi"


def test_create_extended_model_no_collision_warning_for_untargeted_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    @extends(Target)
    class Ext(BaseModel):
        note: str

    class HasExtField(BaseModel):
        ext: str

    extensions = {"ext": Ext}
    # HasExtField is not a target of the extension, so its `ext` field is not a
    # collision worth warning about.
    with caplog.at_level(logging.WARNING):
        result = create_extended_model(HasExtField, extensions)
    assert result is HasExtField
    assert not caplog.records


def test_create_extended_model_recurses_into_newtype() -> None:
    @extends(Target)
    class Ext(BaseModel):
        note: str

    Aliased = NewType("Aliased", Target)
    extended = create_extended_model(Aliased, {"ext": Ext})
    assert is_newtype(extended)
    supertype = _as_model_class(
        extended.__supertype__  # type: ignore[attr-defined]
    )
    assert "ext" in supertype.model_fields
    # The rebuilt alias keeps the original's identity attributes.
    assert extended.__name__ == "Aliased"  # type: ignore[attr-defined]
    assert extended.__module__ == Aliased.__module__


def test_create_extended_model_rootmodel_scalar_extension_field_type() -> None:
    @extends(Target)
    class Scalar(RootModel[Annotated[int, Field(ge=0, le=10)]]):
        pass

    extended = _as_model_class(create_extended_model(Target, {"scalar": Scalar}))

    assert "scalar" in extended.model_fields
    instance = extended.model_validate({"name": "x", "scalar": 5})
    scalar = _field(instance, "scalar")
    assert isinstance(scalar, Scalar)
    assert scalar.root == 5
    # The constraint carried by the RootModel root is enforced on the target.
    with pytest.raises(ValidationError):
        extended.model_validate({"name": "x", "scalar": 99})


def test_applied_extensions_reflects_merged_fields() -> None:
    @extends(Target)
    class Ext(BaseModel):
        note: str

    extended = _as_model_class(create_extended_model(Target, {"ext": Ext}))

    assert applied_extensions(extended) == frozenset({"ext"})


def test_applied_extensions_empty_for_plain_model() -> None:
    assert applied_extensions(Target) == frozenset()


class TestDuplicateDeclarationsMerge:
    def test_stacked_extends_decorators_merge_targets(self) -> None:
        @extends(OtherTarget)
        @extends(Target)
        class Both(BaseModel):
            note: str = ""

        # Bottom-up application: the inner (earlier) declaration comes first,
        # and neither is silently dropped.
        assert extension_targets(Both) == (Target, OtherTarget)

    def test_stacked_decorators_deduplicate(self) -> None:
        @extends(Target, OtherTarget)
        @extends(Target)
        class Dup(BaseModel):
            note: str = ""

        assert extension_targets(Dup) == (Target, OtherTarget)

    def test_subclass_declaration_shadows_inherited(self) -> None:
        @extends(Target)
        class Parent(BaseModel):
            note: str = ""

        @extends(OtherTarget)
        class Child(Parent):
            pass

        # A subclass speaks for itself; it does not merge with what it
        # inherits (which stays introspectable on the parent).
        assert extension_targets(Child) == (OtherTarget,)
        assert extension_targets(Parent) == (Target,)

    def test_stacked_extends_decorators_on_rootmodel(self) -> None:
        @extends(OtherTarget)
        @extends(Target)
        class ScalarBoth(RootModel[int]):
            pass

        assert extension_targets(ScalarBoth) == (Target, OtherTarget)


class TestUnhashableTargets:
    def test_merge_deduplicates_by_equality_not_hash(self) -> None:
        # A valid target need not be hashable: Annotated[Model, []] resolves
        # to a model but carries unhashable metadata. Merging must not
        # require hashing.
        listy = Annotated[Target, []]

        @extends(listy, OtherTarget)
        @extends(listy)
        class Both(BaseModel):
            note: str = ""

        assert extension_targets(Both) == (listy, OtherTarget)


class TestContractHardening:
    def test_non_extension_in_mapping_is_ignored(self) -> None:
        # A plain model with no extension targets in the mapping is a silent no-op.
        assert create_extended_model(Target, {"other": OtherTarget}) is Target

    def test_typing_extensions_newtype_target_is_recognized(self) -> None:
        # `typing_extensions.NewType` instances are not instances of
        # `typing.NewType`; target validation and application must accept both.
        te_target = te.NewType("te_target", Target)

        @extends(te_target)
        class Ext(BaseModel):
            note: str = ""

        assert extension_targets(Ext) == (te_target,)
        extended = _as_model_class(create_extended_model(Target, {"ext": Ext}))
        assert "ext" in extended.model_fields

    def test_rebuilt_newtype_preserves_identity_metadata(self) -> None:
        @extends(Target)
        class Ext(BaseModel):
            note: str = ""

        Alias = NewType("Alias", Target)
        # A custom qualname distinguishes restoration from what a bare
        # NewType("Alias", ...) rebuild would stamp anyway.
        Alias.__qualname__ = "SomeNamespace.Alias"
        Alias.__doc__ = "An alias with prose."
        extended_alias = create_extended_model(Alias, {"cap": Ext})
        assert extended_alias is not Alias
        assert getattr(extended_alias, "__module__", None) == Alias.__module__
        assert getattr(extended_alias, "__qualname__", None) == "SomeNamespace.Alias"
        assert extended_alias.__doc__ == "An alias with prose."

    def test_self_referential_root_raises_dedicated_error(self) -> None:
        class Loop(RootModel):
            root: "Loop | Target"

        Loop.model_rebuild()

        @extends(Target)
        class Ext(BaseModel):
            x: int

        with pytest.raises(SelfReferentialRootError):
            create_extended_model(Loop, {"loop_ext": Ext})

    def test_applied_extension_names_tolerates_self_referential_root(self) -> None:
        # The aggregation helper feeds warning reporting, which must not
        # abort the extension pass on an entry that cannot have been extended.
        class Loop(RootModel):
            root: "Loop | Target"

        Loop.model_rebuild()
        assert applied_extension_names(Loop) == frozenset()

    def test_applied_extension_names_propagates_unrelated_type_errors(self) -> None:
        # Only the self-referential root case is tolerated; any other
        # TypeError raised while inspecting the input must propagate.
        class HostileAlias(NewType):
            @property  # type: ignore[override]
            def __supertype__(self) -> object:
                raise TypeError("hostile supertype")

            @__supertype__.setter
            def __supertype__(self, value: object) -> None:
                pass

        with pytest.raises(TypeError, match="hostile supertype"):
            applied_extension_names(HostileAlias("HostileAlias", Target))


class TestRootModelDefaultFidelity:
    """Extending a RootModel must not change its root's requiredness."""

    def _ext(self) -> type[BaseModel]:
        @extends(Target)
        class Ext(BaseModel):
            note: str = ""

        return Ext

    def test_defaulted_root_stays_constructible(self) -> None:
        class DefaultedRoot(RootModel[Target]):
            root: Target = Target(name="d")

        extended = _as_model_class(
            create_extended_model(DefaultedRoot, {"fidelity_ext": self._ext()})
        )
        assert extended is not DefaultedRoot
        assert extended.model_fields["root"].is_required() is False
        instance = extended()
        assert instance.root.name == "d"  # type: ignore[attr-defined]
        # The default is carried verbatim (defaults are not re-validated),
        # while explicit payloads validate against the extended root.
        validated = extended.model_validate(
            {"name": "x", "fidelity_ext": {"note": "n"}}
        )
        assert validated.root.fidelity_ext.note == "n"  # type: ignore[attr-defined]

    def test_default_factory_root_preserved(self) -> None:
        class FactoryRoot(RootModel[Target]):
            root: Target = Field(default_factory=lambda: Target(name="f"))

        extended = _as_model_class(
            create_extended_model(FactoryRoot, {"fidelity_ext": self._ext()})
        )
        assert extended is not FactoryRoot
        assert extended().root.name == "f"  # type: ignore[attr-defined]

    def test_required_root_stays_required(self) -> None:
        class RequiredRoot(RootModel[Target]):
            pass

        extended = _as_model_class(
            create_extended_model(RequiredRoot, {"fidelity_ext": self._ext()})
        )
        assert extended is not RequiredRoot
        assert extended.model_fields["root"].is_required() is True
        with pytest.raises(ValidationError):
            extended()
