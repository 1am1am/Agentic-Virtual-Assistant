"""Unit tests for date parsing, year inference and time normalization (T2.3).

Owner: M2 | Layer: test
Cases: docs/modules/M02_AI_Extraction.md §7-§9, spec §6.6.3 and §6.8.3 (EXT-04/05).
"""

import doctest
from datetime import UTC, date, datetime

import pytest

from app.contracts.enums import ActivityField, WarningCode
from app.modules.extraction import dates, messages, service
from app.modules.extraction.dates import RawSessionTimes, normalize_times, parse_value

REF = date(2026, 11, 12)


def utc(text: str) -> datetime:
    """Shorthand: '2026-11-21 00:30' -> aware UTC datetime."""
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def codes(result: dates.NormalizedTimes) -> list[tuple[ActivityField | None, WarningCode]]:
    return [(w.field, w.code) for w in result.warnings]


@pytest.mark.parametrize("module", [dates, messages, service])
def test_docstring_examples(module) -> None:
    failures, _ = doctest.testmod(module)
    assert failures == 0


# --- year inference -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "month", "day", "expected"),
    [
        (date(2026, 11, 12), 11, 21, 2026),  # spec EXT-04/05: "Thứ Bảy, 21/11"
        (date(2026, 12, 28), 1, 5, 2027),  # M02 §9 New Year case
        (date(2026, 11, 12), 10, 13, 2026),  # exactly 30 days before: still this year
        (date(2026, 11, 12), 10, 12, 2027),  # 31 days before: next year
        (date(2027, 1, 10), 12, 20, 2026),  # recap of an event late last year
        (date(2026, 11, 12), 2, 29, None),  # no leap year among 2025-2027: unparseable, user asked
        (date(2026, 11, 12), 4, 31, None),  # never exists
    ],
)
def test_infer_year(ref: date, month: int, day: int, expected: int | None) -> None:
    assert dates.infer_year(month, day, ref) == expected


# --- parse_local_datetime ----------------------------------------------------------------------


def test_spec_example_thu_bay_21_11() -> None:
    at, has_time, inferred = service.parse_local_datetime("XXXX-11-21", REF)
    assert at == utc("2026-11-20 17:00")  # 00:00 in Vietnam
    assert (has_time, inferred) == (False, True)


def test_explicit_year_and_time() -> None:
    assert service.parse_local_datetime("2026-11-21T07:30", REF) == (
        utc("2026-11-21 00:30"),
        True,
        False,
    )


def test_seconds_are_accepted() -> None:
    assert service.parse_local_datetime("2026-11-21T07:30:00", REF)[0] == utc("2026-11-21 00:30")


def test_result_is_timezone_aware_utc() -> None:
    at, _, _ = service.parse_local_datetime("2026-11-21T19:00", REF)
    assert at is not None and at.utcoffset().total_seconds() == 0


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "sáng thứ 7",
        "21/11/2026",
        "2026-11-21 07:30",
        "2026-13-01",
        "2026-11-31",
        "2026-11-21T24:00",
        "2026-11-21T07:60",
        "XXXX-02-30",
    ],
)
def test_invalid_values_give_none(value: str) -> None:
    assert service.parse_local_datetime(value, REF) == (None, False, False)


def test_end_of_day_for_date_only_end() -> None:
    parsed = parse_value("2026-11-21", REF, end_of_day=True)
    assert parsed is not None and parsed.at == utc("2026-11-21 16:59")  # 23:59 in Vietnam
    assert parse_value("2026-11-21T11:00", REF, end_of_day=True).at == utc("2026-11-21 04:00")


# --- normalize_times ---------------------------------------------------------------------------


def test_simple_activity_with_written_year() -> None:
    t = normalize_times("2026-11-21T07:30", "2026-11-21T11:00", [], "2026-11-19", REF)
    assert (t.start_at, t.start_has_time, t.end_at) == (
        utc("2026-11-21 00:30"),
        True,
        utc("2026-11-21 04:00"),
    )
    assert t.registration_deadline == utc("2026-11-19 16:59")
    assert (t.year_inferred, t.inferred_fields, t.warnings) == (False, [], [])


def test_inferred_year_marks_each_field_and_warns() -> None:
    t = normalize_times("XXXX-11-21T07:30", "2026-11-21T11:00", [], "XXXX-11-19", REF)
    assert t.inferred_fields == [ActivityField.START, ActivityField.REGISTRATION_DEADLINE]
    assert codes(t) == [
        (ActivityField.START, WarningCode.YEAR_INFERRED),
        (ActivityField.REGISTRATION_DEADLINE, WarningCode.YEAR_INFERRED),
    ]


def test_date_only_start() -> None:
    t = normalize_times("2026-11-21", None, [], None, REF)
    assert (t.start_at, t.start_has_time, t.end_at) == (utc("2026-11-20 17:00"), False, None)


def test_unparseable_value_becomes_none_with_warning() -> None:
    t = normalize_times("sáng thứ 7", None, [], "tuần sau", REF)
    assert t.start_at is None and t.registration_deadline is None
    assert codes(t) == [
        (ActivityField.START, WarningCode.DATE_UNPARSEABLE),
        (ActivityField.REGISTRATION_DEADLINE, WarningCode.DATE_UNPARSEABLE),
    ]


def test_null_values_are_not_warnings() -> None:
    assert normalize_times(None, None, [], None, REF).warnings == []


def test_end_before_start_same_day_is_swapped() -> None:
    t = normalize_times("2026-11-21T11:00", "2026-11-21T07:30", [], None, REF)
    assert (t.start_at, t.end_at) == (utc("2026-11-21 00:30"), utc("2026-11-21 04:00"))
    assert codes(t) == [(ActivityField.END, WarningCode.END_SWAPPED)]


def test_end_before_start_other_day_is_dropped() -> None:
    t = normalize_times("2026-11-21T07:30", "2026-11-20T11:00", [], None, REF)
    assert (t.start_at, t.end_at) == (utc("2026-11-21 00:30"), None)
    assert codes(t) == [(ActivityField.END, WarningCode.END_DROPPED)]


def test_two_sessions_derive_the_overall_range() -> None:
    # "8h–11h30, 21 và 22/11" (M02 §8)
    sessions = [
        RawSessionTimes("XXXX-11-21T08:00", "XXXX-11-21T11:30"),
        RawSessionTimes("XXXX-11-22T08:00", "XXXX-11-22T11:30"),
    ]
    t = normalize_times(None, None, sessions, None, REF)
    assert (t.start_at, t.start_has_time, t.end_at) == (
        utc("2026-11-21 01:00"),
        True,
        utc("2026-11-22 04:30"),
    )
    assert [s.start_at for s in t.sessions] == [utc("2026-11-21 01:00"), utc("2026-11-22 01:00")]
    assert ActivityField.SESSIONS in t.inferred_fields and ActivityField.START in t.inferred_fields
    assert WarningCode.SESSION_OUTSIDE_RANGE not in [c for _, c in codes(t)]


def test_date_only_overall_takes_session_clock_times() -> None:
    sessions = [
        RawSessionTimes("2026-11-25T08:00", "2026-11-25T11:00"),
        RawSessionTimes("2026-11-27T13:00", "2026-11-27T17:00"),
    ]
    t = normalize_times("2026-11-25", "2026-11-27", sessions, None, REF)
    assert (t.start_at, t.start_has_time, t.end_at) == (
        utc("2026-11-25 01:00"),
        True,
        utc("2026-11-27 10:00"),
    )
    assert t.warnings == []


def test_session_outside_range_expands_it_and_flags_changed_bounds() -> None:
    sessions = [
        RawSessionTimes("2026-11-20T08:00", "2026-11-20T11:00"),
        RawSessionTimes("2026-11-28T08:00", None),
    ]
    t = normalize_times("2026-11-21T08:00", "2026-11-22T17:00", sessions, None, REF)
    assert (t.start_at, t.end_at) == (utc("2026-11-20 01:00"), utc("2026-11-28 01:00"))
    assert codes(t) == [
        (ActivityField.START, WarningCode.CONTRADICTORY_VALUES),
        (ActivityField.END, WarningCode.CONTRADICTORY_VALUES),
        (ActivityField.SESSIONS, WarningCode.SESSION_OUTSIDE_RANGE),
    ]


def test_session_end_before_start_is_fixed_per_session() -> None:
    t = normalize_times(
        None, None, [RawSessionTimes("2026-11-21T11:00", "2026-11-21T08:00")], None, REF
    )
    assert (t.sessions[0].start_at, t.sessions[0].end_at) == (
        utc("2026-11-21 01:00"),
        utc("2026-11-21 04:00"),
    )
    assert codes(t) == [(ActivityField.SESSIONS, WarningCode.END_SWAPPED)]


def test_session_without_any_time_is_kept_empty() -> None:
    t = normalize_times("2026-11-21T08:00", None, [RawSessionTimes(None, None)], None, REF)
    assert t.sessions == [dates.SessionTimes(start_at=None, start_has_time=False, end_at=None)]
    assert t.start_at == utc("2026-11-21 01:00") and t.end_at is None


def test_deadline_after_start_is_kept_with_warning() -> None:
    t = normalize_times("2026-11-21T08:00", None, [], "2026-11-22", REF)
    assert t.registration_deadline == utc("2026-11-22 16:59")
    assert codes(t) == [(ActivityField.REGISTRATION_DEADLINE, WarningCode.DEADLINE_AFTER_START)]


def test_new_year_range() -> None:
    t = normalize_times("XXXX-12-30", "XXXX-01-02", [], None, date(2026, 12, 20))
    assert (t.start_at, t.end_at) == (utc("2026-12-29 17:00"), utc("2027-01-02 16:59"))
    assert [c for _, c in codes(t)] == [WarningCode.YEAR_INFERRED, WarningCode.YEAR_INFERRED]
