## [2.1.0] - 2026-12-03

### Documentation

- Wrote the types of documented parameters and return values in numpydoc form, matching their annotations. ([#804](https://github.com/OvertureMaps/schema/issues/804))

### Miscellaneous

- Extended test coverage of deprecated models. Raised the minimum pydantic version to 2.14.4, matching `overture-schema-system`. ([#674](https://github.com/OvertureMaps/schema/issues/674), [#810](https://github.com/OvertureMaps/schema/issues/810))
- Published the package README as the PyPI project description. ([#734](https://github.com/OvertureMaps/schema/issues/734))
- Removed the duplicate `@no_extra_fields` from the five vehicle selector models: `ModelConstraint.get_model_constraints` lists it once for each, and validation and JSON Schema output are unchanged. ([#786](https://github.com/OvertureMaps/schema/issues/786))


## [2.0.0] - 2026-09-02

### Breaking Changes

- Removed the `level` default of `0`; a feature parsed without a level now yields `None` instead of `0`, and the field description states that absence means visual level. ([#696](https://github.com/OvertureMaps/schema/issues/696))

### Features

- Made `sources[].dataset` optional; sources entries no longer require a `dataset` value. ([#633](https://github.com/OvertureMaps/schema/issues/633))
- Added an `overture` tag provider that marks every entry point built on `OvertureFeature`, so consumers can select those types by tag instead of importing `OvertureFeature`. ([#668](https://github.com/OvertureMaps/schema/issues/668))

### Miscellaneous

- Declared explicit version floors for workspace dependencies. ([#557](https://github.com/OvertureMaps/schema/issues/557))
- Raised the minimum pydantic version to 2.13.0. ([#593](https://github.com/OvertureMaps/schema/issues/593))
- Migrated the build backend from hatchling to uv_build and made `overture.schema` a PEP 420 namespace package. ([#618](https://github.com/OvertureMaps/schema/issues/618))
- Added `deepdiff` to the development dependency group. ([#622](https://github.com/OvertureMaps/schema/issues/622))
