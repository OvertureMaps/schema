"""Capacity extension for Overture `Place` and `Building` models.

Demonstrates a scalar `RootModel` extension decorated with `@extends(...)`.
"""

from pydantic import RootModel

from overture.schema.buildings import Building
from overture.schema.places import Place
from overture.schema.system.extension import extends
from overture.schema.system.numeric import uint8


@extends(Place, Building)
class Capacity(RootModel[uint8]):
    """The capacity property indicates the maximum occupancy of a Place or Building."""
