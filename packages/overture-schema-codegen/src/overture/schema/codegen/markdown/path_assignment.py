"""Map types to markdown output file paths.

Uses module-mirrored output directories: output paths derive from
the source Python module path relative to schema_root.

A model's page goes in the directory of its entry point's package (a file
module does not add a level). A type's page goes in a directory for its whole
module, so types with the same class name in sibling file modules get separate
pages (`types/a/thing.md` and `types/b/thing.md`). Adding a type to the set
being documented does not move another type, with one exception: `types/` is
inserted after the directory of the nearest model package, so a type's path also
depends on which model packages exist.

Leading underscores are dropped from every directory name and page name
(`_common` becomes `common`), because Docusaurus does not build `_`-prefixed
directories or files. Generation fails if two types or models would still share
a page.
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
    OUTPUT_ROOT,
    module_relpath,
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

    Raises ValueError, naming each model's entry point and each type's
    module, when two of them would be written to the same page.
    """
    registry: dict[TypeIdentity, PurePosixPath] = _aggregate_page_entries(
        numeric_names, geometry_names
    )

    # What each page is for, as error messages name it: a model by its entry
    # point (a union model's identity is the `typing` construct that holds
    # it), a type by its module.
    sources: dict[TypeIdentity, str] = {}
    # The page each type would have if leading underscores were kept, so an
    # error can say when stripping them made two pages one.
    unstripped: dict[TypeIdentity, PurePosixPath] = {}
    feature_dirs: set[PurePosixPath] = set()
    for spec in model_specs:
        raw_dir = output_dir_for_entry_point(spec.entry_point, schema_root)
        spec_dir = _publishable(raw_dir, spec.name)
        registry[spec.identity] = _md_path(spec_dir, spec.name)
        unstripped[spec.identity] = raw_dir / f"{to_snake_case(spec.name)}.md"
        sources[spec.identity] = f"model {spec.entry_point}"
        feature_dirs.add(spec_dir)

    for tid, supp_spec in all_specs.items():
        if tid in registry:
            continue
        if isinstance(supp_spec, PydanticTypeSpec):
            # `pydantic/` comes first, so no component of this path can start
            # with `_` and `_publishable` has nothing to strip.
            registry[tid] = _md_path(
                PurePosixPath("pydantic") / supp_spec.source_module, tid.name
            )
            sources[tid] = f"module {supp_spec.source_module}"
            unstripped[tid] = registry[tid]
            continue
        source_module = getattr(supp_spec.source_type, "__module__", None)
        if source_module is None:
            msg = f"Cannot place {tid.name}: its type has no `__module__`"
            raise ValueError(msg)
        raw_dir = _module_dir(source_module, schema_root)
        output_dir = _nest_under_types(_publishable(raw_dir, tid.name), feature_dirs)
        registry[tid] = _md_path(output_dir, tid.name)
        unstripped[tid] = raw_dir / f"{to_snake_case(tid.name)}.md"
        sources[tid] = f"module {source_module}"

    _reject_shared_pages(
        registry, sources, unstripped, {*numeric_names, *geometry_names}
    )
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


def _module_dir(module: str, schema_root: str) -> PurePosixPath:
    """Return the directory for every dotted component of *module*.

    Unlike `compute_output_dir`, a file module keeps its own name, so the
    directory says where a type is defined whatever else is being documented.
    """
    relpath = module_relpath(module, schema_root)
    if not relpath:
        return OUTPUT_ROOT
    return PurePosixPath(*relpath.split("."))


def _publishable(directory: PurePosixPath, name: str) -> PurePosixPath:
    """Drop leading underscores from every component of *directory*.

    Docusaurus does not build pages under a directory whose name starts with
    `_`. Raises ValueError for a component made only of underscores, which
    would be left with no name.
    """
    parts: list[str] = []
    for part in directory.parts:
        stripped = part.lstrip("_")
        if not stripped:
            msg = f"Cannot place {name}: its module path has a component {part!r}"
            raise ValueError(msg)
        parts.append(stripped)
    return PurePosixPath(*parts) if parts else OUTPUT_ROOT


def _reject_shared_pages(
    registry: dict[TypeIdentity, PurePosixPath],
    sources: dict[TypeIdentity, str],
    unstripped: dict[TypeIdentity, PurePosixPath],
    aggregated: set[TypeIdentity],
) -> None:
    """Raise ValueError if two types or models would be written to one page.

    Types documented on the numeric and geometric aggregate pages share those
    pages by design; any other type placed on an aggregate page is an error.
    The error names every type involved; it explains the snake_case conversion
    only when the colliding class names differ, and the dropped underscores
    only when they made the pages one.
    """
    groups: dict[PurePosixPath, list[TypeIdentity]] = {}
    for tid, path in registry.items():
        if tid not in aggregated:
            groups.setdefault(path, []).append(tid)
    shared = {
        path: tids
        for path, tids in groups.items()
        if len(tids) > 1 or path in (NUMERIC_PAGE, GEOMETRIC_PAGE)
    }
    if not shared:
        return

    def describe(path: PurePosixPath, tids: list[TypeIdentity]) -> str:
        members = [
            f"{tid.name} ({sources[tid]})"
            for tid in sorted(tids, key=lambda tid: (tid.name, sources[tid]))
        ]
        if path in (NUMERIC_PAGE, GEOMETRIC_PAGE):
            members.append("the aggregate page of numeric or geometric types")
        return f"{path}: " + ", ".join(members)

    details = "; ".join(describe(path, tids) for path, tids in sorted(shared.items()))
    msg = f"Types would be written to the same page: {details}. Rename one of them."
    if any(len({tid.name for tid in tids}) > 1 for tids in shared.values()):
        msg += (
            " Class names that differ can still share a page once converted to"
            " snake_case (`HTTPUrl` and `HttpUrl` both give `http_url.md`)."
        )
    if any(len({unstripped[tid] for tid in tids}) > 1 for tids in shared.values()):
        msg += (
            " Leading underscores are dropped from module and page names, so"
            " `_x` and `x` are the same (`_common.thing` and `common.thing`"
            " both give `common/thing.md`)."
        )
    raise ValueError(msg)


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
    """Build a .md file path from a directory and a PascalCase type name.

    Leading underscores are dropped from the file name, as from the directory
    (Docusaurus does not build `_`-prefixed files either).
    """
    stem = to_snake_case(name).lstrip("_")
    if not stem:
        msg = f"Cannot place {name}: its page would have no name"
        raise ValueError(msg)
    return directory / f"{stem}.md"
