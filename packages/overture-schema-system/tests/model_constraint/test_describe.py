"""English renderings of conditions and model constraints, and the errors built on them."""

from enum import Enum

import pytest
from pydantic import BaseModel, ValidationError

from overture.schema.system.model_constraint import (
    Condition,
    FieldEqCondition,
    ForbidIfConstraint,
    MinFieldsSetConstraint,
    ModelConstraint,
    NoExtraFieldsConstraint,
    Not,
    RadioGroupConstraint,
    RequireAnyOfConstraint,
    RequireAnyTrueConstraint,
    RequireIfConstraint,
    pluralize,
    require_if,
)


class _Subtype(str, Enum):
    """From Python 3.11, an f-string of a member gives `_Subtype.COUNTRY`."""

    COUNTRY = "country"


@pytest.mark.parametrize(
    "condition,expected",
    [
        (FieldEqCondition("subtype", "country"), "`subtype` = `country`"),
        (FieldEqCondition("is_land", True), "`is_land` = `true`"),
        (Not(FieldEqCondition("is_land", False)), "`is_land` ≠ `false`"),
        (FieldEqCondition("subtype", _Subtype.COUNTRY), "`subtype` = `country`"),
        (Not(FieldEqCondition("subtype", "country")), "`subtype` ≠ `country`"),
        (Not(FieldEqCondition("subtype", _Subtype.COUNTRY)), "`subtype` ≠ `country`"),
        (
            Not(Not(FieldEqCondition("subtype", "country"))),
            "not (`subtype` ≠ `country`)",
        ),
    ],
)
def test_condition_describe(condition: Condition, expected: str) -> None:
    assert condition.describe() == expected


def test_condition_describe_defaults_to_repr() -> None:
    class Opaque(Condition):
        def validate_class(self, model_class: type[BaseModel]) -> None:
            pass

        def eval(self, model_instance: BaseModel) -> bool:
            return True

        def __repr__(self) -> str:
            return "Opaque()"

    assert Opaque().describe() == "Opaque()"


@pytest.mark.parametrize(
    "constraint,expected",
    [
        (
            RequireIfConstraint(["a"], FieldEqCondition("x", "y")),
            "`a` is required when `x` = `y`",
        ),
        (
            RequireIfConstraint(["a", "b"], Not(FieldEqCondition("x", "y"))),
            "`a`, `b` are required when `x` ≠ `y`",
        ),
        (
            ForbidIfConstraint(["a"], FieldEqCondition("x", "y")),
            "`a` is forbidden when `x` = `y`",
        ),
        (RequireAnyOfConstraint("a", "b"), "At least one of `a`, `b` must be set"),
        (RadioGroupConstraint("a", "b"), "Exactly one of `a`, `b` must be `true`"),
        (
            RequireAnyTrueConstraint(
                FieldEqCondition("a", True), FieldEqCondition("b", True)
            ),
            "At least one of `a`, `b` must be `true`",
        ),
        (
            RequireAnyTrueConstraint(
                FieldEqCondition("a", "x"), Not(FieldEqCondition("b", "y"))
            ),
            "At least one of these conditions must be true: `a` = `x`, `b` ≠ `y`",
        ),
        (MinFieldsSetConstraint(1), "At least 1 field must be present"),
        (MinFieldsSetConstraint(2), "At least 2 fields must be present"),
        (NoExtraFieldsConstraint(), "No fields other than those listed may be present"),
    ],
)
def test_constraint_describe(constraint: ModelConstraint, expected: str) -> None:
    assert constraint.describe() == expected


@pytest.mark.parametrize(
    "count,singular,plural,expected",
    [
        (1, "field", None, "field"),
        (0, "field", None, "fields"),
        (2, "field", None, "fields"),
        (1, "is", "are", "is"),
        (0, "is", "are", "are"),
        (2, "is", "are", "are"),
    ],
)
def test_pluralize(
    count: int, singular: str, plural: str | None, expected: str
) -> None:
    assert pluralize(count, singular, plural) == expected


class _ErrorModel(BaseModel):
    road_type: str = "residential"
    speed_limit_kph: int | None = None
    lanes: int | None = None
    a: bool = False
    b: bool = False
    c: bool = False


@pytest.mark.parametrize(
    "constraint,instance,expected",
    [
        (
            RequireIfConstraint(
                ["speed_limit_kph"], FieldEqCondition("road_type", "motorway")
            ),
            _ErrorModel(road_type="motorway"),
            (
                "`speed_limit_kph` is required when `road_type` = `motorway`, "
                "but `speed_limit_kph` is not set"
            ),
        ),
        (
            RequireIfConstraint(
                ["speed_limit_kph", "lanes"], FieldEqCondition("road_type", "motorway")
            ),
            _ErrorModel(road_type="motorway", lanes=2),
            (
                "`speed_limit_kph`, `lanes` are required when `road_type` = `motorway`, "
                "but `speed_limit_kph` is not set"
            ),
        ),
        (
            RequireIfConstraint(
                ["speed_limit_kph", "lanes"], FieldEqCondition("road_type", "motorway")
            ),
            _ErrorModel(road_type="motorway"),
            (
                "`speed_limit_kph`, `lanes` are required when `road_type` = `motorway`, "
                "but `speed_limit_kph`, `lanes` are not set"
            ),
        ),
        (
            ForbidIfConstraint(
                ["speed_limit_kph"], Not(FieldEqCondition("road_type", "motorway"))
            ),
            _ErrorModel(speed_limit_kph=50),
            (
                "`speed_limit_kph` is forbidden when `road_type` ≠ `motorway`, "
                "but `speed_limit_kph` is set"
            ),
        ),
        (
            RequireAnyOfConstraint("speed_limit_kph", "lanes"),
            _ErrorModel(),
            "At least one of `speed_limit_kph`, `lanes` must be set, but none is",
        ),
        (
            RadioGroupConstraint("a", "b", "c"),
            _ErrorModel(),
            "Exactly one of `a`, `b`, `c` must be `true`, but none is",
        ),
        (
            RadioGroupConstraint("a", "b", "c"),
            _ErrorModel(a=True, c=True),
            "Exactly one of `a`, `b`, `c` must be `true`, but `a`, `c` are",
        ),
        (
            RequireAnyTrueConstraint(
                FieldEqCondition("a", True), FieldEqCondition("b", True)
            ),
            _ErrorModel(),
            "At least one of `a`, `b` must be `true`, but none is",
        ),
        (
            RequireAnyTrueConstraint(
                FieldEqCondition("road_type", "motorway"), FieldEqCondition("a", True)
            ),
            _ErrorModel(),
            (
                "At least one of these conditions must be true: "
                "`road_type` = `motorway`, `a` = `true`, but none is"
            ),
        ),
        (
            MinFieldsSetConstraint(1),
            _ErrorModel(),
            "At least 1 field must be present, but none is",
        ),
        (
            MinFieldsSetConstraint(2),
            _ErrorModel(),
            "At least 2 fields must be present, but none is",
        ),
        (
            MinFieldsSetConstraint(2),
            _ErrorModel(a=True),
            "At least 2 fields must be present, but only 1 is",
        ),
        (
            MinFieldsSetConstraint(3),
            _ErrorModel(a=True, b=True),
            "At least 3 fields must be present, but only 2 are",
        ),
    ],
)
def test_error_message(
    constraint: ModelConstraint, instance: BaseModel, expected: str
) -> None:
    with pytest.raises(ValueError) as exc_info:
        constraint.validate_instance(instance)
    assert str(exc_info.value) == f"{expected} (`{constraint.name}`)"


def test_decorated_model_error_omits_condition_repr() -> None:
    @require_if(["speed_limit_kph"], FieldEqCondition("road_type", "motorway"))
    class Road(BaseModel):
        road_type: str
        speed_limit_kph: int | None = None

    with pytest.raises(ValidationError) as exc_info:
        Road(road_type="motorway")

    message = str(exc_info.value)
    assert (
        "`speed_limit_kph` is required when `road_type` = `motorway`, "
        "but `speed_limit_kph` is not set (`@require_if`)"
    ) in message
    assert "FieldEqCondition" not in message
