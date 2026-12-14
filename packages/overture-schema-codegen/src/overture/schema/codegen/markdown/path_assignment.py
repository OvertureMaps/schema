"""Map types to markdown output file paths.

Uses module-mirrored output directories: output paths derive from
the source Python module path relative to schema_root.

A file module does not contribute its own name to the directory, so two
types with the same class name in sibling modules would get the same
page. `build_placement_registry` gives each such type a directory named
after its module, and fails if two types still share a page.

A type's path therefore depends on the other types in the schema: a type
keeps `types/thing.md` until a second `Thing` appears in a sibling module,
and then both move into module directories (`types/a/thing.md`).
"""

from collections.abc import Sequence
from pathlib import PurePosixPath

from overture.schema.system.case import to_snake_case

from ..extraction.specs import (
    ModelSpec,
    PydanticTypeSpec,
    SupplementarySpec,
    TypeIdentity,
)
from ..layout.module_layout import (
    compute_output_dir,
    entry_point_module,
    output_dir_for_entry_point,
)

__all__ = [
    "GEOMETRIC_PAGE",
    "NUMERIC_PAGE",
    "build_placement_registry",
    "resolve_output_path",
]

# Aggregate page paths.
NUMERIC_PAGE = PurePosixPath("system/numeric.md")
GEOMETRIC_PAGE = PurePosixPath("system/geometric.md")


def build_placement_registry(
    model_specs: Sequence[ModelSpec],
    all_specs: dict[TypeIdentity, SupplementarySpec],
    numeric_names: list[TypeIdentity],
    geometry_names: list[TypeIdentity],
    schema_root: str,
) -> dict[TypeIdentity, PurePosixPath]:
    """Build a mapping from TypeIdentity to output file paths.

    Uses module-mirrored output directories: output paths derive from
    the source Python module path relative to schema_root.
    """
    registry: dict[TypeIdentity, PurePosixPath] = _aggregate_page_entries(
        numeric_names, geometry_names
    )

    # Where each type is defined. A model's identity cannot say: a union's is
    # the `typing` construct that holds it, so a model's module comes from its
    # entry point.
    modules: dict[TypeIdentity, str] = {}
    feature_dirs: set[PurePosixPath] = set()
    for spec in model_specs:
        spec_dir = output_dir_for_entry_point(spec.entry_point, schema_root)
        registry[spec.identity] = _md_path(spec_dir, spec.name)
        modules[spec.identity] = entry_point_module(spec.entry_point or "")
        feature_dirs.add(spec_dir)

    for tid, supp_spec in all_specs.items():
        if tid in registry:
            continue
        if isinstance(supp_spec, PydanticTypeSpec):
            registry[tid] = _md_path(
                PurePosixPath("pydantic") / supp_spec.source_module, tid.name
            )
            modules[tid] = supp_spec.source_module
            continue
        source_module = getattr(supp_spec.source_type, "__module__", None)
        if source_module is None:
            continue
        output_dir = compute_output_dir(source_module, schema_root)
        output_dir = _nest_under_types(output_dir, feature_dirs)
        registry[tid] = _md_path(output_dir, tid.name)
        modules[tid] = source_module

    _separate_colliding_pages(registry, modules)
    return registry


def resolve_output_path(
    identity: TypeIdentity,
    registry: dict[TypeIdentity, PurePosixPath] | None,
) -> PurePosixPath:
    """Look up a type's output path from the registry, with flat-file fallback."""
    if registry is not None and identity in registry:
        return registry[identity]
    return _md_path(PurePosixPath(""), identity.name)


def _aggregate_page_entries(
    numeric_names: list[TypeIdentity],
    geometry_names: list[TypeIdentity],
) -> dict[TypeIdentity, PurePosixPath]:
    """Pre-populate registry entries for types documented on aggregate pages."""
    entries: dict[TypeIdentity, PurePosixPath] = dict.fromkeys(
        numeric_names, NUMERIC_PAGE
    )
    entries.update(dict.fromkeys(geometry_names, GEOMETRIC_PAGE))
    return entries


def _separate_colliding_pages(
    registry: dict[TypeIdentity, PurePosixPath],
    modules: dict[TypeIdentity, str],
) -> None:
    """Give types that would share a page their own pages, in place.

    Two types collide when they map to the same path, for example two classes
    named `Thing` in sibling file modules of one package. Each type in a
    colliding group moves into a directory named after its source module
    (`types/a/thing.md`, `types/b/thing.md`). A type whose directory already
    ends in its module's name, such as one defined in a package's
    `__init__.py`, stays where it is. Types that do not collide keep their
    paths, so a schema without collisions renders as before. The numeric and
    geometric aggregate pages are shared by design and are not collisions.

    Raises ValueError, naming every type involved, when types still share a
    page afterwards, for example two types with the same name in one module.
    """
    for path, identities in _group_by_path(registry).items():
        if len(identities) > 1:
            for tid in identities:
                leaf = _module_of(tid, modules).rsplit(".", 1)[-1]
                if leaf != path.parent.name:
                    registry[tid] = path.parent / leaf / path.name

    # Moving can land two types on one page, or on a page that stayed put.
    still_shared = {
        path: identities
        for path, identities in _group_by_path(registry).items()
        if len(identities) > 1
    }
    if still_shared:
        details = "; ".join(
            f"{path}: "
            + ", ".join(
                f"{tid.name} (module {_module_of(tid, modules)})" for tid in identities
            )
            for path, identities in sorted(still_shared.items())
        )
        msg = (
            f"Types would be written to the same page: {details}. Types with the "
            "same name in different modules get separate pages, but not types in "
            "one module whose names are the same once converted to snake_case "
            "(`HTTPUrl` and `HttpUrl`). Rename one of them."
        )
        raise ValueError(msg)


def _group_by_path(
    registry: dict[TypeIdentity, PurePosixPath],
) -> dict[PurePosixPath, list[TypeIdentity]]:
    """Group types by output path, leaving out the shared aggregate pages."""
    groups: dict[PurePosixPath, list[TypeIdentity]] = {}
    for tid, path in registry.items():
        if path not in (NUMERIC_PAGE, GEOMETRIC_PAGE):
            groups.setdefault(path, []).append(tid)
    for identities in groups.values():
        identities.sort(key=lambda tid: (tid.name, tid.module))
    return groups


def _module_of(identity: TypeIdentity, modules: dict[TypeIdentity, str]) -> str:
    """Return the module that defines *identity*, as recorded when it was placed."""
    return modules.get(identity) or identity.module


def _nest_under_types(
    output_dir: PurePosixPath, feature_dirs: set[PurePosixPath]
) -> PurePosixPath:
    """Insert `types/` after the feature directory portion.

    If *output_dir* equals or is a subdirectory of a feature directory,
    returns a path with `types/` inserted after the feature directory.
    Otherwise returns *output_dir* unchanged.
    """
    for fd in sorted(feature_dirs, key=lambda p: len(p.parts), reverse=True):
        try:
            relative = output_dir.relative_to(fd)
        except ValueError:
            continue
        return fd / "types" / relative
    return output_dir


def _md_path(directory: PurePosixPath, name: str) -> PurePosixPath:
    """Build a .md file path from a directory and a PascalCase type name."""
    return directory / f"{to_snake_case(name)}.md"
