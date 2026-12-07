"""
Constraints on fields with string values.
"""

import re
from functools import cache
from typing import Any, NoReturn

from pydantic import (
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    ValidationError,
    ValidationInfo,
)
from pydantic_core import InitErrorDetails, SchemaError, SchemaValidator, core_schema

from .field_constraint import FieldConstraint

###################################
# General string constraint types #
###################################


class StringConstraint(FieldConstraint):
    """Base class for string-based constraints."""

    def _raise_validation_error(
        self, value: str, info: ValidationInfo, message: str
    ) -> NoReturn:
        context = info.context or {}
        loc = context.get("loc_prefix", ()) + ("value",)
        raise ValidationError.from_exception_data(
            title=self.__class__.__name__,
            line_errors=[
                InitErrorDetails(
                    type="value_error",
                    loc=loc,
                    input=value,
                    ctx={"error": message},
                )
            ],
        )

    def __get_pydantic_core_schema__(
        self, source: type[Any], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        python_schema = handler(str)

        def validate_string(value: str, info: ValidationInfo) -> str:
            self.validate(value, info)
            return value

        return core_schema.with_info_after_validator_function(
            validate_string, python_schema
        )


# Regex flags with an inline-group form. The inline form is how a flag reaches
# a regex engine other than Python's `re`: Pydantic's (Rust) engine, Spark's
# `rlike`, and the JSON Schema `pattern`. `re.UNICODE` has no entry: it is
# Python's implicit default on a compiled `str` pattern, every target engine is
# Unicode-aware without it, and the other engines reject `(?u)`.
_INLINE_FLAG_LETTERS: tuple[tuple[re.RegexFlag, str], ...] = (
    (re.IGNORECASE, "i"),
    (re.MULTILINE, "m"),
    (re.DOTALL, "s"),
    (re.VERBOSE, "x"),
)
_INLINE_FLAGS = re.UNICODE | re.IGNORECASE | re.MULTILINE | re.DOTALL | re.VERBOSE
# A global inline group, which Python requires at the start of the pattern.
_LEADING_INLINE_GROUP = re.compile(r"\(\?([a-zA-Z]+)\)")


def inline_pattern_source(pattern: re.Pattern[str]) -> str:
    """Render a compiled pattern as source an engine other than `re` can honor.

    Prepends an inline flag group (e.g. `(?i)`), so the flags are part of the
    source text rather than `re.compile` arguments no other engine sees. A
    flag the source already sets in its leading inline group is not repeated.

    Parameters
    ----------
    pattern : re.Pattern[str]
        The compiled pattern.

    Returns
    -------
    str
        The pattern source, prefixed with an inline group for any flag the
        source does not already set inline.

    Raises
    ------
    ValueError
        If the pattern has a flag with no inline form.
    """
    unsupported = re.RegexFlag(pattern.flags & ~_INLINE_FLAGS)
    if unsupported:
        raise ValueError(
            f"Regex flag {unsupported!r} has no inline form, so only Python's "
            f"`re` would apply it: {pattern.pattern!r}"
        )
    leading = _LEADING_INLINE_GROUP.match(pattern.pattern)
    inline = leading.group(1) if leading else ""
    letters = "".join(
        c
        for flag, c in _INLINE_FLAG_LETTERS
        if pattern.flags & flag and c not in inline
    )
    return f"(?{letters}){pattern.pattern}" if letters else pattern.pattern


@cache
def _pattern_validator(source: str) -> SchemaValidator:
    """Build, once per pattern source, the validator `PatternConstraint` enforces.

    Parameters
    ----------
    source : str
        Pattern source, flags inline.

    Returns
    -------
    SchemaValidator
        A `str` validator for `source` on Pydantic's Rust regex engine.
    """
    return SchemaValidator(_pattern_schema(source))


def _pattern_schema(source: str) -> core_schema.StringSchema:
    return core_schema.str_schema(pattern=source, regex_engine="rust-regex")


def _is_own_mismatch(error: ValidationError, source: str) -> bool:
    return any(
        e["type"] == "string_pattern_mismatch"
        and e.get("ctx", {}).get("pattern") == source
        for e in error.errors()
    )


class PatternConstraint(StringConstraint):
    r"""Generic pattern-based string constraint.

    Pydantic enforces the pattern with its own `pattern` support, which uses
    its Rust regex engine, and this constraint restates a mismatch in its own
    `error_message`. Consequences of the Rust engine:

    - `$` means absolute end of input, as it does in ECMA regex (JSON Schema)
      and as `\z` does in Java (Spark). Python's `re` lets `$` match before a
      trailing newline; the Rust engine does not. The model's `regex_engine`
      setting does not change this.
    - The pattern may match anywhere in the value, as it does in JSON Schema
      and Spark's `rlike`, rather than only at the start as `re.match` would.
      Anchor it with `^` to match from the start.
    - `\s` follows Unicode `White_Space`, which excludes U+001C to U+001F.
      Python's `re` counts those four as whitespace; ECMA regex does not.
    - Lookaround, backreferences and `\Z` are unsupported. A pattern using
      them raises `ValueError` at construction.
    - `flags` become an inline group (`(?i)...`) at the start of the pattern
      source, which Pydantic enforces and the JSON Schema `pattern` publishes.
      ECMA regex has no such group, so a JSON Schema validator rejects a
      flagged pattern, and codegen's Spark check supports only
      `re.IGNORECASE`. A flag with no inline form raises `ValueError`.

    `pattern` is a compiled `re.Pattern` because codegen reads it to render
    documentation and to build the Spark check. `validate` checks a value
    with the same engine; model validation does not call it, so a subclass
    that overrides it changes nothing a model enforces.

    Parameters
    ----------
    pattern : str
        Regular expression to match against.
    error_message : str
        Error message template. Use `{value}` to interpolate the failing
        value (the only available placeholder).
    flags : int
        Regex flags: any of `re.IGNORECASE`, `re.MULTILINE`, `re.DOTALL` and
        `re.VERBOSE`.
    description : str | None
        JSON Schema `description` annotation.
    min_length : int | None
        JSON Schema `minLength` annotation. Annotation only; not enforced.
    max_length : int | None
        JSON Schema `maxLength` annotation. Annotation only; not enforced.
    """

    def __init__(
        self,
        pattern: str,
        error_message: str,
        flags: int = 0,
        *,
        description: str | None = None,
        min_length: int | None = None,
        max_length: int | None = None,
    ) -> None:
        self.pattern = re.compile(pattern, flags)
        self.error_message = error_message
        self.description = description
        self.min_length = min_length
        self.max_length = max_length
        try:
            _pattern_validator(self._source)
        except SchemaError as error:
            raise ValueError(
                f"Pydantic's regex engine cannot compile {pattern!r}: {error}"
            ) from error

    @property
    def _source(self) -> str:
        return inline_pattern_source(self.pattern)

    # ANN401: `value` is the raw input, which need not be a string.
    def validate(self, value: Any, info: ValidationInfo) -> None:  # noqa: ANN401
        """Check `value` against the pattern the way model validation does.

        Parameters
        ----------
        value : Any
            The value to check.
        info : ValidationInfo
            Validation info; its `context` may give a `loc_prefix`.

        Raises
        ------
        ValidationError
            If `value` does not match, with this constraint's message.
        """
        source = self._source
        try:
            _pattern_validator(source).validate_python(value)
        except ValidationError as error:
            if not _is_own_mismatch(error, source):
                raise
            self._raise_validation_error(
                value, info, self.error_message.format(value=value)
            )

    def __get_pydantic_core_schema__(
        self, source: type[Any], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        pattern = self._source
        inner = handler(source)
        # Merging into a bare `str` schema keeps the pattern in the published
        # JSON Schema. Anything else, including a `str` schema that already
        # has a pattern, gets the pattern as a separate step, since merging
        # would replace the existing one.
        if inner["type"] == "str" and "pattern" not in inner:
            enforced: core_schema.CoreSchema = {
                **inner,
                "pattern": pattern,
                "regex_engine": "rust-regex",
            }
        else:
            enforced = core_schema.chain_schema([inner, _pattern_schema(pattern)])

        # ANN401: a wrap validator sees the raw input and returns whatever the
        # inner schema produced.
        def restate(
            value: Any,  # noqa: ANN401
            next_: core_schema.ValidatorFunctionWrapHandler,
            info: ValidationInfo,
        ) -> Any:  # noqa: ANN401
            try:
                return next_(value)
            except ValidationError as error:
                # Restate only this constraint's own mismatch. A non-string
                # input, or another pattern's mismatch, keeps its own error.
                if not _is_own_mismatch(error, pattern):
                    raise
                if isinstance(value, (bytes, bytearray)):
                    value = value.decode()
                self._raise_validation_error(
                    value, info, self.error_message.format(value=value)
                )

        return core_schema.with_info_wrap_validator_function(restate, enforced)

    def __get_pydantic_json_schema__(
        self, core_schema: core_schema.CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        json_schema = handler(core_schema)
        json_schema["pattern"] = self._source
        if self.description is not None:
            json_schema["description"] = self.description
        if self.min_length is not None:
            json_schema["minLength"] = self.min_length
        if self.max_length is not None:
            json_schema["maxLength"] = self.max_length
        return json_schema


########################################################################
# String constraints for specific use cases (organized alphabetically) #
########################################################################


class CountryCodeAlpha2Constraint(PatternConstraint):
    """Allows only ISO 3166-1 alpha-2 country codes."""

    def __init__(self) -> None:
        super().__init__(
            pattern=r"^[A-Z]{2}$",
            error_message="Invalid ISO 3166-1 alpha-2 country code: {value}",
            description="ISO 3166-1 alpha-2 country code",
            min_length=2,
            max_length=2,
        )


class HexColorConstraint(PatternConstraint):
    """Allows only hexadecimal color codes (e.g., #FF0000 or #FFF)."""

    def __init__(self) -> None:
        super().__init__(
            pattern=r"^#[0-9A-Fa-f]{3}([0-9A-Fa-f]{3})?$",
            error_message="Invalid hexadecimal color format: {value}. Must be in format #RGB or #RRGGBB (e.g., #FFF or #FF0000)",
            description="Hexadecimal color code in format #RGB or #RRGGBB",
        )


class JsonPointerConstraint(StringConstraint):
    """Allows only valid JSON Pointer values (RFC 6901)."""

    def validate(self, value: str, info: ValidationInfo) -> None:
        # Empty string represents root pointer
        if value == "":
            return

        if not value.startswith("/"):
            self._raise_validation_error(
                value,
                info,
                f"JSON Pointer must start with '/' or be empty string: {value}",
            )

    def __get_pydantic_json_schema__(
        self, core_schema: core_schema.CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        json_schema = handler(core_schema)
        json_schema["description"] = "JSON Pointer (RFC 6901)"
        return json_schema


class LanguageTagConstraint(PatternConstraint):
    """
    Allows only `BCP-47`_ language tags.

    This constraint validates BCP-47 language tags at the lexical or syntactic level. It verifies
    that candidate tags follow the grammar described in the RFC, but **not** that they are validly
    registered in IANA's `language subtag registry`_. In other words, this constraint can tell you
    that it *looks like* a real language tag, but not that it *is* a real language tag.

    .. _BCP-47: https://www.rfc-editor.org/rfc/bcp/bcp47.txt
    .. _language subtag registry: https://www.iana.org/assignments/language-subtag-registry/language-subtag-registry
    """

    def __init__(self) -> None:
        # Top-level groups in the pattern (left-to-right) correspond to BCP-47 langtag components:
        # 1. language, 2. ["-" script], 3. ["-" region], 4. *("-" variant), 5. *("-" extension)
        # See: https://www.rfc-editor.org/rfc/bcp/bcp47.txt
        super().__init__(
            pattern=r"^(?:(?:[A-Za-z]{2,3}(?:-[A-Za-z]{3}){0,3}?)|(?:[A-Za-z]{4,8}))(?:-[A-Za-z]{4})?(?:-[A-Za-z]{2}|[0-9]{3})?(?:-(?:[A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3}))*(?:-[A-WY-Za-wy-z0-9](?:-[A-Za-z0-9]{2,8})+)*$",
            error_message="Invalid IETF BCP-47 language tag: {value}",
            description="IETF BCP-47 language tag",
        )


class NoWhitespaceConstraint(PatternConstraint):
    """Allows only strings that contain no whitespace characters."""

    def __init__(self) -> None:
        super().__init__(
            pattern=r"^\S+$",
            error_message="String cannot contain whitespace characters: '{value}'",
            description="String without whitespace characters",
        )


class SnakeCaseConstraint(PatternConstraint):
    """Allows only strings that look like snake case identifiers, *e.g.* `"foo_bar"`."""

    def __init__(self) -> None:
        super().__init__(
            pattern=r"^[a-z0-9]+(_[a-z0-9]+)*$",
            error_message="Invalid category format: {value}. Must be snake_case (lowercase letters, numbers, underscores)",
            description="Category in snake_case format",
        )


class StrippedConstraint(PatternConstraint):
    """Allows only strings that have no leading/trailing whitespace."""

    def __init__(self) -> None:
        super().__init__(
            pattern=r"^(\S(.*\S)?)?$",
            error_message="String cannot have leading or trailing whitespace: {value}",
            description="String with no leading/trailing whitespace",
        )


class PhoneNumberConstraint(PatternConstraint):
    """Allows only international phone numbers."""

    def __init__(self) -> None:
        super().__init__(
            pattern=r"^\+\d{1,3}[\s\-\(\)0-9]+$",
            error_message="Invalid phone number format: {value}. Must start with + and country code",
            description="International phone number (+ followed by country code and number)",
        )


class RegionCodeConstraint(PatternConstraint):
    """Allows only ISO 3166-2 principal subdivision codes."""

    def __init__(self) -> None:
        super().__init__(
            pattern=r"^[A-Z]{2}-[A-Z0-9]{1,3}$",
            error_message="Invalid ISO 3166-2 subdivision code: {value}",
            description="ISO 3166-2 subdivision code",
            min_length=4,
            max_length=6,
        )


class WikidataIdConstraint(PatternConstraint):
    """Allows only Wikidata identifiers (Q followed by digits)."""

    def __init__(self) -> None:
        super().__init__(
            pattern=r"^Q\d+$",
            error_message="Invalid Wikidata identifier: {value}. Must be Q followed by digits (e.g., Q123)",
            description="Wikidata identifier (Q followed by digits)",
        )
