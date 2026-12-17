"""RootModels declared in a function body, under postponed annotations.

The declared `root` annotation is then a string naming locals, which cannot be
evaluated after the function has returned and may name something else in the
module.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field, RootModel

from overture.schema.codegen.spec_discovery import (
    extract_alias_spec,
    extract_model_spec,
)
from overture.schema.system.discovery import ModelKey

KEY = ModelKey(name="x", entry_point="module:Wrapper", tags=frozenset())


def test_model_rooted_wrapper_with_local_root_extracts() -> None:
    class Local(BaseModel):
        a: int

    class Wrapper(RootModel[Local]):
        """The wrapper's docstring."""

        root: Local = Field(description="The wrapper's own field.")

    spec = extract_model_spec(KEY, Wrapper)

    assert spec is not None
    assert spec.description == "The wrapper's own field."


def test_scalar_rooted_wrapper_with_local_root_extracts() -> None:
    Code = Annotated[int, Field(ge=0)]

    class Wrapper(RootModel[Code]):
        """The wrapper's docstring."""

        root: Code = Field(description="The wrapper's own field.")

    spec = extract_alias_spec(Wrapper)

    assert spec is not None
    assert spec.description == "The wrapper's own field."


ShadowedCode = Annotated[int, Field(description="The module-level code.")]


def test_local_annotation_is_not_read_from_the_module() -> None:
    ShadowedCode = Annotated[int, Field(ge=0)]

    class Wrapper(RootModel[ShadowedCode]):
        root: ShadowedCode

    spec = extract_alias_spec(Wrapper)

    assert spec is not None
    assert spec.description is None


def test_docstring_outranks_a_local_annotation_field() -> None:
    Code = Annotated[int, Field(description="The annotation's field.")]

    class Wrapper(RootModel[Code]):
        """The wrapper's docstring."""

        root: Code

    spec = extract_alias_spec(Wrapper)

    assert spec is not None
    assert spec.description == "The wrapper's docstring."
