## [2.1.0] - 2026-12-03

### Bug Fixes

- **The PySpark `bbox` struct changed field order.** `overture-schema-pyspark`'s `BBOX_STRUCT` is now `xmin, ymin, xmax, ymax`, the order GeoParquet 1.1 requires, instead of `xmin, xmax, ymin, ymax`. Code that builds or reads that struct by position must use the new order. ([#848](https://github.com/OvertureMaps/schema/issues/848))
- **Divisions' `admin_level` rules are now enforced.** `Division`, `DivisionArea` and `DivisionBoundary` features without the `admin_level` their subtype requires passed Pydantic validation and `overture-schema validate`; they are now rejected. The generated JSON Schema already required it. The cause was general: of several model constraints of the same kind on a model, only the last was enforced. All of them are now. ([#784](https://github.com/OvertureMaps/schema/issues/784))
- `validate()` and `validate_json()` reject `None` instead of accepting it. ([#720](https://github.com/OvertureMaps/schema/issues/720))
- `@deprecated` placed under a model-constraint decorator or `@scoped` now warns on use and deprecates the model in JSON Schema, and a subclass of a deprecated model is no longer marked `"deprecated": true`. ([#674](https://github.com/OvertureMaps/schema/issues/674))

### Features

- The generated Markdown reference marks deprecated fields and models, and shows field defaults. ([#674](https://github.com/OvertureMaps/schema/issues/674), [#758](https://github.com/OvertureMaps/schema/issues/758))

### Miscellaneous

- Raised the minimum pydantic version to 2.14.4. ([#674](https://github.com/OvertureMaps/schema/issues/674), [#810](https://github.com/OvertureMaps/schema/issues/810))
- Raised the minimum version of every theme package, `overture-schema-cli` and `overture-schema-validation` to 2.1.0, so installing `overture-schema` alone includes their changes in this release.


## [2.0.0] - 2026-09-02

### Features

- Each `overture-schema` release now attaches `overture-schema.json`, the unified JSON Schema for the whole official Overture schema. ([#671](https://github.com/OvertureMaps/schema/issues/671))

### Documentation

- Rewrote the README against the real import surface: `overture.schema` is a namespace root, so models import from their theme packages and the utility functions from `overture.schema.validation` and `overture.schema.system`. ([#668](https://github.com/OvertureMaps/schema/issues/668))

### Miscellaneous

- Added per-package release-trigger workflow, towncrier changelog fragments, and a fragment-required CI check.
  Declared explicit version floors for workspace dependencies. ([#557](https://github.com/OvertureMaps/schema/issues/557))
- Raised the minimum pydantic version to 2.13.0. ([#593](https://github.com/OvertureMaps/schema/issues/593))
- Migrated the build backend to uv_build with an explicit `overture.schema` namespace module root shipping only `py.typed`. ([#618](https://github.com/OvertureMaps/schema/issues/618))
- Moved `validate()` and `validate_json()` into the new `overture-schema-validation` dependency; the `overture.schema` namespace root is now a bare pkgutil shim. ([#622](https://github.com/OvertureMaps/schema/issues/622))
- Rename theme packages to improve sorting and grouping characteristics. ([#649](https://github.com/OvertureMaps/schema/issues/649))
