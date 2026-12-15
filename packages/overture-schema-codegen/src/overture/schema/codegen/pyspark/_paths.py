"""Column paths as the strings that descriptors and generated code carry.

A model-constraint descriptor names the fields it governs with path strings in
the form `FieldPath` writes (`str(path)`): `a`, or `a.b` for field `b` of
struct `a`. A name that is itself path syntax, such as `a.b` as one field's
name, is written in backticks (`` `a.b` ``), so a path string always reads back
to the same segments through `path_names`.
"""

from overture.schema.system.field_path import Direct, StructSegment, parse

__all__ = ["join_path", "path_names"]


def join_path(*names: str) -> str:
    """Return the path string for the struct-field names in *names*, outermost first."""
    return str(Direct(segments=tuple(StructSegment(name=name) for name in names)))


def path_names(path: str) -> tuple[str, ...]:
    """Return the segment names of the path string *path*, outermost first."""
    return tuple(segment.name for segment in parse(path).segments)
