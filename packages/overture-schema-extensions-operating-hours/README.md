# overture-schema-extensions-operating-hours

An example Overture schema **extension** package. It contributes an optional `operating_hours`
field to the `Place` model, demonstrating how a third-party package can extend an existing Overture
model without modifying its source.

## How it works

`OperatingHours` is a Pydantic `BaseModel` decorated with `@no_extra_fields` and `@extends(Place)`:

```python
from overture.schema.places import Place
from overture.schema.system.extension import extends
from overture.schema.system.model_constraint import no_extra_fields


@no_extra_fields
@extends(Place)
class OperatingHours(BaseModel):
    primary: list[HourSet]
    rules: list[Rule] | None = None
```

It is registered on the `overture.models` entry-point group:

```toml
[project.entry-points."overture.models"]
operating_hours = "overture.schema.extensions.operating_hours:OperatingHours"
```

At discovery time, `discover_models()` tags `operating_hours` with `extension` and merges an
optional `operating_hours: OperatingHours | None = None` field into `Place`. Extension data
validates through the target feature models it extends.
