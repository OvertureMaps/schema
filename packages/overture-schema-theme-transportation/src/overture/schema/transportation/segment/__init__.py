"""Transportation segment feature."""

__path__ = __import__("pkgutil").extend_path(__path__, __name__)

from typing import Annotated

from pydantic import Field, Tag
from typing_extensions import TypeAliasType

from overture.schema.system import Feature

from ._common import (
    AccessRule,
    AccessType,
    ConnectorReference,
    LevelRule,
    ProhibitedTransitionRule,
    ProhibitedTransitionSequenceEntry,
    SegmentSubtype,
    Speed,
    SpeedLimitRule,
    TransportationSegment,
    WidthRule,
)
from .rail import RailClass, RailFlag, RailFlagRule, RailSegment
from .road import (
    DestinationLabels,
    DestinationLabelType,
    DestinationRule,
    DestinationSignSymbol,
    RoadClass,
    RoadFlag,
    RoadFlagRule,
    RoadSegment,
    RoadSubclass,
    RoadSubclassRule,
    RoadSurface,
    RoadSurfaceRule,
    RouteReference,
)
from .water import WaterSegment

# The public `Segment` type: a discriminated union over the three subtype models, keyed on the
# `subtype` field. Assembled here because it depends on the subtype classes imported above.
# `TypeAliasType` gives the union a name; its description lives in the `Field`, because a
# `TypeAliasType` takes no docstring.
Segment = TypeAliasType(
    "Segment",
    Annotated[
        Annotated[RoadSegment, Tag(SegmentSubtype.ROAD)]
        | Annotated[RailSegment, Tag(SegmentSubtype.RAIL)]
        | Annotated[WaterSegment, Tag(SegmentSubtype.WATER)],
        Field(
            title="Segment",
            description="""Transportation segment model representing linear travel infrastructure.

Encompasses road, rail, and water transportation segments. Models linear features that enable
movement of people, goods, and vehicles through structured networks. Each segment type provides
specialized attributes for its respective transportation mode.

Supports routing, mapping, navigation, and transportation network analysis through rich geometric
and attribute data.""",
            discriminator=Feature.field_discriminator(
                "subtype", RoadSegment, RailSegment, WaterSegment
            ),
        ),
    ],
)

__all__ = [
    "AccessRule",
    "AccessType",
    "ConnectorReference",
    "DestinationLabelType",
    "DestinationLabels",
    "DestinationRule",
    "DestinationSignSymbol",
    "LevelRule",
    "ProhibitedTransitionRule",
    "ProhibitedTransitionSequenceEntry",
    "RailClass",
    "RailFlag",
    "RailFlagRule",
    "RailSegment",
    "RoadClass",
    "RoadFlag",
    "RoadFlagRule",
    "RoadSegment",
    "RoadSubclass",
    "RoadSubclassRule",
    "RoadSurface",
    "RoadSurfaceRule",
    "RouteReference",
    "Segment",
    "SegmentSubtype",
    "Speed",
    "SpeedLimitRule",
    "TransportationSegment",
    "WaterSegment",
    "WidthRule",
]
