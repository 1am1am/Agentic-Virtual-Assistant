"""Date/time parsing, XXXX year inference and session/range normalization (pure).

Owner: M2 | Layer: L2
Private to this module: other modules must not import it (the public entry is
`service.parse_local_datetime`).
Module doc: docs/modules/M02_AI_Extraction.md §7 steps 4.2-4.5; spec §6.6.3; ADR-08.

Rules:
- The LLM writes local Vietnam times as "YYYY-MM-DD", "YYYY-MM-DDTHH:MM", or with "XXXX" for a
  year the announcement does not state.
- A missing year is inferred among {ref-1, ref, ref+1}: the date closest to the reference date
  among those on or after (reference date - 30 days).
- Every datetime returned is timezone-aware UTC (IO-31). Date-only start -> 00:00 local,
  date-only end or deadline -> 23:59 local (IO-33).
"""

import re
from calendar import month_abbr, month_name
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.contracts.common import FieldWarning
from app.contracts.enums import ActivityField, WarningCode
from app.modules.extraction.messages import warning

# TODO(T1.4): use app.core.timeutil.LOCAL_TZ once M1 implements timeutil (still a skeleton).
LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

PAST_TOLERANCE_DAYS = 30
END_OF_DAY = time(23, 59)

_LOCAL_DT = re.compile(
    r"^(?P<year>\d{4}|XXXX)-(?P<month>\d{2})-(?P<day>\d{2})"
    r"(?:T(?P<hour>\d{2}):(?P<minute>\d{2})(?::\d{2})?)?$"
)


@dataclass(frozen=True)
class ParsedTime:
    """One parsed value: UTC datetime, whether a clock time was given, whether the year was inferred."""

    at: datetime
    has_time: bool
    year_inferred: bool


@dataclass(frozen=True)
class SessionTimes:
    """Normalized times of one session, in the same order as the LLM sessions."""

    start_at: datetime | None
    start_has_time: bool
    end_at: datetime | None


@dataclass(frozen=True)
class RawSessionTimes:
    """Start and end strings of one LLM session."""

    start: str | None
    end: str | None


@dataclass(frozen=True)
class NormalizedTimes:
    """Result of `normalize_times`: every time field of one activity plus its warnings."""

    start_at: datetime | None
    start_has_time: bool
    end_at: datetime | None
    sessions: list[SessionTimes]
    registration_deadline: datetime | None
    year_inferred: bool
    inferred_fields: list[ActivityField] = field(default_factory=list)
    warnings: list[FieldWarning] = field(default_factory=list)


def infer_year(month: int, day: int, reference_date: date) -> int | None:
    """Year for a day/month written without a year, or None if the day/month never exists.

    >>> infer_year(11, 21, date(2026, 11, 12))
    2026
    >>> infer_year(1, 5, date(2026, 12, 28))       # New Year: early January belongs to next year
    2027
    >>> infer_year(10, 20, date(2026, 11, 12))     # 23 days ago: a recap of a past event
    2026
    >>> infer_year(10, 1, date(2026, 11, 12))      # more than 30 days ago: next year
    2027
    >>> infer_year(2, 30, date(2026, 11, 12)) is None
    True
    """
    earliest = reference_date - timedelta(days=PAST_TOLERANCE_DAYS)
    candidates = []
    for year in (reference_date.year - 1, reference_date.year, reference_date.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= earliest:
            candidates.append(candidate)
    if not candidates:
        return None
    return min(candidates, key=lambda d: abs((d - reference_date).days)).year


def parse_value(
    value: str | None, reference_date: date, *, end_of_day: bool = False
) -> ParsedTime | None:
    """Parse one LLM local date/time string; None if empty or invalid.

    `end_of_day=True` puts a date-only value at 23:59 local (for ends and deadlines).

    >>> p = parse_value("XXXX-11-21T07:30", date(2026, 11, 12))
    >>> p.at.isoformat(), p.has_time, p.year_inferred
    ('2026-11-21T00:30:00+00:00', True, True)
    >>> parse_value("2026-11-21", date(2026, 11, 12)).at.isoformat()   # 00:00 local
    '2026-11-20T17:00:00+00:00'
    >>> parse_value("2026-13-01", date(2026, 11, 12)) is None
    True
    """
    if value is None or not value.strip():
        return None
    match = _LOCAL_DT.match(value.strip())
    if match is None:
        return None
    month, day = int(match["month"]), int(match["day"])
    inferred = match["year"] == "XXXX"
    year = infer_year(month, day, reference_date) if inferred else int(match["year"])
    if year is None:
        return None
    has_time = match["hour"] is not None
    try:
        day_value = date(year, month, day)
        clock = time(int(match["hour"]), int(match["minute"])) if has_time else None
    except ValueError:
        return None
    if clock is None:
        clock = END_OF_DAY if end_of_day else time(0, 0)
    local = datetime.combine(day_value, clock, tzinfo=LOCAL_TZ)
    return ParsedTime(at=local.astimezone(UTC), has_time=has_time, year_inferred=inferred)


def parse_local_datetime(value: str, reference_date: date) -> tuple[datetime | None, bool, bool]:
    """Contract shape of `parse_value` (docs/03 §4.3): (UTC datetime, has_time, year_inferred).

    >>> parse_local_datetime("XXXX-11-21", date(2026, 11, 12))[1:]
    (False, True)
    >>> parse_local_datetime("sáng thứ 7", date(2026, 11, 12))
    (None, False, False)
    """
    parsed = parse_value(value, reference_date)
    if parsed is None:
        return None, False, False
    return parsed.at, parsed.has_time, parsed.year_inferred


def local_date(at: datetime) -> date:
    """Calendar date in Vietnam of a UTC datetime."""
    return at.astimezone(LOCAL_TZ).date()


def source_has_date(value: ParsedTime, source: str) -> bool:
    """Check a parsed local date against numeric, Vietnamese or English date notation."""
    day = local_date(value.at)
    d, m, y = f"0?{day.day}", f"0?{day.month}", str(day.year)
    # An unqualified date can inherit the year from context; a conflicting year cannot.
    year = rf"(?:[/.-]\s*{y}|(?!\s*[/.-]\s*\d{{2,4}}\b))"
    named_month = rf"(?:{month_name[day.month]}|{month_abbr[day.month]}\.?)"
    forms = (
        rf"{y}-{m}-{d}",
        rf"{d}\s*[/.-]\s*{m}\s*{year}",
        rf"{d}\s+tháng\s+{m}(?:\s+năm\s+{y}|(?!\s+năm\s+\d{{4}}))",
        rf"{named_month}\s+{d}(?:st|nd|rd|th)?(?:,?\s+{y}|(?!,?\s+\d{{4}}))",
        rf"{d}(?:st|nd|rd|th)?\s+{named_month}(?:,?\s+{y}|(?!,?\s+\d{{4}}))",
    )
    return (
        re.search(rf"(?<![\w/])(?:{'|'.join(forms)})(?![\w/])", source, re.IGNORECASE) is not None
    )


def _fix_order(
    start: ParsedTime | None,
    end: ParsedTime | None,
    field_name: ActivityField,
    warnings: list[FieldWarning],
) -> tuple[ParsedTime | None, ParsedTime | None]:
    """Spec §6.6.3: end < start -> swap if both are on the same local day, else drop the end."""
    if start is None or end is None or end.at >= start.at:
        return start, end
    if local_date(start.at) == local_date(end.at):
        warnings.append(warning(field_name, WarningCode.END_SWAPPED))
        return end, start
    warnings.append(warning(field_name, WarningCode.END_DROPPED))
    return start, None


def _same_day_with_clock(overall: ParsedTime, session: ParsedTime) -> bool:
    """True when a date-only overall value can take the clock time of a session on the same day."""
    return (
        not overall.has_time
        and session.has_time
        and local_date(overall.at) == local_date(session.at)
    )


def normalize_times(
    overall_start: str | None,
    overall_end: str | None,
    sessions: list[RawSessionTimes],
    registration_deadline: str | None,
    reference_date: date,
) -> NormalizedTimes:
    """Normalize every time field of one LLM activity (M02 §7 steps 4.2-4.5).

    - Unparseable non-empty values become None with `date_unparseable`.
    - Each session and the overall range: end before start -> swap (same day) or drop the end.
    - Missing overall start/end are derived from the sessions; a date-only overall start/end takes
      the clock time of a session on the same day.
    - Sessions outside the overall range expand it, with `session_outside_range`. Each
      explicitly supplied bound that moves needs confirmation.
    - An overall end that coincides with the final session's start needs confirmation if there
      is no session end supporting that time.
    - A deadline after the start is kept, with `deadline_after_start`.
    - `year_inferred` / `inferred_fields` list the fields whose year was inferred, each with a
      `year_inferred` warning.

    >>> t = normalize_times("XXXX-11-21T07:30", "XXXX-11-21T11:00", [], "XXXX-11-19", date(2026, 11, 12))
    >>> t.year_inferred, [str(f) for f in t.inferred_fields]
    (True, ['start', 'end', 'registration_deadline'])
    >>> t.start_at.isoformat(), t.end_at.isoformat()
    ('2026-11-21T00:30:00+00:00', '2026-11-21T04:00:00+00:00')
    """
    warnings: list[FieldWarning] = []

    def parse(
        value: str | None, field_name: ActivityField, *, end_of_day: bool = False
    ) -> ParsedTime | None:
        parsed = parse_value(value, reference_date, end_of_day=end_of_day)
        if parsed is None and value is not None and value.strip():
            warnings.append(warning(field_name, WarningCode.DATE_UNPARSEABLE))
        return parsed

    start = parse(overall_start, ActivityField.START)
    end = parse(overall_end, ActivityField.END, end_of_day=True)
    deadline = parse(registration_deadline, ActivityField.REGISTRATION_DEADLINE, end_of_day=True)

    parsed_sessions: list[tuple[ParsedTime | None, ParsedTime | None]] = []
    for raw in sessions:
        s_start = parse(raw.start, ActivityField.SESSIONS)
        s_end = parse(raw.end, ActivityField.SESSIONS, end_of_day=True)
        parsed_sessions.append(_fix_order(s_start, s_end, ActivityField.SESSIONS, warnings))

    start, end = _fix_order(start, end, ActivityField.END, warnings)

    starts = [s for s, _ in parsed_sessions if s is not None]
    ends = [e for _, e in parsed_sessions if e is not None]
    first_start = min(starts, key=lambda p: p.at, default=None)
    last_end = max(ends, key=lambda p: p.at, default=None)
    latest = max(starts + ends, key=lambda p: p.at, default=None)
    outside = False

    if start is None:
        start = first_start
    elif first_start is not None:
        if first_start.at < start.at:
            warnings.append(warning(ActivityField.START, WarningCode.CONTRADICTORY_VALUES))
            outside, start = True, first_start
        elif _same_day_with_clock(start, first_start):
            start = first_start

    if end is None:
        end = last_end
    elif latest is not None and latest.at > end.at:
        warnings.append(warning(ActivityField.END, WarningCode.CONTRADICTORY_VALUES))
        outside, end = True, latest
    elif last_end is not None and _same_day_with_clock(end, last_end):
        end = last_end
    elif (
        len(starts) > 1
        and end.has_time
        and latest is not None
        and end.at == latest.at
        and (last_end is None or last_end.at < end.at)
    ):
        warnings.append(warning(ActivityField.END, WarningCode.CONTRADICTORY_VALUES))

    if outside:
        warnings.append(warning(ActivityField.SESSIONS, WarningCode.SESSION_OUTSIDE_RANGE))

    if deadline is not None and start is not None and deadline.at > start.at:
        warnings.append(
            warning(ActivityField.REGISTRATION_DEADLINE, WarningCode.DEADLINE_AFTER_START)
        )

    session_inferred = any(
        p is not None and p.year_inferred for pair in parsed_sessions for p in pair
    )
    inferred_fields = [
        name
        for name, inferred in (
            (ActivityField.START, start is not None and start.year_inferred),
            (ActivityField.END, end is not None and end.year_inferred),
            (ActivityField.SESSIONS, session_inferred),
            (ActivityField.REGISTRATION_DEADLINE, deadline is not None and deadline.year_inferred),
        )
        if inferred
    ]
    warnings.extend(warning(f, WarningCode.YEAR_INFERRED) for f in inferred_fields)

    return NormalizedTimes(
        start_at=start.at if start else None,
        start_has_time=start.has_time if start else False,
        end_at=end.at if end else None,
        sessions=[
            SessionTimes(
                start_at=s.at if s else None,
                start_has_time=s.has_time if s else False,
                end_at=e.at if e else None,
            )
            for s, e in parsed_sessions
        ],
        registration_deadline=deadline.at if deadline else None,
        year_inferred=bool(inferred_fields),
        inferred_fields=inferred_fields,
        warnings=warnings,
    )
