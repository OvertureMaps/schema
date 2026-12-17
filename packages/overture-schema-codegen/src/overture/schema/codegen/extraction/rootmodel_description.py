"""Descriptions a `RootModel` offers, shared by its feature and alias pages."""

from collections.abc import Iterator

from pydantic import RootModel
from pydantic.fields import FieldInfo

from overture.schema.system.typing_util import alias_value

from .docstring import clean_docstring
from .specs import is_rootmodel

__all__ = ["layer_descriptions"]


def layer_descriptions(root_model: type[RootModel]) -> Iterator[str]:
    """Yield each description *root_model*'s layers offer, outermost first.

    A layer offers a `Field` description declared on its own root, then its
    docstring, then the description of a `Field` in its root annotation,
    which describes the root rather than the wrapper. Pydantic merges the
    annotation's `Field` into the root `FieldInfo`, so the layer's own is
    the merged description where it differs from the annotation's. An alias
    and an inline `Annotated` root cannot be told apart at runtime; both
    count as the annotation's. Pydantic does not merge a `Field` inside a
    `TypeAliasType` root, so that one is read from the alias's value.

    A layer without a docstring has `__doc__ = None`: a class does not
    inherit `RootModel`'s.
    """
    layer: object = root_model
    while is_rootmodel(layer):
        root = layer.model_fields["root"]
        # The annotation as Pydantic resolved it, before merging its `Field`
        # into `root`. Pydantic has no public accessor for it, and evaluating
        # the class's own annotation string again looks names up in the
        # module, not in the scope that declared the class.
        declared = alias_value(root._original_annotation)
        annotated = FieldInfo.from_annotation(declared).description
        own = root.description if root.description != annotated else None
        yield from filter(None, (own, clean_docstring(layer.__doc__), annotated))
        layer = alias_value(root.annotation)
