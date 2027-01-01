"""Types and data classes for Overture schema discovery system."""

from collections.abc import Callable, Iterable
from typing import TypeAlias

from pydantic import BaseModel
from typing_extensions import TypeForm

from .keys import ModelKey, TagProviderKey

# Tag providers receive the concrete `BaseModel` subclasses for an entry
# point. For class entries this is a one-element iterable; for
# discriminated unions it is every arm collected by `collect_types`.
TagProvider: TypeAlias = Callable[
    [Iterable[type[BaseModel]], ModelKey, set[str]],
    Iterable[str],
]
# An entry point loads a model class or a type form over model classes, such as a
# discriminated union, which is not a `BaseModel` subclass.
ModelDict: TypeAlias = dict[ModelKey, TypeForm[BaseModel]]
TagProviderDict: TypeAlias = dict[TagProviderKey, TagProvider]
