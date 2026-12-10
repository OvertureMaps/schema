"""
Interfaces for constraints that apply to an entire Pydantic model, not just one field.

- If you are authoring new model-level constraints, this module is for you: you will very likely
  want to derive a subclass of `ModelConstraint` or a more specific base class such as
  `FieldGroupConstraint` or `OptionalFieldGroupConstraint`.
- If you are looking to reuse existing constraints, this module is too low-level for you. You need
  one of the peer modules that implements a specific constraint type, such as: `forbid_if`,
  `min_fields_set`, `no_extra_fields`, or `radio_group`.
"""

from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
from typing import cast, final

from pydantic import (
    BaseModel,
    ConfigDict,
    model_validator,
)
from pydantic.json_schema import JsonDict, to_jsonable_python
from typing_extensions import override

from ..create_model import ModelT, create_model
from ..metadata import Key, Metadata


class ModelConstraint(ABC):
    """
    Interface for constraints that apply to an entire Pydantic model, not just one field.

    Model constraints have two advantages over Pydantic model validators (`@model_validator`).
    First, the model constraints defined in this package work across the Overture schema system's
    code generation targets. This means that generated validation code, such as the PySpark
    checks, validates the same data the same way Pydantic does. The targets render only the
    constraints defined in this package: a subclass defined elsewhere still validates in Pydantic
    and still contributes its JSON Schema, but code generation rejects it. Second, model
    constraints have integrated JSON Schema hooks
    to allow them to describe how the constraint should be applied at the JSON Schema level. The
    model constraints defined in this package all provide applicable JSON Schema enhancements.

    Parameters
    ----------
    name : str | None
        Friendly name of the constraint instance for error messaging purposes. This should be set
        to `None` if a constraint class was instantiated directly, or to the decorator name if the
        constraint was instantiated via decorator function.
    """

    def __init__(self, name: str | None = None) -> None:
        if name is None:
            name = type(self).__name__
        elif not isinstance(name, str):
            raise TypeError(
                f"`name` must be a `str`, but {name} has type `{type(name).__name__}`"
            )
        self.__name = name

    @property
    def name(self) -> str:
        """Returns the name of the constraint, e.g. "FooConstraint" or "@foo"."""
        return self.__name

    @final
    def decorate(self, model_class: type[ModelT]) -> type[ModelT]:
        """
        Decorate a Pydantic model, returning a new version of the model that has this constraint
        applied to it.

        This is a final method and should not be overridden by subclasses.

        Parameters
        ----------
        model_class : type[ModelT]
            Pydantic model to decorate. It is not decorated in-place, rather a new version of the
            model class is returned with this constraint attached to it.

        Returns
        -------
        type[ModelT]
            New version of `model_class` with this constraint applied to it

        Example
        -------
        As well as simply attaching the constraint to a model, this function can be used to
        implement a reusable `@decorator`.

        >>> from pydantic import BaseModel, ValidationError
        >>>
        >>> # Define a simple model constraint
        >>> class FooConstraint(ModelConstraint):
        ...     def validate_instance(self, model_instance: BaseModel) -> None:
        ...         if getattr(model_instance, "foo", None) != "bar":
        ...             raise ValueError('the `foo` field must equal "bar"')
        ...
        ...     def describe(self) -> str:
        ...         return '`foo` must equal "bar"'
        ...
        >>> # Define a decorator.
        >>> def foo(model_class: type[ModelT]) -> type[ModelT]:
        ...     return FooConstraint().decorate(model_class)
        ...
        >>> # Apply the decorator.
        >>> @foo
        ... class FooModel(BaseModel):
        ...     foo: str = "baz"
        ...
        >>> # Create an instance of the model, triggering the validation.
        >>> try:
        ...     foo = FooModel()
        ... except ValidationError as e:
        ...    assert 'the `foo` field must equal "bar"' in str(e)
        ...    print("Validation failed")
        Validation failed
        """
        if not isinstance(model_class, type):
            raise TypeError(f"`{self.name}` can only be applied to classes")
        if not issubclass(model_class, BaseModel):
            raise TypeError(
                f"`{self.name}` target class must inherit from `{BaseModel.__module__}.{BaseModel.__name__}`, but `{model_class.__name__}` does not"
            )
        self.validate_class(model_class)
        config = deepcopy(model_class.model_config)
        self.edit_config(model_class, config)
        metadata = Metadata.retrieve_from(model_class, Metadata()).copy()  # type: ignore[union-attr]
        model_constraints = (*ModelConstraint.get_model_constraints(model_class), self)
        metadata[_MODEL_CONSTRAINT_KEY] = model_constraints
        # Capture the constraint in a closure rather than passing a bound method.
        # Some Pydantic versions unwrap bound methods placed in the class namespace
        # and rebind `self` to the model instance, breaking the dispatch.
        constraint = self
        # Pydantic keys model validators by attribute name, and a subclass's validator replaces an
        # inherited one with the same key. Each constraint's position in the accumulated tuple,
        # which subclasses extend, gives a key unique along a single-inheritance chain.
        validator_key = f"{self.name}[{len(model_constraints) - 1}]"

        def _after_validator(model_instance: BaseModel) -> BaseModel:
            constraint.validate_instance(model_instance)
            return model_instance

        return create_model(
            model_class.__name__,
            __config__=config,
            __doc__=model_class.__doc__,
            __base__=model_class,
            __module__=model_class.__module__,
            __namespace__={
                validator_key: model_validator(mode="after")(_after_validator)
            },
            __metadata__=metadata,
        )

    def validate_class(self, model_class: type[BaseModel]) -> None:  # noqa: B027
        """
        Validate that the constraint is appropriate for the model class.

        This method is called by the `decorate` method to ensure this constraint is applicable to
        the class being decorated with it.

        Parameters
        ----------
        model_class : type[BaseModel]
            Pydantic model class being validated

        Raises
        ------
        TypeError
            If the model class is invalid.
        """

    def validate_instance(self, model_instance: BaseModel) -> None:  # noqa: B027
        """
        Validate the model instance against this constraint.

        Parameters
        ----------
        model_instance : BaseModel
            Pydantic model instance being validated

        Raises
        ------
        ValueError
            If the model is invalid
        """

    @abstractmethod
    def describe(self) -> str:
        """
        Describe in English what this constraint requires of a model instance.

        Validation errors and generated documentation both use this description, so a constraint
        reads the same wherever it is reported.

        Returns
        -------
        str
            Description, e.g. "`foo` is required when `bar` = `baz`"
        """

    @final
    def _violation(self, detail: str) -> ValueError:
        """
        Build the error raised when a model instance violates this constraint.

        Parameters
        ----------
        detail : str
            What the instance got wrong, phrased to follow "but", e.g. "`foo` is not set"

        Returns
        -------
        ValueError
            Error whose message is the constraint's description, the detail, and its name
        """
        return ValueError(f"{self.describe()}, but {detail} (`{self.name}`)")

    def edit_config(self, model_class: type[BaseModel], config: ConfigDict) -> None:  # noqa: B027
        """
        Make any changes to an existing config dictionary needed to reflect this constraint's
        validations.

        The existing config dictionary may already have been edited by other model constraints
        applied earlier in the process. Implementations must take care not to make changes that
        overwrite or alter the meaning of earlier changes made by other constraints.

        The `config` should never be in a state that makes applying this constraint impossible,
        because that state should already have been detected by `validate_class`.

        This method will often be used to extend the JSON Schema by amending `json_schema_extra`,
        but other changes can also be made.

        Parameters
        ----------
        model_class : type[BaseModel]
            Pydantic model class being validated
        config : ConfigDict
            Config dictionary to edit
        """

    @final
    @classmethod
    def get_model_constraints(
        cls: type["ModelConstraint"], model_class: type[BaseModel]
    ) -> tuple["ModelConstraint", ...]:
        """
        Return the model constraints that have been applied to the given Pydantic model class.

        This is a final method and should not be overridden by subclasses.

        The purpose of this method is to support code generation: code generators need to know which
        system-level constraints have been applied to the model in order to generate target-specific
        validation code for those constraints.

        Parameters
        ----------
        model_class : type[BaseModel]
            Pydantic model class to inspect.

        Returns
        -------
        tuple["ModelConstraint", ...]
            Constraints applied to `model_class`.

        Example
        -------
        >>> from pydantic import BaseModel
        >>> from overture.schema.system.model_constraint import require_any_of
        >>> @require_any_of("foo", "bar")
        ... class MyModel(BaseModel):
        ...     foo: int | None = None
        ...     bar: str | None = None
        ...
        >>> [c.name for c in ModelConstraint.get_model_constraints(MyModel)]
        ['@require_any_of']
        """
        return cast(
            tuple[ModelConstraint, ...],
            Metadata.retrieve_from(model_class, Metadata()).get(  # type: ignore[union-attr]
                _MODEL_CONSTRAINT_KEY, ()
            ),
        )


# Private: Used to construct the opaque metadata key.
class _ModelKeyClass:
    pass


# Private: Opaque metadata key.
_MODEL_CONSTRAINT_KEY = Key(
    f"{ModelConstraint.__module__}.{ModelConstraint.__qualname__}", _ModelKeyClass
)


class FieldGroupConstraint(ModelConstraint):
    """
    A model constraint that constrains a group of fields in the Pydantic model it decorates.

    Use this constraint as a base class when developing model constraints that affect lists of
    fields. It takes care of validating the list of field names at construction time (checking for
    duplicates, minimum count, and proper types). It then validates the model class being decorated
    (to ensure it contains all the expected fields). Subclasses may want to add additional
    validation, for example to check the types of the constrained fields.

    Use `OptionalFieldGroupConstraint` rather than `FieldGroupConstraint` if it is important that
    the fields in the group are all optional.

    Parameters
    ----------
    name : str | None
        Friendly name of the constraint instance for error messaging purposes. This should be set
        to `None` if a constraint class was instantiated directly, or to the decorator name if the
        constraint was instantiated via decorator function.
    field_names : tuple[str, ...]
        Names of at least two model fields affected by the constraint

    Raises
    ------
    ValueError
        If `field_names` has fewer than two names in it or contains duplicates
    TypeError
        If `field_names` is not a `tuple` of `str`
    """

    def __init__(self, name: str | None, field_names: tuple[str, ...]) -> None:
        super().__init__(name)
        self.__set_field_names(field_names)

    @property
    def field_names(self) -> tuple[str, ...]:
        return self.__field_names

    def __set_field_names(self, field_names: tuple[str, ...]) -> None:
        if not isinstance(field_names, tuple):
            raise TypeError(
                f"`field_names` must be a `tuple`, but {field_names} has type `{type(field_names).__name__}`"
            )
        elif len(field_names) == 0:
            raise ValueError("`field_names` cannot be empty, but it is")
        elif not all(isinstance(s, str) for s in field_names):
            raise TypeError(
                f"`field_names` must contain only `str` values, but {field_names} contains at least one non-`str` value"
            )
        dupes = [s for s, count in Counter(field_names).items() if count > 1]
        if dupes:
            raise ValueError(
                f"`field_names` must not contain duplicates, but {field_names} contains at least one repeated value"
            )
        self.__field_names = field_names

    @override
    def validate_class(self, model_class: type[BaseModel]) -> None:
        missing_fields = [
            f for f in self.field_names if f not in model_class.model_fields
        ]
        if missing_fields:
            raise TypeError(
                f"`{self.name}` specifies one or more fields that are not in the model class `{model_class.__name__}`: {', '.join(missing_fields)}"
            )


class OptionalFieldGroupConstraint(FieldGroupConstraint):
    """
    A model constraint that constrains a group of *optional* fields in the Pydantic model it
    decorates.

    Inherits all field validation behavior from FieldGroupConstraint and adds an additional check
    that all specified fields are optional.

    Parameters
    ----------
    name : str | None
        Friendly name of the constraint instance for error messaging purposes. This should be set
        to `None` if a constraint class was instantiated directly, or to the decorator name if the
        constraint was instantiated via decorator function.
    field_names : tuple[str, ...]
        Names of at least two model fields affected by the constraint
    """

    def __init__(self, name: str | None, field_names: tuple[str, ...]) -> None:
        super().__init__(name, field_names)

    @staticmethod
    def _field_has_non_none_value(model_instance: BaseModel, field_name: str) -> bool:
        return (
            field_name in model_instance.model_fields_set
            and getattr(model_instance, field_name) is not None
        )

    @override
    def validate_class(self, model_class: type[BaseModel]) -> None:
        super().validate_class(model_class)

        required_fields = [
            f for f in self.field_names if model_class.model_fields[f].is_required()
        ]
        if required_fields:
            raise TypeError(
                f"`{self.name}` expects all the fields to be optional, but at least one is required in the model class `{model_class.__name__}`: {', '.join(required_fields)}"
            )


class Condition(ABC):
    """
    Interface for a condition expression that evaluates to a boolean value, `True` or `False`.

    Conditions may be used to control the behavior of conditional constraints.

    Conditions can be negated using the `negate` method, the convenience operator `~`, or by
    explicitly instantiating an instance of `Not` that wraps `c`. In other words, for any condition
    `c`, the conditions `c.negate()`, `~c`, and `Not(c)` are `True` whenever `c` is `False`.
    """

    @final
    def __invert__(self) -> "Condition":
        return self.negate()

    @abstractmethod
    def validate_class(self, model_class: type[BaseModel]) -> None:
        """
        Validate that the constraint is appropriate for the model class.

        Parameters
        ----------
        model_class : type[BaseModel]
            Pydantic model class being validated

        Raises
        ------
        TypeError
            If the model class is invalid.
        """
        raise NotImplementedError()

    @abstractmethod
    def eval(self, model_instance: BaseModel) -> bool:
        """
        Evaluate the condition against a Pydantic model instance.

        This method must only be called on model instances where `validate_class` does not raise an
        exception on the instance's model class.

        Parameters
        ----------
        model_instance : BaseModel
            Model to evaluate the condition against

        Returns
        -------
        bool
            Whether the condition evaluated `true` or not
        """
        raise NotImplementedError()

    def negate(self) -> "Condition":
        """
        Return a condition that represents the logical negation of this condition.

        Returns
        -------
        "Condition"
            The negated condition.

        Examples
        --------
        >>> FieldEqCondition('foo', 'bar').negate()
        Not(FieldEqCondition(field_name='foo', value='bar'))

        The `~` operator can be used as shorthand.

        >>> ~FieldEqCondition('foo', 'bar')
        Not(FieldEqCondition(field_name='foo', value='bar'))
        """
        return Not(self)

    def describe(self) -> str:
        """
        Describe the condition in English, e.g. "`subtype` = `country`".

        Subclasses override this; the default is the condition's `repr`.
        """
        return repr(self)

    def json_schema(self, model_class: type[BaseModel]) -> JsonDict:
        """
        Return a JSON Schema that models the condition value with respect to a Pydantic model class.

        This method must only be called on model classes for which `validate_class` does not raise
        an exception.

        Parameters
        ----------
        model_class : type[BaseModel]
            Pydantic model class being this condition is being evaluated against

        Returns
        -------
        JsonDict
            JSON Schema for this condition with respect to `model_class`
        """
        raise NotImplementedError()


@dataclass(frozen=True, slots=True)
class Not(Condition):
    """
    A negated condition.
    """

    inner: Condition

    def __repr__(self) -> str:
        return f"Not({self.inner!r})"

    @override
    def validate_class(self, model_class: type[BaseModel]) -> None:
        return self.inner.validate_class(model_class)

    @override
    def eval(self, model_instance: BaseModel) -> bool:
        return not self.inner.eval(model_instance)

    @override
    def negate(self) -> Condition:
        return self.inner

    @override
    def describe(self) -> str:
        if isinstance(self.inner, FieldEqCondition):
            return self.inner._describe_comparison("≠")
        return f"not ({self.inner.describe()})"

    @override
    def json_schema(self, model_class: type[BaseModel]) -> JsonDict:
        return {"not": self.inner.json_schema(model_class)}


@dataclass(frozen=True, slots=True)
class __FieldCondition(Condition):
    field_name: str
    value: object

    def __post_init__(self) -> None:
        if not isinstance(self.field_name, str):
            raise TypeError(
                f"`field_name` must be a `str`, but {self.field_name!r} is a {type(self.field_name).__name__}"
            )

    @override
    def validate_class(self, model_class: type[BaseModel]) -> None:
        """
        Validate that the constraint is appropriate for the model class.

        Parameters
        ----------
        model_class : type[BaseModel]
            Pydantic model class being validated

        Raises
        ------
        TypeError
            If the model class is invalid.
        """
        if self.field_name not in model_class.model_fields:
            raise TypeError(
                f"model class `{model_class.__name__}` must contain the condition field {self.field_name!r}, but it does not"
            )


class FieldEqCondition(__FieldCondition):
    """
    Represents a condition that is true when a Pydantic field is set to a specific value.

    Parameters
    ----------
    field_name : str
        Name of the model field to check as part of the condition
    value : object
        Value the field must have for the condition to be true

    Examples
    --------
    >>> from pydantic import BaseModel
    >>>
    >>> class MyModel(BaseModel):
    ...    foo: str
    ...
    >>> condition = FieldEqCondition('foo', 'baz')
    >>> condition.validate_class(MyModel)
    >>>
    >>> condition.eval(MyModel(foo='bar'))
    False
    >>> condition.eval(MyModel(foo='baz'))
    True
    >>> condition.negate().eval(MyModel(foo='baz'))
    False
    >>> (~condition).eval(MyModel(foo='bar'))           # ~ is shorthand for `.negate()`
    True
    """

    @override
    def eval(self, model_instance: BaseModel) -> bool:
        actual_value = getattr(model_instance, self.field_name)
        return bool(actual_value == self.value)

    @override
    def describe(self) -> str:
        return self._describe_comparison("=")

    def _describe_comparison(self, operator: str) -> str:
        # From Python 3.11 an f-string of a mixed-in member such as
        # `class Kind(str, Enum)` gives `Kind.ROAD`, not `road`.
        value = self.value.value if isinstance(self.value, Enum) else self.value
        # `true`/`false`, as the data and the other constraint messages write them.
        text = str(value).lower() if isinstance(value, bool) else value
        return f"`{self.field_name}` {operator} `{text}`"

    @override
    def json_schema(self, model_class: type[BaseModel]) -> JsonDict:
        property_name = apply_alias(model_class, self.field_name)
        return {
            "properties": {property_name: {"const": to_jsonable_python(self.value)}}
        }


def quote_field_names(field_names: Sequence[str]) -> str:
    """
    Render field names as a comma-separated list of backtick-quoted names.

    Parameters
    ----------
    field_names : Sequence[str]
        The names to quote, in the order to list them.

    Returns
    -------
    str
        The quoted names joined by ", ".

    Example
    -------
    >>> quote_field_names(("foo", "bar"))
    '`foo`, `bar`'
    """
    return ", ".join(f"`{f}`" for f in field_names)


def pluralize(count: int, singular: str, plural: str | None = None) -> str:
    """
    Choose the form of a word that agrees with a count, like Rails' `pluralize`.

    Parameters
    ----------
    count : int
        How many of the thing there are.
    singular : str
        The form used for a count of one.
    plural : str | None
        The form used for any other count. Defaults to `singular` plus "s".

    Returns
    -------
    str
        `singular` when `count` is one, otherwise the plural form.

    Example
    -------
    >>> pluralize(1, "field")
    'field'
    >>> pluralize(2, "field")
    'fields'
    >>> pluralize(2, "is", "are")
    'are'
    """
    if count == 1:
        return singular
    return plural if plural is not None else f"{singular}s"


def apply_alias(model_class: type[BaseModel], field_name: str) -> str:
    """
    Resolve a field name to its alias if it has one.

    Parameters
    ----------
    model_class : type[BaseModel]
        Base model class that contains the field
    field_name : str
        Field name

    Returns
    -------
    str
        The alias, if the field has one, or the field name otherwise.

    Raises
    ------
    ValueError
        If the base model doesn't have a field with the given name.

    Example
    -------
    >>> from pydantic import BaseModel, Field
    >>> class Foo(BaseModel):
    ...     bar: str
    ...     baz: str = Field(alias = "qux")
    ...
    >>> print(f"applied alias for bar ➜ {apply_alias(Foo, 'bar')}")
    applied alias for bar ➜ bar
    >>> print(f"applied alias for baz ➜ {apply_alias(Foo, 'baz')}")
    applied alias for baz ➜ qux
    """
    try:
        field_info = model_class.model_fields[field_name]
    except KeyError as e:
        raise ValueError(
            f"model class `{model_class.__name__}` does not contain a field named {field_name!r}"
        ) from e
    if field_info.alias is not None:
        return field_info.alias
    return field_name
