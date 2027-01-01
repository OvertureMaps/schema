"""`Segment` is a named discriminated union, not a class."""

from overture.schema.system.discovery import discover_models
from overture.schema.transportation import Segment


def test_segment_is_named() -> None:
    assert Segment.__name__ == "Segment"


def test_segment_entry_point_carries_its_theme_tag() -> None:
    key = next(k for k in discover_models() if k.name == "segment")

    assert "overture:theme=transportation" in key.tags
    assert "feature" in key.tags
