"""Computed confidence level (pure).

Owner: M2 | Layer: L2
Private to this module: other modules must not import it (the public entry will be
`service.compute_confidence(NormalizedActivity)` in T2.5, built on `confidence_level`).
Module doc: docs/modules/M02_AI_Extraction.md §7 step 4.9; spec §6.6.3.

Spec §6.6.3, made precise:
- low: no title, no start date, contradictory values, two or more counted warnings, or two or more
  of the "medium" gaps below;
- medium: exactly one gap: start time missing, location missing (when the activity is not
  online-only), format missing, or year inferred;
- high: none of the above and no counted warning.
"Counted" warnings are quality problems; bookkeeping warnings (year inferred is already a gap,
dropped tags, truncated text, unmapped faculty, too many activities) are not counted.
"""

from dataclasses import dataclass

from app.modules.extraction._pending_contracts import (
    ActivityFormat,
    ConfidenceLevel,
    FieldWarning,
    WarningCode,
)

NOT_COUNTED: frozenset[WarningCode] = frozenset(
    {
        WarningCode.YEAR_INFERRED,
        WarningCode.TAG_DROPPED,
        WarningCode.TEXT_TRUNCATED,
        WarningCode.FACULTY_UNMAPPED,
        WarningCode.TOO_MANY_ACTIVITIES,
    }
)


@dataclass(frozen=True)
class ActivityFacts:
    """What is known about one normalized activity, as needed for confidence and uncertainty."""

    has_title: bool
    start_date_known: bool
    start_has_time: bool
    format: ActivityFormat | None
    location_known: bool
    year_inferred: bool

    @property
    def location_needed(self) -> bool:
        """A venue is expected unless the activity is online-only (M02 §4 table)."""
        return self.format != ActivityFormat.ONLINE


def gaps(facts: ActivityFacts) -> int:
    """Number of "medium" gaps: start time, location, format, inferred year."""
    return sum(
        [
            facts.start_date_known and not facts.start_has_time,
            facts.location_needed and not facts.location_known,
            facts.format is None,
            facts.year_inferred,
        ]
    )


def confidence_level(facts: ActivityFacts, warnings: list[FieldWarning]) -> ConfidenceLevel:
    """Confidence computed by Python from observable signals (spec I-19, §6.6.3).

    >>> full = ActivityFacts(True, True, True, ActivityFormat.OFFLINE, True, False)
    >>> confidence_level(full, []).value
    'high'
    >>> from dataclasses import replace
    >>> confidence_level(replace(full, year_inferred=True), []).value
    'medium'
    >>> confidence_level(replace(full, start_date_known=False, start_has_time=False), []).value
    'low'
    """
    counted = [w for w in warnings if w.code not in NOT_COUNTED]
    contradictory = any(w.code == WarningCode.CONTRADICTORY_VALUES for w in warnings)
    missing_gaps = gaps(facts)
    if not facts.has_title or not facts.start_date_known or contradictory:
        return ConfidenceLevel.LOW
    if len(counted) >= 2 or missing_gaps >= 2:
        return ConfidenceLevel.LOW
    if missing_gaps == 0 and not counted:
        return ConfidenceLevel.HIGH
    return ConfidenceLevel.MEDIUM
