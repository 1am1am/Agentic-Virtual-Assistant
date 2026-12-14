"""Computed confidence level (pure).

Owner: M2 | Layer: L2
Private to this module: other modules must not import it (the public entry will be
`service.compute_confidence(NormalizedActivity)` in T2.5, built on `confidence_level`).
Module doc: docs/modules/M02_AI_Extraction.md §7 step 4.9; spec §6.6.3.

Spec §6.6.3, importance-based (2026-12-14):
- low: critical missing/conflicting signals — no title, neither start date nor registration
  deadline, contradictory values on core fields (title, start, end, sessions, status, or the
  whole activity), or critical warnings (`DATE_UNPARSEABLE`, `EXCERPT_NOT_FOUND`,
  `POINTS_OVER_CATEGORY_MAX`, `POINTS_INVALID`);
- medium: has title and at least a start date or registration deadline with no critical issue,
  but misses secondary details (missing start time, missing location, missing format, inferred
  year, registration-deadline-only posts, or non-critical warnings like `CAMPUS_UNMAPPED`);
- high: known start date, zero secondary gaps, and no counted warning.
"Counted" warnings are quality problems; bookkeeping warnings (year inferred is already a gap,
dropped tags, truncated text, unmapped faculty, too many activities) are not counted.
A contradiction about a detail (organizer, location, registration link or deadline, attendance,
ĐRL claim, ...) stays medium rather than dropping the activity to low.
"""

from dataclasses import dataclass

from app.contracts.common import FieldWarning
from app.contracts.enums import ActivityField, ActivityFormat, ConfidenceLevel, WarningCode

NOT_COUNTED: frozenset[WarningCode] = frozenset(
    {
        WarningCode.YEAR_INFERRED,
        WarningCode.TAG_DROPPED,
        WarningCode.TEXT_TRUNCATED,
        WarningCode.FACULTY_UNMAPPED,
        WarningCode.TOO_MANY_ACTIVITIES,
    }
)

CRITICAL_WARNINGS: frozenset[WarningCode] = frozenset(
    {
        WarningCode.DATE_UNPARSEABLE,
        WarningCode.EXCERPT_NOT_FOUND,
        WarningCode.POINTS_OVER_CATEGORY_MAX,
        WarningCode.POINTS_INVALID,
    }
)


# A contradiction on these fields (or on the whole activity, field None) makes the activity low.
CORE_FIELDS: frozenset[ActivityField | None] = frozenset(
    {
        None,
        ActivityField.TITLE,
        ActivityField.START,
        ActivityField.END,
        ActivityField.SESSIONS,
        ActivityField.STATUS,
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
    has_registration_deadline: bool = False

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
    >>> confidence_level(replace(full, start_date_known=False, start_has_time=False, has_registration_deadline=True), []).value
    'medium'
    """
    counted = [w for w in warnings if w.code not in NOT_COUNTED]
    contradictory = any(
        w.code == WarningCode.CONTRADICTORY_VALUES and w.field in CORE_FIELDS for w in warnings
    )
    has_critical_warning = any(w.code in CRITICAL_WARNINGS for w in warnings)
    missing_gaps = gaps(facts)
    if (
        not facts.has_title
        or (not facts.start_date_known and not facts.has_registration_deadline)
        or contradictory
        or has_critical_warning
    ):
        return ConfidenceLevel.LOW
    if facts.start_date_known and missing_gaps == 0 and not counted:
        return ConfidenceLevel.HIGH
    return ConfidenceLevel.MEDIUM
