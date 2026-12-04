"""
Require every field in a group of fields to have a non-`None` value, but only if a condition is
true.
"""

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict
from typing_extensions import override

from .._json_schema import get_static_json_schema_extra, put_if, required_non_null
from ..create_model import ModelT
from .model_constraint import (
    Condition,
    OptionalFieldGroupConstraint,
    apply_alias,
    pluralize,
    quote_field_names,
)


def require_if(
    field_names: list[str] | tuple[str, ...],
    condition: Condition,
) -> Callable[[type[ModelT]], type[ModelT]]:
    """
    Decorate a Pydantic model class with a constraint requiring all of the named fields to have a
    non-`None` value, but only if a condition is true.

    To ensure parity between Python and JSON Schema validation, a field's value must be explicitly
    set to a non-`None` value to satisfy the constraint. Fields whose value was set by Pydantic
    using a default are treated as absent and violate the constraint, as do fields explicitly set
    to `None`.

    Parameters
    ----------
    field_names : list[str] | tuple[str, ...]
        List or tuple containing at least one unique field name to be conditionally required.
    condition : Condition
        Condition that must be true to require the named fields

    Returns
    -------
    Callable[[type[ModelT]], type[ModelT]]
        Decorator that applies the constraint to a Pydantic model class

    Example
    -------
    >>> from pydantic import BaseModel, ValidationError
    >>> from overture.schema.system.model_constraint import FieldEqCondition
    >>>
    >>> @require_if(['bar', 'baz'], FieldEqCondition('foo', 'special value'))
    ... class MyModel(BaseModel):
    ...     foo: str
    ...     bar: int | None = None
    ...     baz: str | None = None
    ...
    >>> MyModel(foo='something')                        # validates OK
    MyModel(foo='something', bar=None, baz=None)
    >>> MyModel(foo='special value', bar=42, baz='qux') # validates OK because bar/baz are provided
    MyModel(foo='special value', bar=42, baz='qux')
    >>>
    >>> try:
    ...     MyModel(foo='special value')
    ... except ValidationError as e:
    ...     assert (
    ...         '`bar`, `baz` are required when `foo` = `special value`, '
    ...         'but `bar`, `baz` are not set'
    ...     ) in str(e)
    ...     print('Validation failed')
    Validation failed
    >>>
    >>> try:
    ...     MyModel(foo='special value', bar=None, baz=None)
    ... except ValidationError as e:
    ...     assert (
    ...         '`bar`, `baz` are required when `foo` = `special value`, '
    ...         'but `bar`, `baz` are not set'
    ...     ) in str(e)
    ...     print('Validation failed')
    Validation failed
    """
    model_constraint = RequireIfConstraint._create_internal(
        f"@{require_if.__name__}",
        field_names,
        condition,
    )

    return model_constraint.decorate


class RequireIfConstraint(OptionalFieldGroupConstraint):
    """
    Class implementing the `require_if` decorator, which can also be used standalone.
    """

    def __init__(
        self,
        field_names: list[str] | tuple[str, ...],
        condition: Condition,
    ) -> None:
        super().__init__(None, tuple(field_names))
        self.__set_condition(condition)

    @classmethod
    def _create_internal(
        cls,
        name: str,
        field_names: list[str] | tuple[str, ...],
        condition: Condition,
    ) -> "RequireIfConstraint":
        instance = cls.__new__(cls)
        super(RequireIfConstraint, instance).__init__(name, tuple(field_names))
        instance.__set_condition(condition)
        return instance

    def __set_condition(self, condition: Condition) -> None:
        if not isinstance(condition, Condition):
            raise TypeError(
                f"`condition` must be a `{Condition.__name__}`, but {condition!r} has type `{type(condition).__name__}` (`{self.name}`)"
            )
        self.__condition = condition

    @property
    def condition(self) -> Condition:
        return self.__condition

    @override
    def validate_class(self, model_class: type[BaseModel]) -> None:
        super().validate_class(model_class)

        self.__condition.validate_class(model_class)

    @override
    def validate_instance(self, model_instance: BaseModel) -> None:
        super().validate_instance(model_instance)

        if not self.__condition.eval(model_instance):
            return

        missing_fields = [
            f
            for f in self.field_names
            if not self._field_has_non_none_value(model_instance, f)
        ]

        if missing_fields:
            raise self._violation(
                f"{quote_field_names(missing_fields)} {pluralize(len(missing_fields), 'is', 'are')} not set"
            )

    @override
    def describe(self) -> str:
        return (
            f"{quote_field_names(self.field_names)} {pluralize(len(self.field_names), 'is', 'are')} "
            f"required when {self.__condition.describe()}"
        )

    @override
    def edit_config(self, model_class: type[BaseModel], config: ConfigDict) -> None:
        super().edit_config(model_class, config)

        json_schema = get_static_json_schema_extra(config)

        aliases = [apply_alias(model_class, f) for f in self.field_names]
        put_if(
            json_schema,
            self.__condition.json_schema(model_class),
            required_non_null(aliases),
        )
