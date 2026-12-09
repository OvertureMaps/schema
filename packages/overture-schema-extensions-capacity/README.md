# overture-schema-extensions-capacity

An example Overture schema **extension** package that demonstrates a scalar `RootModel` extension.
It contributes an optional `capacity` field to both the `Place` and `Building` models.

## How it works

`Capacity` is a `RootModel[uint8]` subclass decorated with `@extends(Place, Building)`:

```python
from pydantic import RootModel

from overture.schema.buildings import Building
from overture.schema.places import Place
from overture.schema.system.extension import extends
from overture.schema.system.numeric import uint8


@extends(Place, Building)
class Capacity(RootModel[uint8]):
    """The capacity property indicates the maximum occupancy of a Place or Building."""
```

It is registered on the `overture.models` entry-point group:

```toml
[project.entry-points."overture.models"]
capacity = "overture.schema.extensions.capacity:Capacity"
```

At discovery time, `discover_models()` tags `capacity` with `extension` and merges an optional
`capacity: Capacity | None = None` field (preserving the `uint8` range constraint) into both
`Place` and `Building`.
