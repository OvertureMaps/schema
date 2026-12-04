Overture Schema
===

This code in this repository defines the Overture schema.


_ Note: You'll find reference documentation, tutorials, and examples of working with Overture data
at [docs.overturemaps.org](https://docs.overturemaps.org/).__

## What's in this repository

| Path | What it is |
|---|---|
| `packages/` | The schema, authored as [Pydantic](https://docs.pydantic.dev/latest/) models and published as Python packages. |
| `reference/examples/` | Feature instances that are **expected to validate** — one file per case, organized by theme. |
| `reference/counterexamples/` | Feature instances that are **expected to fail**, most carrying the specific error they should raise. |
| `tests/` | Tests that span packages, including the check that keeps the imports in these docs working. |
| `docs/` | The versioning and release reference. |

The schema reference on [docs.overturemaps.org/schema](https://docs.overturemaps.org/schema/)
is generated from the Pydantic models by `overture-codegen`. To fix something there, change
the model or its docstring here.

## Python packages

Thirteen packages under `packages/`, versioned and released independently:

- **`overture-schema`** — the umbrella package. Depends on all themes and support
  packages for a coherent set. **This is what consumers pin.**
- **Themes** — `theme-addresses`, `theme-base`, `theme-buildings`, `theme-divisions`,
  `theme-places`, `theme-transportation`. One package per theme, each holding its feature
  types and the structures they share.
- **Foundation** — `system` (the base types every model builds on) and `common`
  (structures shared across themes, like names and sources).
- **Tooling** — `cli` (validate data, generate JSON Schema), `codegen` (generate docs and
  code from the models), `validation` (validate against the union of all discovered
  models), `pyspark` (validation expressions for Spark).

These pages are for people working with the packages in code:

- [SCHEMA_GUIDE.md](SCHEMA_GUIDE.md) — install the packages, explore the models, validate
  data, generate artifacts. **Start here.**
- [AUTHORING.md](AUTHORING.md) — register your own feature types, author new schema
  models, build an SDK or CLI on the models.
- [CONCEPTS.md](CONCEPTS.md) — why the schema is Pydantic, why it is many packages, and
  what the GeoJSON envelope is.
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — symptom-indexed fixes and known gotchas.
- [GLOSSARY.md](GLOSSARY.md) — vocabulary for both the data model (entity, feature type,
  theme) and the Python toolchain (entry point, workspace, discriminated union).

Run the tests affected by your changes, plus the quality checks, with:

```bash
make check
```

## The YAML schema (removed)

Until December 2026 this repository also held the schema as JSON Schema written in YAML,
under `schema/`, with its own fixtures in the top-level `examples/` and
`counterexamples/`. It was deprecated in September 2026 with the 2.0 release of the Python
packages and removed in December 2026. The `v2.0.0` tag is the last one that includes
it, if you need to look at it again.

If you consumed the YAML as JSON Schema, use `overture-schema.json` instead. It's attached
to every release of the umbrella `overture-schema` package, and you can generate it
yourself with `overture-schema json-schema --tag overture`. See
[docs/versioning.md](docs/versioning.md).

## Project history

The schema working group opened this repository in January 2023. Its git history holds
the artifacts of every phase of development.

| | |
|---|---|
| **Jan 2023** | Repository created as `schema-wg`, chartered to design the data schema and GERS. |
| **Mar 2023** | The schema takes shape as JSON Schema written in YAML: `schema/`, `examples/`, `counterexamples/`, and `test.sh` all arrive together. |
| **Aug 2023** | The Schema Task Force writes a *doctrine* on top of the project's tenets, to aim the work at a vision rather than react week to week. |
| **Jul 2024** | Overture data reaches general availability. |
| **Jul 2025** | Pydantic rewrite begins.
| **Nov 2025** | `packages/` are merged to main. The Pydantic schema and the YAML schema are developed in parallel. |
| **Aug 2026** | Repository docs consolidated into the guides listed above. |
| **Sep 2026** | Version 2.0 of the Python packages is published to PyPI, and the YAML schema is deprecated. |
| **Dec 2026** | `schema/`, `examples/`, `counterexamples/`, and `test.sh` are removed. |

1,788 commits from 71 contributors.

### The tenets and the doctrine

The working group set down six tenets early on, under the heading *"These are our tenets
unless you know better ones"* — address the core and enable the periphery; invent across
the gap; backward-compatible is forward-compatible; the world is neither flat nor still;
empower, don't dictate; always open, never closed. They still govern the design, and are
recorded with their consequences in [CONCEPTS.md](CONCEPTS.md#the-tenets).

At the Schema Task Force meeting on 2023-08-30, the group decided to work toward a stated
vision rather than react week to week, and wrote a short doctrine built on those tenets for
the Working Group to ratify. It made five commitments:

- **The schema optimizes for specific use cases, but allows extension.** Structure targets
  selected use cases; user extensions unblock everyone else.
- **The schema gets better over time.** Properties for core use cases keep landing, known
  issues keep getting fixed, and the schema advances in a backward-compatible way.
- **The schema is a cohesive whole.** Same problems get same solutions and same things get
  same names, within and across themes, so that understanding one theme carries to the rest.
- **The schema is usable for data consumption by humans.**
- **The schema is usable for data consumption by open source tools.**

The doctrine flagged the last two as an unresolved tension and said the project should lean
toward one. The 2025 move to Pydantic is what settled it: the models are authored for humans
to read and edit, and the artifacts tools need — JSON Schema, PySpark expressions,
documentation — are generated from them. See
[Why Pydantic rather than JSON Schema](CONCEPTS.md#why-pydantic-rather-than-json-schema).

The specifics the doctrine argued over have all since been resolved. The `admins` theme is
now `divisions`; the camelCase property names it cited (`isoCountryCodeAlpha2`,
`road.roadNames`) became snake_case in February 2024; and the `entityId` property it
proposed as the schema/GERS interface never shipped — features carry a GERS `id` directly.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for branching strategy, workflow, and contribution
guidelines.

## Feedback

Please provide feedback or ask questions at
[Discussions](https://github.com/orgs/OvertureMaps/discussions).
