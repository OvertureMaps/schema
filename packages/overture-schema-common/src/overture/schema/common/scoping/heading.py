"""
Types supporting the heading scope.
"""

from enum import StrEnum


class Heading(StrEnum):
    """
    Travel direction along an oriented path: forward or backward.
    """

    FORWARD = "forward"
    BACKWARD = "backward"
