"""Arrange model-level constraint descriptions for documentation rendering.

Each constraint describes itself (`ModelConstraint.describe`), the same text
its validation error reports. This module merges `require_if`/`forbid_if`
constraints that differ only in the condition's value, wording each merged
group itself ("when `subtype` is one of: ..."), which no validation error
reports, and maps each description to the fields it references.
"""

from __future__ import annotations

from dataclasses import dataclass

from overture.schema.system import plain_value
from overture.schema.system.model_constraint import (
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
    quote_field_names,
)

__all__ = ["analyze_model_constraints"]

_ConditionalConstraint = RequireIfConstraint | ForbidIfConstraint


@dataclass(frozen=True)
class _ConstraintEntry:
    """A constraint description paired with the field names it affects."""

    description: str
    field_names: frozenset[str]


def _conditional_verb(constraint: _ConditionalConstraint) -> str:
    """Return 'required' or 'forbidden' based on constraint type."""
    return "required" if isinstance(constraint, RequireIfConstraint) else "forbidden"


def _consolidation_key(
    constraint: _ConditionalConstraint,
) -> tuple[type, tuple[str, ...], str] | None:
    """Return a grouping key if the constraint is consolidatable, else None.

    Consolidatable: same type, same field_names, plain FieldEqCondition
    (not negated) on the same condition field.
    """
    cond = constraint.condition
    if not isinstance(cond, FieldEqCondition):
        return None
    return (type(constraint), constraint.field_names, cond.field_name)


def _as_field_eq(constraint: _ConditionalConstraint) -> FieldEqCondition:
    """Narrow a conditional constraint's condition to FieldEqCondition.

    Only called on constraints that passed _consolidation_key, which
    rejects non-FieldEqCondition conditions.
    """
    cond = constraint.condition
    if not isinstance(cond, FieldEqCondition):
        raise TypeError(f"Expected FieldEqCondition, got {type(cond).__name__}")
    return cond


def _describe_consolidated(
    constraints: list[_ConditionalConstraint],
) -> str:
    """Describe a group of consolidated conditional constraints."""
    first = constraints[0]
    fields = quote_field_names(first.field_names)
    verb = _conditional_verb(first)
    cond_field = _as_field_eq(first).field_name
    values = ", ".join(f"`{plain_value(_as_field_eq(c).value)}`" for c in constraints)
    return (
        f"{fields} {pluralize(len(first.field_names), 'is', 'are')} {verb} "
        f"when `{cond_field}` is one of: {values}"
    )


def _condition_field_names(condition: object) -> frozenset[str]:
    """Extract field names referenced by a condition."""
    if isinstance(condition, Not):
        condition = condition.inner
    if isinstance(condition, FieldEqCondition):
        return frozenset({condition.field_name})
    return frozenset()


def _affected_field_names(constraint: ModelConstraint) -> frozenset[str]:
    """Return all field names referenced by a constraint.

    Includes both constrained field_names and condition trigger fields.
    Returns empty set for constraints that don't reference specific fields
    (NoExtraFieldsConstraint, MinFieldsSetConstraint).
    """
    if isinstance(constraint, (NoExtraFieldsConstraint, MinFieldsSetConstraint)):
        return frozenset()
    if isinstance(constraint, (RequireIfConstraint, ForbidIfConstraint)):
        return frozenset(constraint.field_names) | _condition_field_names(
            constraint.condition
        )
    if isinstance(constraint, (RequireAnyOfConstraint, RadioGroupConstraint)):
        return frozenset(constraint.field_names)
    if isinstance(constraint, RequireAnyTrueConstraint):
        return frozenset().union(
            *(_condition_field_names(condition) for condition in constraint.conditions)
        )
    return frozenset()


def _analyze_constraints(
    constraints: tuple[ModelConstraint, ...],
) -> list[_ConstraintEntry]:
    """Analyze constraints into descriptions paired with affected fields.

    Handles consolidation, preserving original declaration order.
    """
    groups: dict[
        tuple[type, tuple[str, ...], str], list[tuple[int, _ConditionalConstraint]]
    ] = {}
    standalone: list[tuple[int, ModelConstraint]] = []

    for i, c in enumerate(constraints):
        if isinstance(c, (RequireIfConstraint, ForbidIfConstraint)):
            key = _consolidation_key(c)
            if key is not None:
                groups.setdefault(key, []).append((i, c))
                continue
        standalone.append((i, c))

    entries: list[tuple[int, _ConstraintEntry]] = []

    for group_items in groups.values():
        first_idx = group_items[0][0]
        group_constraints = [c for _, c in group_items]
        all_fields: frozenset[str] = frozenset().union(
            *(_affected_field_names(c) for c in group_constraints)
        )
        if len(group_constraints) == 1:
            desc = group_constraints[0].describe()
        else:
            desc = _describe_consolidated(group_constraints)
        entries.append((first_idx, _ConstraintEntry(desc, all_fields)))

    for idx, c in standalone:
        entries.append((idx, _ConstraintEntry(c.describe(), _affected_field_names(c))))

    entries.sort(key=lambda e: e[0])
    return [entry for _, entry in entries]


def analyze_model_constraints(
    constraints: tuple[ModelConstraint, ...],
) -> tuple[list[str], dict[str, list[str]]]:
    """Analyze constraints into descriptions and per-field notes in one pass.

    Returns (descriptions, field_notes) where descriptions is the list of
    human-readable constraint strings and field_notes maps field names to
    constraint descriptions that reference them.
    """
    entries = _analyze_constraints(constraints)

    descriptions = [entry.description for entry in entries]

    field_notes: dict[str, list[str]] = {}
    for entry in entries:
        for name in entry.field_names:
            field_notes.setdefault(name, []).append(entry.description)

    return descriptions, field_notes
