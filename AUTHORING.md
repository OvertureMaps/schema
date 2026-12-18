# Authoring and Extending the Schema

This page is for people **writing** to the schema: adding feature types, building tools on top of the models,
or authoring new Pydantic models for Overture itself. If you only want to *use* the
schema to validate data, explore models, or generate artifacts, you want
[SCHEMA_GUIDE.md](SCHEMA_GUIDE.md) instead.

| If you want to | Read |
|---|---|
| Make your own feature types visible to the Overture tooling | [Register your own feature types](#register-your-own-feature-types) |
| Generate an SDK in another language, or build your own CLI | [SCHEMA_GUIDE.md §8](SCHEMA_GUIDE.md#8-building-tools-on-the-models) — that's consumer work |
| Understand entry-point registration and tags | [Registering models and tagging](#registering-models-and-tagging) |
| Author a new Pydantic model for the schema | [Authoring new schema models](#authoring-new-schema-models) |
| Run the tests and checks | [Development workflow](#development-workflow) |
| Copy a working starting point | [Templates and quick reference](#templates-and-quick-reference) |

This page is the successor to the repo's old `PYDANTIC_GUIDE.md` — the contributor-facing
authoring guide, corrected and re-tested. It was folded into `SCHEMA_GUIDE.md` as Part II
during the docs consolidation and is broken back out here so the contributor material
stands on its own, as the consolidation set out to do.

Per-package reference — installation, usage, and API for one package — lives in that
package's `README.md` under `packages/`, versioned alongside the code it documents. This
page covers what spans packages.

See also [CONCEPTS.md](CONCEPTS.md) for why the schema is Pydantic and how the packages
fit together.

*Every code block on this page has been executed against the repo;
`tests/test_documented_imports.py` keeps the imports honest.*

---

## Extending the schema with your own types

### Register your own feature types

Your models become first-class: discovered by the CLI, accepted by `validate()`,
included in generated docs and JSON Schema. Nothing in the tooling special-cases
Overture.

```python
# mypkg/models.py
from typing import Literal
from overture.schema.common import OvertureFeature
from overture.schema.system.numeric import float32


class Vineyard(OvertureFeature[Literal["agriculture"], Literal["vineyard"]]):
    """A cultivated area planted with grapevines."""

    area_hectares: float32 | None = None
```

```toml
# mypkg/pyproject.toml
[project.entry-points."overture.models"]
vineyard = "mypkg.models:Vineyard"
```

Install it, and:

```bash
overture-schema list-types
overture-schema validate vineyard.json
overture-codegen generate --format markdown --output-dir out
```

To attach your own tags, register a **tag provider** on `overture.tag_providers`:

```python
def experimental_provider(types, key, tags):
    if any(getattr(t, "__experimental__", False) for t in types):
        tags.add("mypkg:experimental")
    return tags
```

```toml
[project.entry-points."overture.tag_providers"]
experimental = "mypkg.tags:experimental_provider"
```

Tag namespaces are reserved: `feature` and `system:` belong to `overture-schema-system`,
`overture:` to `overture-schema-common`. A provider that tries to set a reserved tag from
an unauthorized package gets a logged warning and the tag is discarded. Use your own
namespace.

You don't have to build on `OvertureFeature` — subclass `system.Feature` directly for a
GeoJSON-serializing model with none of the Overture conventions.

### Write a new codegen target

For a format nobody else generates — Arrow schemas, Avro, Go structs, protobuf — add a
renderer to the codegen rather than parsing JSON Schema back out. You get the full
semantic model: NewType names, constraint provenance, discriminated union structure — all
the things JSON Schema flattens away.

The pipeline is four layers with strictly downward imports:

```
Rendering        →  output formatting, all presentation decisions
Output Layout    →  what to generate, where it goes, how outputs link
Extraction       →  FieldShape, FieldSpec, RecordSpec, UnionSpec, EnumSpec
Discovery        →  discover_models()
```

Extraction is target-independent, so a new target is a new renderer, not new extraction
logic. The entry point:

```python
from overture.schema.codegen.extraction.model_extraction import extract_model
from overture.schema.buildings import Building

spec = extract_model(Building)
spec.name  # 'Building'
spec.description  # the class docstring
spec.constraints  # model-level constraints

for f in spec.fields[:6]:
    print(f"{f.name:12} required={f.is_required!s:5} {type(f.shape).__name__}")
```

```
id           required=True  NewTypeShape
bbox         required=False Primitive
geometry     required=True  Primitive
theme        required=True  LiteralScalar
type         required=True  LiteralScalar
version      required=True  NewTypeShape
```

`FieldSpec` is `(name, shape, description, is_required, is_optional)`. The `shape` is a
`FieldShape` tree — `NewTypeShape`, `Primitive`, `LiteralScalar`, `ModelRef`,
`UnionRef`, and container variants — with sub-models and sub-unions already resolved.
Constraints carry provenance, so you can tell which NewType contributed which bound:

```python
from overture.schema.codegen.extraction.type_analyzer import analyze_type
from overture.schema.common.feature import FeatureVersion

shape, is_nullable, description = analyze_type(FeatureVersion)
# shape → NewTypeShape(name='FeatureVersion', inner=Primitive(base_type='int32',
#           constraints=(ConstraintSource(source_name='FeatureVersion', constraint=Ge(ge=0)), ...)))
```

`analyze_type` returns a **3-tuple** `(FieldShape, bool, str | None)` — the structural
shape, whether the field accepts `None`, and the first description found while
unwrapping. (The codegen README shows an older `TypeInfo`/`TypeKind` API that no longer
exists.)

To wire up a new format: add a column to `TypeMapping` in
`extraction/type_registry.py` for type-name resolution, write a pipeline module
consuming `ModelSpec` trees plus a renderer, and register the format in `cli.py`.

Further reading in the repo:

- `packages/overture-schema-codegen/docs/design.md` — architecture, data flow, extension points
- `packages/overture-schema-codegen/docs/walkthrough.md` — module-by-module trace of `Segment` through the pipeline

---

---

## Registering models and tagging

How feature types make themselves known to the tooling. This is the mechanism that
lets your own models slot in alongside Overture's — see
[Register your own feature types](#register-your-own-feature-types) for a worked example.

The library is designed to support data producer extensions through multiple patterns.
This extensibility is a core feature that allows organizations to add custom fields and
types while maintaining compatibility with the base Overture schema — registering whole
models is covered just below, and attaching fields to models you do not own is covered
in [Model Extensions](#model-extensions).

### Model Registration via Entry Points

Models are registered using [setuptools entry
points](https://setuptools.pypa.io/en/latest/userguide/entry_point.html) in each
package's `pyproject.toml` file. This enables automatic discovery and loading of models
at runtime without requiring explicit imports.

Registration is done in the `[project.entry-points."overture.models"]` section:

```toml
[project.entry-points."overture.models"]
building = "overture.schema.buildings:Building"
building_part = "overture.schema.buildings:BuildingPart"
```

The discovery system provides programmatic access to registered models:

```python
from overture.schema.system.discovery import discover_models, get_registered_model

# Discover all registered models, keyed by ModelKey
all_models = discover_models()

# Get a specific model by name
building_model = get_registered_model("building")
if building_model:
    building = building_model.model_validate(building_data)
```

### Tagging

Each `ModelKey` returned by `discover_models()` carries a `frozenset[str]` of tags
that classify the model orthogonally to its entry-point name -- whether the model
is a `Feature` subclass, which Overture theme it belongs to, which package shipped
it, and so on. Downstream tools (the CLI, codegen, third-party consumers) use tags
to filter the working set without importing every model:

```python
from overture.schema.system.discovery import (
    TagSelector,
    discover_models,
    select_models,
)

models = discover_models(apply_extensions=False)
# {
#   ModelKey(name="building", entry_point="overture.schema.buildings:Building",
#            tags=frozenset({"feature", "overture", "overture:theme=buildings"})): Building,
#   ModelKey(name="place",    entry_point="overture.schema.places:Place",
#            tags=frozenset({"feature", "overture", "overture:theme=places"})):    Place,
#   ...
# }

buildings = select_models(
    models,
    TagSelector(include_any=("overture:theme=buildings",)),
)
```

Tags are produced by *tag providers* registered on the `overture.tag_providers`
entry-point group. The `system` and `common` packages ship the built-in providers
(`feature` and `overture:theme=*`); third parties can register their own
to attach custom tags during discovery. See the [`overture-schema-system`
README](packages/overture-schema-system/README.md#tagging) for tag format,
reserved namespaces, and provider authoring.

### Model Extensions

A data producer can attach optional fields to models it does not own. An
extension is a **schema-composition** primitive (not a mixin): each extension
registered on the `overture.models` entry-point group adds **one optional
field** — named after the entry point and typed by the extension — to every
registered model its targets resolve to. For example, registering
`OperatingHours` below under the entry-point name `operating_hours` attaches
`operating_hours: OperatingHours | None = None` to `Place` rather than mixing
`primary` directly into `Place`'s top-level fields:

```python
from pydantic import BaseModel, RootModel

from overture.schema.buildings import Building
from overture.schema.places import Place
from overture.schema.system.extension import extends
from overture.schema.system.model_constraint import no_extra_fields
from overture.schema.system.numeric import uint8


@extends(Place)
@no_extra_fields
class OperatingHours(BaseModel):
    primary: list[str]


@extends(Place, Building)
class Capacity(RootModel[uint8]):
    """Maximum occupancy of a place or building."""
```

Apply `@no_extra_fields` to record extensions so misspelled fields inside an
extension payload are rejected rather than silently ignored. Scalar, container,
and union extensions wrap their root type (including an existing `NewType`) in
a `RootModel` subclass decorated with `@extends(...)`.

This mechanism defines the *merged* target schema — extension fields alongside
core fields, whether stored together or after a consumer column-joins
standalone extension data (for example on a GERS ID). Standalone
delivery-record schemas (join key + payload, versioning, overlay rules) are
outside the scope of `@extends`.

Discovery recognizes `@extends`-decorated classes, tags them `extension` via the
built-in `extension` tag provider, and merges their fields into targeted models
by default. `select_models` runs that merge *after* selection and omits the
extension entries themselves from the returned dict; excluding the `extension`
tag (or a more specific tag attached to an extension) opts out of merging those
fields.

#### How Targets Resolve

A target may be a model class or a type expression resolving to model classes:
unions, `Annotated`, `NewType`, and `RootModel`. Two rules govern resolution:

- A union qualifies only if *every* arm resolves to models -- `Place | int` is
  rejected as a target.
- A `RootModel` subclass is never a model leaf itself, even though it is a
  `BaseModel` subclass. It is an alias for its root annotation, and resolution
  recurses into the root -- at any nesting depth.

The second rule cuts both ways: a `RootModel` over models is an alias for its
arms, while a `RootModel` over a scalar resolves to no model at all, even when
nested inside an otherwise valid expression:

```python
class Segment(RootModel[RoadSegment | RailSegment]):
    pass


class Version(RootModel[int]):
    pass


extends(Segment)  # OK -- extends RoadSegment and RailSegment
extends(Version)  # TypeError -- scalar root resolves to no models
extends(Segment | Version)  # TypeError -- every union arm must resolve
```

The extension pass applies the same alias view to registered entries: a
registered `Segment` is rebuilt as a subclass whose root annotation carries the
extended arms, while a registered `Version` passes through unchanged, since its
scalar root contains nothing to extend. Container types (`list[Place]`,
`dict[str, Place]`) are opaque on both sides: models nested inside them are
neither valid targets nor rewritten. A self-referential root has no finite
shape and is rejected.

---

## Authoring new schema models

### Quick Start

#### Essential Imports

Copy what you need for most models:

```python
# Basic Python types
from typing import Annotated, Literal
from enum import StrEnum

# Pydantic essentials
from pydantic import BaseModel, Field

# Overture common models
from overture.schema.common import OvertureFeature
from overture.schema.system.geometric import (
    Geometry,
    GeometryType,
    GeometryTypeConstraint,
)

# Validation system
from overture.schema.system.field_constraint import UniqueItemsConstraint
from overture.schema.system.model_constraint import no_extra_fields

# Common types
from overture.schema.system.string import (
    CountryCodeAlpha2,
    NoWhitespaceString,
    StrippedString,
)
from overture.schema.common.confidence import ConfidenceScore
from overture.schema.system.string import LanguageTag

# Numeric types (use these instead of int/float)
from overture.schema.system.numeric import (
    int8,
    int32,
    int64,
    uint8,
    uint16,
    uint32,
    float32,
    float64,
)
```

#### Templates

Copy-paste starting points for the four shapes you'll write most often — a plain
model, a feature, an enum, and a model with validation constraints — live together in
[Templates and quick reference](#templates-and-quick-reference) rather than being
repeated here.

---

### Basic Concepts

#### Models and Inheritance

##### What are Pydantic models?

Pydantic models are Python classes that define data structures and their constraints. Think of them like UML classes with built-in data validation - each model defines what fields are allowed and what types of data they can contain.

##### Model Base Classes and Inheritance

**What is a "base class"?** A base class defines common fields and behaviors that other classes can reuse. Think of it like a slide template - you create one layout, then make specific slides that use that structure.

**What is "inheritance"?** Inheritance means one class automatically gets all the fields and behaviors from another class. If Building inherits from OvertureFeature, it automatically gets all of Feature's fields (like `id`, `geometry`) plus any new fields you add to Building (like `height`). When multiple parent classes have the same field name, Python uses a [specific order](https://docs.python.org/3/tutorial/classes.html#multiple-inheritance) to determine which one takes precedence.

**@no_extra_fields** - Use for structured data components that should reject unknown fields:

```python
from overture.schema.system.model_constraint import no_extra_fields


@no_extra_fields
class Address(BaseModel):
    """A postal address - no extra fields allowed."""

    street: str
    city: str
    postal_code: str | None = None
    # Any field not defined here will cause validation to fail
```

**OvertureFeature[ThemeT, TypeT]** - A generic base class for all geospatial features with typed theme and type parameters:

```python
from typing import Literal
from overture.schema.common import OvertureFeature
from overture.schema.system.numeric import float64


class Building(OvertureFeature[Literal["buildings"], Literal["building"]]):
    """A building feature with strongly-typed theme and type."""

    # Inherits: id, theme, type, geometry, bbox, version, sources
    height: float64 | None = None
```

**What does "generic" mean?** The `OvertureFeature[ThemeT, TypeT]` syntax makes OvertureFeature a "generic" class - think of it like a template that can be customized with specific values. The square brackets `[]` contain "type parameters" that specify exactly what theme and type this feature represents.

**What are ThemeT and TypeT?** These are placeholders for specific text values:

- **ThemeT**: The data theme (like "buildings", "places", "transportation")
- **TypeT**: The specific feature type within that theme (like "building", "place", "segment")

**What is `Literal`?** `Literal` means the field must be exactly one of the specified values - nothing else is allowed. So `Literal["buildings"]` means this theme can only be "buildings", not any other string.

By specifying `OvertureFeature[Literal["buildings"], Literal["building"]]`, you're saying "this is a Feature that must have theme='buildings' and type='building'" - no other values are allowed. This prevents mistakes like accidentally creating a building with theme="places".

##### Inheritance Patterns

**Multiple inheritance** combines fields from several base classes:

```python
from typing import Literal
from overture.schema.common import OvertureFeature
from overture.schema.common.level import Stacked
from overture.schema.common.names import Named
from overture.schema.system.numeric import float64


class Building(
    OvertureFeature[Literal["buildings"], Literal["building"]], Named, Stacked
):
    # Gets fields from Feature: id, theme, type, geometry, etc.
    # Gets fields from Named: names
    # Gets fields from Stacked: level
    # Plus its own fields:
    height: float64 | None = None
```

##### Field Aliases

Sometimes you need a field name that conflicts with Python keywords or conventions (hint: you'll get an error when you try to use it). Use `Field(alias="<data field name>")` to map between Python-friendly field names and the actual data field names:

```python
from typing import Annotated
from pydantic import Field


class Building(OvertureFeature):
    # Use class_ in Python code, but "class" in the actual data
    class_: Annotated[str | None, Field(alias="class")] = None

    # Other common cases might include:
    type_: Annotated[str | None, Field(alias="type")] = None  # if type conflicts
    from_: Annotated[str | None, Field(alias="from")] = None  # from is a keyword
```

A common example is `class_` with `Field(alias="class")` since "class" is a Python keyword but a common field name in data schemas.

#### Field Types

##### Required vs Optional Fields

```python
class Building(OvertureFeature):
    # Required field (no default value)
    geometry: Geometry

    # Optional field (has default value of None)
    height: float64 | None = None
```

- **Required fields**: Must be provided when creating an instance
- **Optional fields**: Can be omitted; they have a default value (usually `None`)

> [!WARNING]
> **Always use `None` defaults** for optional fields. Non-`None` defaults create ambiguity between schema defaults and actual data values.

**Why do non-`None` defaults cause problems?**

1. **Data transformation ambiguity**: Pydantic adds default values that weren't in the input, making it impossible to distinguish between original data and schema defaults.

2. **Schema vs. data confusion**: Schemas serve multiple purposes:
   - **Validation only**: Check if existing data is valid (shouldn't transform it)
   - **Data processing**: Parse and potentially transform data with Pydantic
   - **Documentation**: Show developers what fields exist and what they mean

3. **Implicit semantic meaning**: Default values encode business logic into the schema, which should be in business logic instead.

**Better approaches:**

1. **Use `None` and document semantics:**

   ```python
   access_policy: Annotated[
       str | None,
       Field(description="Access policy for the place. When absent, assume 'open'"),
   ] = None
   ```

2. **Always populate in data pipeline:**

   ```python
   # In your data processing pipeline, always set the value
   place.access_policy = place.access_policy or "open"
   ```

Keep the schema separate from business logic. The schema describes the shape of data, not the business rules about what missing values mean.

##### Numeric Types

**Always use specific numeric types instead of Python's generic `int`/`float`:**

```python
from overture.schema.system.model_constraint import no_extra_fields
from overture.schema.system.numeric import (
    int8,
    int32,
    int64,  # Signed integers
    uint8,
    uint16,
    uint32,  # Unsigned integers
    float32,
    float64,  # Floating point
)


@no_extra_fields
class MyModel(BaseModel):
    # Signed integers with specific ranges
    level: int8 | None = None  # -128 to 127
    year: int32 | None = None  # -2,147,483,648 to 2,147,483,647
    timestamp: int64 | None = None  # Full 64-bit range

    # Unsigned integers (0 and positive only)
    red_value: uint8 | None = None  # 0 to 255 (like RGB values)
    port: uint16 | None = None  # 0 to 65,535 (like network ports)
    population: uint32 | None = None  # 0 to 4,294,967,295

    # Floating point numbers
    height: float64 | None = None  # Double precision (recommended)
    ratio: float32 | None = None  # Single precision
```

**When to use each:**

- **`int32`**: Most integer fields (years, counts, IDs)
- **`uint8`**: Small positive values (0-255), like color components, confidence percentages
- **`uint16`**: Medium positive values (0-65K), like ports, small counts
- **`uint32`**: Large positive values, like population, large IDs
- **`float64`**: Most decimal numbers (heights, coordinates, measurements) - **this is the default choice**
- **`float32`**: When space is critical and precision isn't

When in doubt, use `int32` (equivalent to `int`), `int64` (equivalent to `long`, although [not safely representable in JSON](https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Number/MAX_SAFE_INTEGER)), or `float64` (equivalent to `double`).

**Why specific numeric types matter:**

The specific numeric types are crucial for data interchange and storage compatibility:

- **Cross-platform consistency**: Ensures the same data types across Python, Arrow, Parquet, and other geospatial tools
- **Round-trip compatibility**: Data round-trips cleanly between Parquet files, databases (PostgreSQL, Trino), Shapefiles, and JSON Schema
- **Value range validation**: Prevents invalid values (e.g., negative heights, RGB values > 255)
- **Storage efficiency**: `uint8` uses 1 byte vs `int64` which uses 8 bytes
- **Built-in validation**: These types use Pydantic `Field()` constraints to validate ranges (e.g., `Field(ge=0, le=100)` ensures values stay within bounds)

##### Union Types

Union types allow a field to accept multiple different types. The `|` symbol means "or":

```python
from typing import Literal


class Building(OvertureFeature):
    # This field can be either a string OR None (most common union)
    name: str | None = None

    # This field can be one of specific string values OR None
    status: Literal["active", "inactive", "pending"] | None = None
```

**Common union patterns:**

```python
# Optional field (most common union)
height: float64 | None = None  # Can be a number or missing

# Specific string values (an alternative to enums where descriptions aren't needed)
priority: Literal["low", "medium", "high"] | None = None

# Boolean or None
is_verified: bool | None = None
```

**Union best practices:**

- Keep unions simple - avoid more than 2-3 types when possible
- Optional fields will include `None` to become optional
- Use `Literal` values for specific string choices rather than mixing basic types
- **Avoid mixed-type unions** like `str | int32` - these don't work well with many storage layers

> [!WARNING]
> **Storage compatibility**: Mixed-type unions (combining different basic types like `str | int32`) don't work with Parquet and other storage layers. Use `Literal` values or separate fields instead.

#### Field Enhancement

##### Adding Descriptions and Constraints with Annotated

`Annotated` is Python's way to add extra information (metadata) to a type without changing the type itself. Think of it like adding notes or constraints to a field definition.

**Basic concept:**

```python
from typing import Annotated
from pydantic import Field

# Without Annotated - just the type
height: float64 | None = None

# With Annotated - type + extra information
height: Annotated[
    float64 | None,  # The actual type (what kind of data)
    Field(description="Height in meters"),  # Extra metadata
] = None
```

**What goes inside `Annotated`:**

1. **First argument**: The actual type (`str`, `int32`, `list[str]`, etc.)
2. **Additional arguments**: Metadata like constraints, descriptions, validation rules

##### Field Constraints

Use Pydantic's `Field()` function to add constraints and descriptions:

**Numeric constraints:**

```python
from typing import Annotated
from pydantic import Field


class Building(OvertureFeature):
    # Range constraints
    height: Annotated[
        float64 | None, Field(ge=0, le=1000, description="Height in meters (0-1000m)")
    ] = None

    # Integer constraints
    floors: Annotated[
        int32 | None, Field(gt=0, lt=200, description="Number of floors (1-199)")
    ] = None
```

**Numeric constraint options:**

- **`ge`**: Greater than or equal to (≥)
- **`gt`**: Greater than (>)
- **`le`**: Less than or equal to (≤)
- **`lt`**: Less than (<)

**String constraints:**

```python
class Place(OvertureFeature):
    # Length constraints
    name: Annotated[
        str | None,
        Field(min_length=1, max_length=100, description="Place name (1-100 chars)"),
    ] = None

    # Pattern matching
    postal_code: Annotated[
        str | None, Field(pattern=r"^\d{5}(-\d{4})?$", description="US postal code")
    ] = None
```

**String constraint options:**

- **`min_length`**: Minimum string length
- **`max_length`**: Maximum string length
- **`pattern`**: Regular expression pattern (regex)

##### Deprecating Fields and Models

Mark a field with `Field(deprecated=...)` and a model with the `deprecated` decorator.
The message should say what to use instead.

```python
from typing import Annotated

from pydantic import BaseModel, Field
from typing_extensions import deprecated


class Building(BaseModel):
    levels: Annotated[int | None, Field(deprecated="Use `num_floors` instead.")] = None
    num_floors: int | None = None


@deprecated("Use `Building` instead.")
class Structure(BaseModel):
    height: float | None = None
```

The generated Markdown reference shows the message next to a deprecated field and at the
top of a deprecated model's page. A deprecated member of a discriminated union is
announced on the union's page. JSON Schema marks both `"deprecated": true`.

Deprecating a model does not deprecate its subclasses, though defining one raises a
`DeprecationWarning`, which fails a test run under `-W error`. A field whose type is a
deprecated model is not itself marked deprecated: mark that field too if it is going away.

#### Collections and Lists

##### Basic List Fields

```python
class Building(Feature):
    # Simple list of strings
    tags: list[str] | None = None

    # List of complex objects
    access_rules: list[AccessRule] | None = None
```

##### List Constraints

```python
from overture.schema.system.field_constraint import UniqueItemsConstraint


class Building(OvertureFeature):
    # List with size and uniqueness constraints
    categories: Annotated[
        list[str] | None,
        Field(min_length=1, max_length=10, description="1-10 categories"),
        UniqueItemsConstraint(),  # Must come AFTER Field()
    ] = None
```

**List constraint options:**

- **`min_length`**: Minimum number of items
- **`max_length`**: Maximum number of items
- **`UniqueItemsConstraint()`**: No duplicate items (custom validation)

**Important**: `UniqueItemsConstraint()` must come AFTER `Field()` for proper JSON Schema generation.

> [!CAUTION]
> **Constraint order matters**: Always put `Field()` before `UniqueItemsConstraint()` or JSON Schema generation will create `minLength` (string constraint) instead of `minItems` (array constraint).
>
> **Why**: Pydantic processes annotations in order for JSON Schema generation. `Field()` must come first to set up the field properly. For lists, `Field(min_length=1)` creates a `minItems` constraint in the JSON Schema because the type immediately before it is a list. If `UniqueItemsConstraint()` comes first, Pydantic doesn't see the list type and treats `min_length` as a string constraint (`minLength`).

##### List Behavior

Lists maintain their **insertion order** (the order data exists in the field), but they are **not automatically sorted**.

#### Enumerations

**What is an enumeration (enum)?** An enumeration is a way to define a fixed set of allowed values for a field. Think of it like a multiple-choice question - you define all the valid answers ahead of time, and users can only pick from those options.

For example, instead of allowing any string for a "status" field (which could lead to typos like "activ" or "Active"), you create an enum with exactly "active", "inactive", and "pending" as the only allowed values.

**Enums vs Literal:** You can achieve similar results with `Literal["active", "inactive", "pending"]`, but formal enums are better when you need descriptions, documentation, or want to reuse the same set of values across multiple fields.

##### Creating Enums

Enums define a fixed set of allowed values:

```python
from enum import StrEnum


class BuildingClass(StrEnum):
    """Further delineation of the building's built purpose."""

    RESIDENTIAL = "residential"
    COMMERCIAL = "commercial"
    INDUSTRIAL = "industrial"
    CIVIC = "civic"


# Usage in a model
class Building(OvertureFeature):
    class_: Annotated[BuildingClass | None, Field(alias="class")] = None
```

##### Documenting Enum Values

Add documentation to describe what the enum and its values mean. In Python, you do this with **docstrings** - text enclosed in triple quotes `"""` that describes what something does:

Use `DocumentedEnum` from `overture.schema.system.doc` when enum members need their own descriptions for code generation and documentation tooling. Each member takes a `(value, description)` tuple:

```python
from overture.schema.system.doc import DocumentedEnum


class VehicleType(str, DocumentedEnum):
    """Types of vehicles for transportation."""

    CAR = ("car", "Standard passenger vehicle")
    TRUCK = ("truck", "Commercial freight vehicle")
    BICYCLE = ("bicycle", "Human-powered two-wheeler")
    MOTORCYCLE = ("motorcycle", "Motorized two-wheeler")
```

Members without descriptions use the plain value form -- documentation is optional per-member:

```python
class ConnectionState(str, DocumentedEnum):
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    QUIESCING = (
        "quiescing",
        "Gracefully shutting down, rejecting new requests but completing existing ones",
    )
```

Use `DocumentedEnum` over a plain `StrEnum` when the enum members' semantics aren't obvious from their names and downstream tools (code generators, documentation renderers) need access to member-level descriptions. Use a plain `StrEnum` for self-explanatory values.

##### Why StrEnum?

A `StrEnum` member is also a `str`: it serializes to JSON as its value, compares equal to it, and gives it from `str()` and f-strings (`residential`, not `BuildingClass.RESIDENTIAL`).

---

### Advanced Patterns

#### Relationship Patterns

##### What are relationships?

Relationships represent connections between different features or models. Think of them like links that connect related pieces of information — for example, a building part that is structurally part of a building, or a division area that is administratively nested under a division.

Pydantic provides several ways to express these relationships, each suited to different use cases and complexity levels. Before choosing a pattern, it's important to understand the **semantic type** of the relationship you're modeling.

---

##### Semantic Relationship Types

Every relationship between two features carries a semantic meaning about coupling strength, lifecycle dependency, and ownership. The schema defines four relationship types, ordered from strongest to weakest coupling. The types describe the *nature* of the link, not which feature is "parent" or "child." Direction is implicit: the feature holding the reference is the source, and the type it references is the destination.

###### `COMPOSITION` — Structural Whole-Part

A structural whole-part relationship with lifecycle dependency. The part has no independent meaning outside the whole. Deleting the whole invalidates the part.

**Test question:** *"If I delete the whole, does keeping the part orphaned make any sense at all?"* If the answer is no, it's `COMPOSITION`.

**Examples:**
- `BuildingPart` → `Building` — part *is part of* building
- `DivisionBoundary` → `Division` — boundary line *defines the boundary of* division

###### `AGGREGATION` — Grouping Without Lifecycle Dependency

A grouping or collection relationship where both members are independently viable. No lifecycle dependency — the member survives reassignment to another group or orphaning.

**Test question:** *"Can both sides belong to something else or nothing and still be a valid map feature?"* If yes, they form an `AGGREGATION`.

**Examples:**
- `Route` → `Segment` — route *groups* segments
- `TrailSegment` → `NationalPark` — segment *is grouped by* park

###### `HIERARCHY` — Organizational Nesting

An organizational or classificatory nesting relationship. This is not about structural assembly — it's about administrative parentage, taxonomy, or categorization.

**Test question:** *"Is this about organizational subordination rather than structural assembly?"* If yes, it's `HIERARCHY`.

**Examples:**
- `DivisionArea` → `Division` — area *is child of* division
- `Division` → `Division` — child division nested under parent

###### `ASSOCIATION` — Peer-Level Reference

A peer-level reference with no ownership, containment, or nesting. Neither feature depends on or contains the other. This is the fallback when none of the stronger types apply.

**Test question:** *"Are these just peers that know about each other?"* If yes, it's `ASSOCIATION`.

**Examples:**
- `Segment` → `Connector` — segment references its start/end connector
- `Building` → `Address` — a building references its address, neither owns the other

---

##### Selection Priority

When a relationship could fit multiple types, the choice follows a **diamond decision**: start at the top, fork in the middle based on the *kind* of coupling, and fall through to the bottom only when no stronger type applies.

```text
    COMPOSITION
       / \
AGGREGATION  HIERARCHY
       \ /
    ASSOCIATION
```

| If the relationship implies...                          | Use            |
|---------------------------------------------------------|----------------|
| Structural whole-part with lifecycle dependency         | `COMPOSITION`  |
| Geometric boundary definition (lifecycle dependent)     | `COMPOSITION`  |
| Grouping/collection without lifecycle dependency        | `AGGREGATION`  |
| Organizational nesting or classification tree           | `HIERARCHY`    |
| Peer-level reference, no ownership or nesting           | `ASSOCIATION`  |

---

##### The `role` Field

The `Reference` annotation accepts an optional `role` parameter — a snake_case string that further qualifies the relationship from the source's perspective. It has no effect on schema validation; it is informational metadata for documentation and tooling.

Use `role` when the semantic type alone is ambiguous. For example, multiple `HIERARCHY` references on the same model can be disambiguated:

```python
# Without role: two HIERARCHY references to Division — which is which?
parent_division_id: Annotated[Id, Reference(Relationship.HIERARCHY, Division)]
capital_division_ids: Annotated[list[Id], Reference(Relationship.HIERARCHY, Division)]

# With role: unambiguous
parent_division_id: Annotated[
    Id, Reference(Relationship.HIERARCHY, Division, role="child_of")
]
capital_division_ids: Annotated[
    list[Id], Reference(Relationship.HIERARCHY, Division, role="has_as_capital")
]
```

The `role` must be a non-empty snake_case string (lowercase letters, digits, underscores). It describes the source's role relative to the target using source-perspective phrasing.

---

##### Implementation Patterns

###### 1. Direct References (Foreign Keys)

The fundamental pattern is a direct reference where one feature "points to" another using an ID field with type safety and semantic information.

```python
from typing import Annotated, Literal
from pydantic import Field
from overture.schema.common import OvertureFeature
from overture.schema.system.ref import Id, Reference, Relationship


# COMPOSITION — part points to its whole
class BuildingPart(OvertureFeature[Literal["buildings"], Literal["building_part"]]):
    """A structural part of a building."""

    building_id: Annotated[
        Id,
        Reference(Relationship.COMPOSITION, Building, role="part_of"),
        Field(description="The building to which this part belongs"),
    ]


# HIERARCHY — child points to parent
class DivisionArea(OvertureFeature[Literal["divisions"], Literal["division_area"]]):
    """Area polygon nested under a division."""

    division_id: Annotated[
        Id,
        Reference(Relationship.HIERARCHY, Division, role="child_of"),
        Field(description="Division ID of the parent division of this area."),
    ]


# ASSOCIATION — peer reference, no ownership
class ConnectorReference(BaseModel):
    """Reference to a connector feature."""

    connector_id: Annotated[
        Id, Reference(Relationship.ASSOCIATION, Connector, role="connects_to")
    ]
```

###### 2. Association as a Separate Feature (Complex Relationships)

When the relationship itself needs to store information, create a dedicated feature to represent it. This applies regardless of the semantic type — any of the four types can carry metadata.

**Simple relationship (use Pattern 1):**
- "Building Part A is part of Building B" — just needs an ID reference.

**Complex relationship (use Pattern 2):**
- "Admin Area X has City Center Y as its primary center since 2010 with 85% confidence" — the relationship has properties.

```python
class AdminCityCenterAssociation(
    OvertureFeature[Literal["associations"], Literal["admin_city_center"]]
):
    """Describes how an administrative area relates to a city center."""

    admin_area_id: Annotated[Id, Reference(Relationship.ASSOCIATION, AdminArea)]
    city_center_id: Annotated[Id, Reference(Relationship.ASSOCIATION, CityCenter)]

    # Information about the relationship itself
    relationship_type: Literal["primary_center", "secondary_center"] = "primary_center"
    established_date: str | None = None
    confidence_score: Annotated[float64, Field(ge=0.0, le=1.0)] | None = None
```

**When to use separate association features:**
- The relationship has properties (confidence scores, dates, types, notes).
- Many-to-many connections exist.
- You need to query the relationships independently.

###### 3. Collection References

When a feature needs to reference multiple other features, use a list of references. The semantic type still matters.

```python
# COMPOSITION — boundary defines two divisions
class DivisionBoundary(
    OvertureFeature[Literal["divisions"], Literal["division_boundary"]]
):
    """A boundary line between two divisions."""

    division_ids: Annotated[
        list[
            Annotated[
                Id, Reference(Relationship.COMPOSITION, Division, role="boundary_of")
            ]
        ],
        Field(min_length=2, max_length=2, description="Left and right divisions"),
    ]


# AGGREGATION — route groups segments
class Route(OvertureFeature[Literal["transportation"], Literal["route"]]):
    """A transportation route passing through multiple segments."""

    segment_ids: Annotated[
        list[Id],
        Reference(Relationship.AGGREGATION, TransportationSegment, role="groups"),
        Field(min_length=1, description="Ordered segments in this route"),
        UniqueItemsConstraint(),
    ]
```

---

##### Best Practices

###### Always Use Reference Annotations

Include `Reference` annotations for semantic clarity and documentation:

```python
# Good — complete relationship information with semantic type and role
division_id: Annotated[
    Id,
    Reference(Relationship.HIERARCHY, Division, role="child_of"),
    Field(description="Division ID of the parent division of this area."),
]

# Avoid — missing semantic information
division_id: Id
```

###### Choose the Right Semantic Type First, Then the Right Pattern

1. **Determine the semantic type** using the selection priority and test questions above.
2. **Then choose the implementation pattern:**
   - Simple relationships → Direct references (Pattern 1)
   - Relationships with metadata → Separate association features (Pattern 2)
   - One-to-many references → Collection references (Pattern 3)

#### Discriminated Unions

**What is a discriminated union?** A discriminated union is a type that can be backed by one of several different models, where a specific field (the "discriminator") determines which model it actually is. Think of it like a form that changes its fields based on a category selection.

```python
from typing import Annotated, Literal
from pydantic import Field
from overture.schema.common import OvertureFeature


# Base class with common fields
class TransportationSegment(
    OvertureFeature[Literal["transportation"], Literal["segment"]]
):
    subtype: Subtype  # This is the discriminator field
    # ... common fields for all segments


# Specific segment types
class RoadSegment(TransportationSegment):
    subtype: Literal[Subtype.ROAD]  # Must be "road"
    class_: Annotated[RoadClass, Field(alias="class")]
    speed_limits: SpeedLimits | None = None
    # ... road-specific fields


class RailSegment(TransportationSegment):
    subtype: Literal[Subtype.RAIL]  # Must be "rail"
    class_: Annotated[RailClass, Field(alias="class")]
    rail_flags: RailFlags | None = None
    # ... rail-specific fields


# Union type that automatically picks the right model based on subtype
Segment = Annotated[
    RoadSegment | RailSegment | WaterSegment, Field(discriminator="subtype")
]
```

The `discriminator="subtype"` tells Pydantic to look at the `subtype` field to determine which specific model to use. If `subtype` is "road", it uses `RoadSegment`; if "rail", it uses `RailSegment`.

##### Abstract vs Concrete Classes

**What's the difference?** In UML and traditional OOP, abstract classes cannot be instantiated - they serve as templates for concrete classes. In Pydantic, by default, **all classes are concrete** (can be instantiated), but you can make classes abstract when needed.

**Current pattern (all concrete):**

```python
# Both can be instantiated as map features
base_segment = TransportationSegment(subtype=Subtype.ROAD, geometry=...)  # Valid
road_segment = RoadSegment(subtype=Subtype.ROAD, geometry=..., class_=...)  # Valid
```

**Making the base class abstract:**

```python
from abc import ABC, abstractmethod
from typing import Annotated, Literal
from pydantic import Field


class TransportationSegment(
    OvertureFeature[Literal["transportation"], Literal["segment"]], ABC
):
    """Abstract base - cannot be instantiated directly."""

    subtype: Subtype  # Discriminator field

    @abstractmethod
    def get_speed_limit(self) -> float:
        """Each concrete type must implement this."""
        pass


class RoadSegment(TransportationSegment):
    """Concrete class - can be instantiated."""

    subtype: Literal[Subtype.ROAD]
    speed_limits: SpeedLimits | None = None

    def get_speed_limit(self) -> float:
        return self.speed_limits.max_speed if self.speed_limits else 50.0


# Now only concrete classes can be instantiated
# base_segment = TransportationSegment(...)  # TypeError: Can't instantiate abstract class
road_segment = RoadSegment(subtype=Subtype.ROAD, geometry=...)  # Valid
```

**Registration pattern (recommended when working with Overture models):**

Instead of making classes abstract, we use **entry point registration** where only specific concrete types are discoverable as map features:

```toml
# In packages/overture-schema-theme-transportation/pyproject.toml
[project.entry-points."overture.models"]
connector = "overture.schema.transportation:Connector"
segment = "overture.schema.transportation:Segment"
```

**Real example:** See [`packages/overture-schema-theme-transportation/src/overture/schema/transportation/segment/__init__.py`](packages/overture-schema-theme-transportation/src/overture/schema/transportation/segment/__init__.py) where:

- **`Segment`** is a discriminated union: `RoadSegment | RailSegment | WaterSegment`
- **`TransportationSegment`** is the concrete base class that all segment types inherit from
- **Individual segment types** (`RoadSegment`, `RailSegment`, `WaterSegment`) are NOT directly registered

**This registration pattern means:**

1. Only **`Segment`** (the union type) is discoverable as an official map feature
2. The union automatically resolves to the correct concrete type based on the `subtype` field
3. All classes (`TransportationSegment`, `RoadSegment`, etc.) can be reused as base classes for alternate implementations

#### Pattern Properties (Constrained Key-Value Maps)

**What are pattern properties?** Pattern properties let you create key-value maps where the keys must follow a specific pattern (like language codes) and values have specific types.

```python
from typing import Annotated
from pydantic import BaseModel, Field


@no_extra_fields
class Names(BaseModel):
    primary: str

    # Keys (strings) must match a language tag pattern, values are strings
    common: (
        Annotated[
            dict[
                # The key type
                Annotated[
                    str,
                    Field(
                        pattern=r"^[a-z]{2,3}(-[A-Z]{2})?$",
                        description="Language tag (e.g., 'en', 'es-MX')",
                    ),
                ],
                str,  # The value type
            ],
            Field(json_schema_extra={"additionalProperties": False}),
        ]
        | None
    ) = None
```

**Example data:**

```json
{
    "primary": "New York City",
    "common": {
        "es": "Ciudad de Nueva York",
        "fr": "New York",
        "zh-CN": "纽约市"
    }
}
```

The `additionalProperties: False` ensures only keys matching the pattern are allowed when generated JSON Schema is used.

#### Nested List Validation

**What is nested list validation?** This pattern validates both the outer list and the inner structure of each item, with constraints at multiple levels.

```python
from typing import Annotated
from pydantic import Field


# Each item has its own field validation
@no_extra_fields
class HierarchyItem(BaseModel):
    division_id: str
    name: str


class Division(OvertureFeature):
    # Nested list validation: outer list AND inner lists both have length constraints
    hierarchies: Annotated[
        list[  # Outer list
            Annotated[
                list[HierarchyItem],  # Inner list
                Field(min_length=1),  # Inner list must have at least 1 item
            ]
        ],
        Field(min_length=1),  # Outer list must have at least 1 hierarchy
    ]
```

This creates validation at three levels:

1. **Individual items**: Each `HierarchyItem` validates its own fields (`division_id`, `name`)
2. **Inner lists**: Each inner list must have at least 1 item (`min_length=1`)
3. **Outer list**: The `hierarchies` field must have at least 1 inner list (`min_length=1`)

#### Type Aliases for Reusable Patterns

**What are type aliases?** Type aliases let you create custom names for complex or frequently-used types. Think of them like creating shortcuts or nicknames for long type definitions.

**What is `NewType`?** `NewType` creates a distinct type that's based on an existing type but is treated as different for type checking purposes. This helps prevent mistakes like using an email address where you need a country code, or using a person's name where you need an ID - they're all strings, but they have different meanings and shouldn't be interchangeable.

**Note**: `NewType` is primarily useful when working with Pydantic models in Python code (development, testing, certain data processing tasks). It doesn't affect data validation or JSON Schema generation - it's a development tool to catch mistakes before they happen.

> [!WARNING]
> **Naming conflicts**: Never use the same name for a model class and type alias in the same module - this creates circular references and confusing code.

**Guidelines:**

- **Model classes**: Use noun names (`SourceItem`, `AccessRule`, `GeometricScope`)
- **Type aliases**: Use plural or descriptive names (`Sources`, `AccessRules`, `ConnectivityData`)
- **Avoid using the same names**: Use different names for models and type aliases, even if they're related

```python
from typing import NewType, Annotated
from pydantic import BaseModel, Field

# Create distinct types for different kinds of strings
SegmentId = NewType("SegmentId", str)  # IDs are strings, but distinct
CountryCode = NewType("CountryCode", str)  # Country codes are strings, but distinct

# Create aliases for complex field patterns
EmailList = NewType(
    "EmailList",
    Annotated[list[str], Field(min_length=1, description="List of email addresses")],
)


@no_extra_fields
class Contact(BaseModel):
    # Clear, self-documenting field types
    id: SegmentId  # Can't accidentally use a CountryCode here
    country: CountryCode  # Can't accidentally use a SegmentId here
    emails: EmailList  # Reusable validation pattern
```

**Why use type aliases?**

1. **Prevent mistakes**: `SegmentId` and `CountryCode` are both strings, but you can't mix them up when they're created using `NewType`
2. **Reusable patterns**: Define complex field validation once, use it many times
3. **Self-documenting code**: `EmailList` is clearer than `list[str]`
4. **Consistency**: Everyone uses the same validation rules for the same concept

---

### Integration Guide

#### Project Architecture

##### File Organization

Organize code by scope, and avoid circular imports.

**Cross-theme shared**: the `overture-schema-common` package. Definitions more than
one theme needs -- `OvertureFeature`, `Names`, `Sources`, the scoping framework.

**One module per feature type**: at the theme package root, named after the type in
snake_case.

```text
packages/overture-schema-theme-buildings/src/overture/schema/buildings/
    __init__.py         # re-exports the public names, declares __all__
    _common.py          # shared by Building and BuildingPart
    building.py         # Building, BuildingSubtype, BuildingClass
    building_part.py    # BuildingPart
```

The module owns everything specific to its type: the `Feature` subclass, its enums,
its NewTypes, and its supporting models. `building.py` defines `BuildingSubtype` and
`BuildingClass` next to `Building`, because nothing else uses them.

**Theme-level shared**: `_common.py` at the theme package root, for definitions two
or more types in the theme need. `buildings/_common.py` holds `Appearance`,
`RoofShape`, and the material enums that both `Building` and `BuildingPart` use. The
leading underscore marks the module private -- the theme's `__init__.py` re-exports
the public names from it.

**A type large enough to split**: a subpackage named after the type, applying the
same rules one level down.

```text
packages/overture-schema-theme-transportation/src/overture/schema/transportation/
    __init__.py         # re-exports from connector and segment
    connector.py        # Connector
    segment/
        __init__.py     # assembles the Segment discriminated union, re-exports
        _common.py      # TransportationSegment and what the arms share
        road.py         # RoadSegment and its supporting types
        rail.py         # RailSegment and its supporting types
        water.py        # WaterSegment
```

Every `__init__.py` re-exports its public names and declares `__all__`, so consumers
import from the package rather than reaching into the defining module:
`from overture.schema.buildings import Building`, not
`from overture.schema.buildings.building import Building`. Entry points name the
package root for the same reason -- `building = "overture.schema.buildings:Building"`.

There is no `models.py` / `enums.py` / `types.py` split. An enum lives in the module
whose type uses it, and moves up to `_common.py` when a second type needs it.

##### Import Organization

```python
# Standard library imports first
from enum import StrEnum
from typing import Annotated, Literal, NewType

# Third-party imports
from pydantic import BaseModel, ConfigDict, Field

# Cross-theme and system imports
from overture.schema.common.scoping import Heading, Scope, scoped
from overture.schema.system.doc import DocumentedEnum
from overture.schema.system.field_constraint import UniqueItemsConstraint
from overture.schema.system.model_constraint import no_extra_fields

# Local imports last -- siblings in the theme, then the module's own package
from ..connector import Connector
from ._common import SegmentSubtype, TransportationSegment
```

`uv run ruff format <file>` will sort your imports in this order automatically.

##### Why Not Use @field_validator or @model_validator?

This project uses a custom validation system that generates better JSON Schema output and supports code generation (without additional work, `@field_validator` and `@model_validator` don't make their constraints discoverable). Always use constraints from `overture.schema.system` instead of using Pydantic validation decorators:

```python
# Don't do this
@field_validator("categories")
def validate_categories_unique(cls, v):
    if v and len(v) != len(set(v)):
        raise ValueError("Categories must be unique")
    return v


# Do this instead
from overture.schema.system.field_constraint import UniqueItemsConstraint


class Building(OvertureFeature):
    categories: Annotated[
        list[str] | None,
        Field(min_length=1, description="Building categories"),
        UniqueItemsConstraint(),
    ] = None
```

#### Migrating from JSON Schema

If you're familiar with JSON Schema files (like `schema/schema.yaml`), this section helps translate those patterns to Pydantic models.

##### How $defs and $ref Translate

**JSON Schema approach:**

```yaml
# In defs.yaml
"$defs":
  propertyDefinitions:
    address:
      type: object
      properties:
        freeform: { type: string }
        locality: { type: string }

# In building.yaml
properties:
  address: { "$ref": "../defs.yaml#/$defs/propertyDefinitions/address" }
```

**Pydantic approach:**

```python
# In overture-schema-theme-addresses/src/overture/schema/addresses/address.py
@no_extra_fields
class Address(BaseModel):
    """A postal address."""

    freeform: str | None = None
    locality: str | None = None


# In overture-schema-theme-buildings/src/overture/schema/buildings/building.py
class Building(OvertureFeature):
    address: Address | None = None
```

**Primary differences:**

- JSON Schema uses `$ref` to reference definitions; Pydantic uses direct Python imports
- JSON Schema definitions live in `$defs`; Pydantic models are regular Python classes grouped into modules
- JSON Schema allows inline definitions; Pydantic encourages separate model classes

##### How Containers Work

**JSON Schema containers** (like `namesContainer`, `shapeContainer`) are reusable property groups:

```yaml
# In defs.yaml
propertyContainers:
  namesContainer:
    properties:
      names: { "$ref": "#/$defs/propertyDefinitions/allNames" }

  shapeContainer:
    properties:
      height: { type: number }
      num_floors: { type: integer }

# In building.yaml
allOf:
  - "$ref": ../defs.yaml#/$defs/propertyContainers/namesContainer
  - "$ref": ./defs.yaml#/$defs/propertyContainers/shapeContainer
```

**Pydantic equivalent** uses **mixin classes**:

```python
# namesContainer -> Named, in
# overture-schema-common/src/overture/schema/common/names.py
class Named(BaseModel):
    """Properties defining the names of a feature."""

    names: Names | None = None


# shapeContainer -> Appearance, in buildings/_common.py,
# shared by Building and BuildingPart
class Appearance(BaseModel):
    """Physical and visual properties of a building."""

    height: float64 | None = None
    num_floors: int32 | None = None
    # ... roof and facade fields


# Usage with multiple inheritance -- this is how Building is actually declared
class Building(
    OvertureFeature[Literal["buildings"], Literal["building"]],
    Named,
    Stacked,
    Appearance,
): ...  # inherits names, level, height, num_floors, and the rest from its parents
```

JSON Schema containers become **mixin classes** in Pydantic that you inherit from.

##### Common Translation Patterns

| JSON Schema | Pydantic | Notes |
|-------------|----------|-------|
| `"$ref": "other.yaml#/path"` | `from other import Model` | Direct Python imports |
| `allOf: [ref1, ref2]` | `class Model(Base1, Base2)` | Multiple inheritance |
| `minLength: 1` | `Field(min_length=1)` | Field constraints |
| `minimum: 0, maximum: 100` | `Field(ge=0, le=100)` | Numeric ranges |
| `uniqueItems: true` | `UniqueItemsConstraint()` | Custom constraint |
| `enum: [a, b, c]` | `class E(StrEnum): A="a"` | Enum class |
| `type: ["string", "null"]` | `str \| None = None` | Optional types |
| `if/then` conditional | Custom validation constraints | Model constraints |

---


---

## Development workflow


This project uses [uv](https://docs.astral.sh/uv/) for dependency management:

```bash
# Install dependencies for the entire workspace
uv sync --all-packages

# Run the tests affected by your changes, plus type/code quality checks
make check

# Run every test, regardless of what changed
make test-all

# Run tests for a specific package
uv run pytest packages/overture-schema-theme-buildings/

# Run tests matching a pattern
uv run pytest -k "buildings"
```

`make check` and `make test` select tests with
[pytest-testmon](https://testmon.org/). Testmon records which code each test ran (in
`.testmondata`) and runs only the tests whose code has changed since they last passed. Its
record is independent of git: an uncommitted edit that an earlier run already tested
counts as clean. So when `make check` prints `no tests ran` and exits 0, every test that
touches the current code has passed against it. The suite wasn't skipped.

Testmon tracks Python code, not data. A change to a golden baseline file or to the
`[[examples.<Model>]]` tables in a theme's `pyproject.toml` selects no tests, so run
`make test-all` after one.

Auto-format / fix code to align with project expectations:

```shell
uv run ruff check --fix
uv run ruff format
uv run docformatter --in-place --recursive packages/
```

---

## Templates and quick reference

### Reference

#### Complete Templates

##### Basic Model Template

```python
from typing import Annotated
from pydantic import BaseModel, Field
from overture.schema.system.model_constraint import no_extra_fields
from overture.schema.system.numeric import int8, float64


@no_extra_fields
class MyCustomType(BaseModel):
    """Brief description of what this represents."""

    # Required fields (no default value)
    name: str
    category: str

    # Optional fields (with default values)
    description: str | None = None

    # Field with constraints and description
    priority: Annotated[
        int8 | None,
        Field(
            ge=1, le=10, description="Priority level from 1 (lowest) to 10 (highest)"
        ),
    ] = None
```

##### Feature Template

```python
from typing import Annotated, Literal
from pydantic import Field
from overture.schema.common import OvertureFeature
from overture.schema.system.geometric import (
    Geometry,
    GeometryType,
    GeometryTypeConstraint,
)


class MyFeature(OvertureFeature[Literal["my_theme"], Literal["my_type"]]):
    """Description of what this feature represents."""

    # Geometry with constraints
    geometry: Annotated[
        Geometry,
        GeometryTypeConstraint(GeometryType.POINT),
        Field(description="Location of this feature"),
    ]

    # Custom fields
    my_field: str | None = None
```

##### Enum Template

```python
from enum import StrEnum


class MyEnum(StrEnum):
    """Description of what this enum represents."""

    VALUE_ONE = "value_one"
    VALUE_TWO = "value_two"
    VALUE_THREE = "value_three"
```

##### Model with Validation Constraints

```python
from typing import Annotated
from pydantic import BaseModel, Field
from overture.schema.system.field_constraint import UniqueItemsConstraint
from overture.schema.system.model_constraint import no_extra_fields


@no_extra_fields
class Contact(BaseModel):
    """Contact information with validation constraints."""

    name: str
    email: str | None = None
    phone: str | None = None

    # List with constraints
    tags: Annotated[
        list[str] | None,
        Field(min_length=1, description="Contact tags"),
        UniqueItemsConstraint(),  # No duplicate tags
    ] = None
```

##### Association Feature Template

```python
from typing import Annotated, Literal
from pydantic import Field
from overture.schema.common import OvertureFeature
from overture.schema.system.numeric import float64
from overture.schema.system.ref import Id, Reference, Relationship


class MyAssociation(
    OvertureFeature[Literal["associations"], Literal["my_association"]]
):
    """Represents a relationship between two features with metadata."""

    # References to the associated features
    # Relationship takes a *kind* (COMPOSITION / AGGREGATION / HIERARCHY /
    # ASSOCIATION); what the reference means is carried by `role`. Two
    # references to related features need distinct roles to stay unambiguous.
    feature_a_id: Annotated[
        Id,
        Reference(Relationship.ASSOCIATION, FeatureA, role="connects_from"),
        Field(description="First feature in the relationship"),
    ]

    feature_b_id: Annotated[
        Id,
        Reference(Relationship.ASSOCIATION, FeatureB, role="connects_to"),
        Field(description="Second feature in the relationship"),
    ]

    # Relationship metadata
    relationship_type: Literal["primary", "secondary"] = "primary"
    confidence: Annotated[float64 | None, Field(ge=0.0, le=1.0)] = None

    # Optional contextual information
    notes: str | None = None
```

#### Quick Reference

##### Essential Patterns (Most Common)

```python
# Basic field types
name: str  # Required string
name: str | None = None  # Optional string
count: int32  # Required integer
priority: Literal["high", "medium", "low"] | None = None  # Constrained values

# Validated fields
height: Annotated[float64 | None, Field(ge=0, description="Height in meters")] = None
tags: Annotated[list[str] | None, Field(min_length=1), UniqueItemsConstraint()] = None

# Association patterns -- Relationship is the kind, role is the meaning
parent_id: Annotated[
    Id | None,
    Reference(Relationship.HIERARCHY, ParentModel, role="child_of"),
] = None
connector_ids: list[Id]  # References to multiple related features
```

##### Model Templates

```python
# Non-feature model
@no_extra_fields
class Address(BaseModel):
    street: str
    city: str | None = None


# Feature model
class Building(OvertureFeature[Literal["buildings"], Literal["building"]]):
    geometry: Geometry
    height: float64 | None = None


# Enum
class Status(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"
```

##### Constraint Reference

| Type | Constraint | JSON Schema | Example |
|------|------------|-------------|---------|
| **Numeric** | `ge=0, le=100` | `minimum`, `maximum` | `Field(ge=0, le=100)` |
| **String** | `min_length=1, pattern=r"..."` | `minLength`, `pattern` | `Field(min_length=1, pattern=r"^[A-Z]+$")` |
| **List** | `min_length=1, UniqueItemsConstraint()` | `minItems`, `uniqueItems` | `Field(min_length=1), UniqueItemsConstraint()` |
| **Custom** | `LanguageTagConstraint()` | Custom validation | `LanguageTagConstraint()` |

##### Import Cheatsheet

```python
# Essential imports for most models
from typing import Annotated, Literal
from enum import StrEnum
from pydantic import Field
from overture.schema.common import OvertureFeature
from overture.schema.system.field_constraint import UniqueItemsConstraint
from overture.schema.system.model_constraint import no_extra_fields
from overture.schema.system.numeric import int32, float64

# For associations and references
from overture.schema.system.ref import Id, Reference, Relationship
```

##### Naming Conventions

- **Classes**: `PascalCase` (`Building`, `AccessRule`)
- **Fields**: `snake_case` (`construction_year`, `has_parts`)
- **Enums**: `UPPER_SNAKE_CASE = "value"` (`ACTIVE = "active"`)
