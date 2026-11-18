"""Field sources and revision classification helpers.

Owner: M6 | Layer: L3 | Status: implementation
Private to this module: other modules must not import it.
Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.contracts.activity import (
    DRL_RELEVANT_FIELDS,
    SIGNIFICANT_FIELDS,
    FieldChange,
)
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    ValueSource,
)


@dataclass(frozen=True)
class ChangeClassification:
    """Private immutable classification of recorded field changes.

    Attributes:
        is_significant: Whether any change affects tracking/reminders (significant fields,
            or status transitioning to cancelled).
        drl_relevant: Whether any change affects ĐRL estimate calculation.
    """

    is_significant: bool
    drl_relevant: bool


def _is_status_cancelled(value: object) -> bool:
    """Return True if recorded value is exactly ActivityStatus.CANCELLED."""
    return value == ActivityStatus.CANCELLED


def initial_field_sources(source: ValueSource) -> dict[ActivityField, ValueSource]:
    """Return a fresh dictionary mapping all 17 ActivityField groups to the given ValueSource.

    Used when initializing field provenance:
    - New AI activities get ValueSource.AI for all fields.
    - Manually created activities get ValueSource.USER for all fields.

    Parameters:
        source: The ValueSource (ValueSource.AI or ValueSource.USER) to initialize with.

    Returns:
        A fresh dict mapping each ActivityField to the provided ValueSource.

    Raises:
        TypeError: If `source` is not a ValueSource or string convertible to ValueSource.
        ValueError: If `source` is an invalid ValueSource string.

    Examples:
        >>> from app.contracts.enums import ActivityField, ValueSource
        >>> sources = initial_field_sources(ValueSource.AI)
        >>> len(sources)
        17
        >>> sources[ActivityField.TITLE]
        <ValueSource.AI: 'ai'>
        >>> manual_sources = initial_field_sources(ValueSource.USER)
        >>> manual_sources[ActivityField.TITLE]
        <ValueSource.USER: 'user'>
    """
    if isinstance(source, str) and not isinstance(source, ValueSource):
        try:
            source = ValueSource(source)
        except ValueError as exc:
            raise ValueError(f"Invalid ValueSource: {source!r}") from exc
    elif not isinstance(source, ValueSource):
        raise TypeError(f"source must be a ValueSource, got {type(source).__name__}")

    return {field: source for field in ActivityField}


def classify_changes(changes: Sequence[FieldChange]) -> ChangeClassification:
    """Classify recorded field changes as significant and/or ĐRL-relevant.

    A change is significant if it affects schedule, format, location,
    deadlines, URLs, explicit ĐRL, or marks the status as cancelled.
    A change is ĐRL-relevant if it alters fields evaluated by the ĐRL tagger/rules.
    Status changes are never ĐRL-relevant on their own.

    Parameters:
        changes: A sequence of recorded FieldChange DTOs.

    Returns:
        ChangeClassification with `is_significant` and `drl_relevant` boolean flags.

    Raises:
        TypeError: If `changes` is not a sequence (e.g. None, str) or contains
            elements that are not FieldChange instances.

    Examples:
        >>> from app.contracts.activity import FieldChange
        >>> from app.contracts.enums import ActivityField, ActivityStatus
        >>> classify_changes([])
        ChangeClassification(is_significant=False, drl_relevant=False)
        >>> classify_changes([FieldChange(field=ActivityField.TITLE, old="A", new="B")])
        ChangeClassification(is_significant=False, drl_relevant=True)
        >>> classify_changes([
        ...     FieldChange(field=ActivityField.STATUS, old="published", new="cancelled")
        ... ])
        ChangeClassification(is_significant=True, drl_relevant=False)
        >>> classify_changes([
        ...     FieldChange(field=ActivityField.STATUS, old="pending_confirmation", new="published")
        ... ])
        ChangeClassification(is_significant=False, drl_relevant=False)
    """
    if changes is None or isinstance(changes, (str, bytes)):
        raise TypeError(f"changes must be a Sequence[FieldChange], got {type(changes).__name__}")
    if not isinstance(changes, Sequence):
        raise TypeError(f"changes must be a Sequence[FieldChange], got {type(changes).__name__}")

    is_significant = False
    drl_relevant = False

    for change in changes:
        if not isinstance(change, FieldChange):
            raise TypeError(f"Expected FieldChange element, got {type(change).__name__}")

        field = change.field

        if not drl_relevant and field in DRL_RELEVANT_FIELDS:
            drl_relevant = True

        if not is_significant and field in SIGNIFICANT_FIELDS:
            if field == ActivityField.STATUS:
                if _is_status_cancelled(change.new):
                    is_significant = True
            else:
                is_significant = True

    return ChangeClassification(is_significant=is_significant, drl_relevant=drl_relevant)
