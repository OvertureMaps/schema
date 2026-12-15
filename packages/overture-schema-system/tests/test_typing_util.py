import sys
from typing import Annotated, Literal, get_args, get_origin

import pytest
from pydantic import BaseModel, Field, RootModel
from pydantic.fields import FieldInfo
from typing_extensions import TypeAliasType

from overture.schema.system.typing_util import alias_value, collect_types, denoted_type


class _Arm(BaseModel):
    pass


class _ArmA(_Arm):
    type: Literal["a"]


class _ArmB(_Arm):
    type: Literal["b"]


_Arms = Annotated[_ArmA | _ArmB, Field(discriminator="type")]


class _NamedArms(RootModel[_Arms]):
    """A discriminated union given a name."""


class _RenamedArms(RootModel[_NamedArms]):
    """A RootModel over another RootModel."""


class _SelfReferentialRoot(RootModel[int]):
    """A RootModel rewired to be its own root, to exercise the cycle guard.

    A statically recursive base crashes mypy, so the self-reference is
    installed after the class exists.
    """


_SelfReferentialRoot.model_fields["root"].annotation = _SelfReferentialRoot


def _discriminators(annotation: object) -> list[object]:
    assert get_origin(annotation) is Annotated
    return [
        m.discriminator for m in get_args(annotation)[1:] if isinstance(m, FieldInfo)
    ]


def test_non_rootmodel_is_returned_unchanged() -> None:
    assert denoted_type(_ArmA) is _ArmA
    assert denoted_type(_Arms) is _Arms


def test_rootmodel_denotes_its_root_with_the_root_field_info() -> None:
    """Pydantic lifts the root's `Field(discriminator=...)` onto the root
    `FieldInfo`; the denoted type has it again, as the alias does."""
    denoted = denoted_type(_NamedArms)

    assert get_args(denoted)[0] == (_ArmA | _ArmB)
    assert "type" in _discriminators(denoted)


def test_nested_rootmodels_peel_to_the_innermost_root() -> None:
    denoted = denoted_type(_RenamedArms)

    assert get_args(denoted)[0] == (_ArmA | _ArmB)
    assert "type" in _discriminators(denoted)


class _DescribedNamedArms(RootModel[_NamedArms]):
    """An outer RootModel whose own root carries a `Field` description."""

    root: _NamedArms = Field(description="outer layer")


def test_every_peeled_layer_reattaches_its_field_info() -> None:
    """An outer RootModel's `Field(...)` is not lost to the innermost one."""
    denoted = denoted_type(_DescribedNamedArms)

    descriptions = [
        m.description for m in get_args(denoted)[1:] if isinstance(m, FieldInfo)
    ]
    assert "outer layer" in descriptions
    assert "type" in _discriminators(denoted)


def test_model_root_denotes_the_model() -> None:
    class Wrapped(RootModel[_ArmA]):
        pass

    assert get_args(denoted_type(Wrapped))[0] is _ArmA


def test_self_referential_root_raises() -> None:
    with pytest.raises(TypeError, match="Self-referential RootModel"):
        denoted_type(_SelfReferentialRoot)


class _UnannotatedRoot(RootModel[int]):
    """A RootModel whose root `FieldInfo` has lost its annotation."""


_UnannotatedRoot.model_fields["root"].annotation = None


def test_unannotated_root_raises() -> None:
    with pytest.raises(TypeError, match="has no root annotation"):
        denoted_type(_UnannotatedRoot)


_NamedArmsAlias = TypeAliasType("_NamedArmsAlias", _Arms)
_RenamedArmsAlias = TypeAliasType("_RenamedArmsAlias", _NamedArmsAlias)


def test_alias_value_is_the_type_an_alias_names() -> None:
    assert alias_value(_NamedArmsAlias) is _Arms


def test_alias_value_looks_through_nested_aliases() -> None:
    assert alias_value(_RenamedArmsAlias) is _Arms


def test_alias_value_returns_anything_else_unchanged() -> None:
    assert alias_value(_Arms) is _Arms
    assert alias_value(_ArmA) is _ArmA


@pytest.mark.skipif(sys.version_info < (3, 12), reason="PEP 695 needs 3.12")
def test_alias_value_reads_a_pep_695_alias() -> None:
    """`type X = ...` makes a `typing.TypeAliasType`, which `typing_extensions` may not be."""
    namespace: dict[str, object] = {"_Arms": _Arms}
    exec("type Pep695Arms = _Arms", namespace)  # noqa: S102 - syntax absent before 3.12

    assert alias_value(namespace["Pep695Arms"]) is _Arms


def test_collect_types_reaches_through_an_alias() -> None:
    assert collect_types(_RenamedArmsAlias) == {_ArmA, _ArmB}


class _RootModelOverAlias(RootModel[_NamedArmsAlias]):
    """A RootModel whose root is a union named with `TypeAliasType`."""


def test_alias_root_denotes_the_union_it_names() -> None:
    """Pydantic leaves a `Field` inside an alias root in place; it is still reached."""
    denoted = denoted_type(_RootModelOverAlias)

    assert get_args(denoted)[0] == _ArmA | _ArmB
    assert "type" in _discriminators(denoted)


_AliasOverRootModel = TypeAliasType("_AliasOverRootModel", _NamedArms)


def test_alias_over_a_rootmodel_denotes_its_root() -> None:
    assert "type" in _discriminators(denoted_type(_AliasOverRootModel))
