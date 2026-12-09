"""Tests for the capacity extension package (a scalar `RootModel` extension)."""

from typing import cast

import pytest
from pydantic import BaseModel, ValidationError

from overture.schema.buildings import Building
from overture.schema.extensions.capacity import Capacity
from overture.schema.places import Place
from overture.schema.system.discovery import discover_models
from overture.schema.system.extension import (
    create_extended_model,
    extension_targets,
)
from overture.schema.system.geometric import Geometry

PlaceWithCapacity: type[BaseModel] = create_extended_model(
    Place, {"capacity": Capacity}
)
BuildingWithCapacity: type[BaseModel] = create_extended_model(
    Building, {"capacity": Capacity}
)


def _model(value: object) -> type[BaseModel]:
    assert isinstance(value, type) and issubclass(value, BaseModel)
    return value


def _field(model: BaseModel, name: str) -> object:
    return cast(object, getattr(model, name))


def test_capacity_targets_place_and_building() -> None:
    assert extension_targets(Capacity) == (Place, Building)


def test_capacity_enforces_uint8_range() -> None:
    assert Capacity.model_validate(5).root == 5
    with pytest.raises(ValidationError):
        Capacity.model_validate(300)  # exceeds uint8


def test_place_gains_capacity() -> None:
    place = PlaceWithCapacity(
        id="p1",
        theme="places",
        type="place",
        version=1,
        geometry=Geometry.from_wkt("POINT (0 0)"),
        capacity=42,
    )
    assert _field(place, "capacity") == Capacity(42)
    assert place.model_dump(mode="json")["properties"]["capacity"] == 42
    with pytest.raises(ValidationError):
        PlaceWithCapacity(
            id="p1",
            theme="places",
            type="place",
            version=1,
            geometry=Geometry.from_wkt("POINT (0 0)"),
            capacity=300,
        )


def test_building_gains_capacity() -> None:
    building = BuildingWithCapacity(
        id="b1",
        theme="buildings",
        type="building",
        version=1,
        geometry=Geometry.from_wkt("POLYGON ((0 0, 0 1, 1 1, 1 0, 0 0))"),
        capacity=100,
    )
    assert _field(building, "capacity") == Capacity(100)
    assert building.model_dump(mode="json")["properties"]["capacity"] == 100


def test_unrelated_model_not_extended() -> None:
    class Unrelated(BaseModel):
        value: int

    assert create_extended_model(Unrelated, {"capacity": Capacity}) is Unrelated


def test_discovery_applies_capacity_to_both_targets() -> None:
    models = discover_models()
    by_name = {key.name: model for key, model in models.items()}
    assert "capacity" in _model(by_name["place"]).model_fields
    assert "capacity" in _model(by_name["building"]).model_fields
