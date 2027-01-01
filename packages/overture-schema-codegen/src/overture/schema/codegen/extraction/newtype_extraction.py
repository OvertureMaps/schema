"""Type-alias extraction: NewType and RootModel into `NewTypeSpec`.

Both a NewType and a `RootModel` are named aliases over an underlying
type -- a RootModel serializes as its bare root value -- so both document
as the same `NewTypeSpec` (a name plus the underlying shape).
"""

from pydantic import RootModel

from .docstring import clean_docstring, is_custom_docstring
from .field import NewTypeShape
from .rootmodel_description import layer_descriptions
from .specs import NewTypeSpec
from .type_analyzer import analyze_type

__all__ = ["extract_newtype", "extract_rootmodel_alias"]


def extract_newtype(newtype_callable: object) -> NewTypeSpec:
    """Extract a `NewTypeSpec` from a NewType callable.

    `analyze_type(newtype_callable)` returns a shape whose outermost
    layer is the NewType's own `NewTypeShape`. We strip that wrapper so
    `NewTypeSpec.shape` describes the *underlying* type -- the NewType
    isn't a self-reference on its own page.
    """
    shape, _, ti_description = analyze_type(newtype_callable)

    name = getattr(newtype_callable, "__name__", None)
    if isinstance(shape, NewTypeShape) and shape.name == name:
        underlying = shape.inner
    else:
        underlying = shape

    if name is None:
        msg = f"Cannot determine name for NewType: {newtype_callable!r}"
        raise ValueError(msg)

    doc = getattr(newtype_callable, "__doc__", None)
    description = clean_docstring(doc) if is_custom_docstring(doc) else ti_description

    return NewTypeSpec(
        name=name,
        description=description,
        shape=underlying,
        source_type=newtype_callable,
    )


def extract_rootmodel_alias(root_model: type[RootModel]) -> NewTypeSpec:
    """Extract a `NewTypeSpec` documenting a `RootModel` as a named alias.

    `analyze_type` already unwraps a RootModel to its bare root shape, so
    there is no wrapper to strip -- unlike `extract_newtype`. The alias is
    described by the first description its layers offer, in the order a
    RootModel feature reads them (`layer_descriptions`).
    """
    shape, _, _ = analyze_type(root_model)
    return NewTypeSpec(
        name=root_model.__name__,
        description=next(layer_descriptions(root_model), None),
        shape=shape,
        source_type=root_model,
    )
