"""Reminder rules: defaults, fixed-time rules, all-day handling, storage and labels (Plan 7 F1)."""

from __future__ import annotations

from datetime import time

import pytest

from app.modules.calendar import reminder_rules as rr
from app.modules.calendar.reminder_rules import DEFAULT_RULES, ReminderRule
from tests.unit.calendar.conftest import vn


def before(minutes: int) -> ReminderRule:
    return ReminderRule("before", minutes=minutes)


def at(days: int, hour: int, minute: int = 0) -> ReminderRule:
    return ReminderRule("at", days_before=days, at_time=time(hour, minute))


def timed(rules: list[ReminderRule], hour: int = 8, minute: int = 0) -> list[int]:
    return rr.to_override_minutes(rules, start_local=vn(2026, 12, 12, hour, minute), all_day=False)


def all_day(rules: list[ReminderRule]) -> list[int]:
    return rr.to_override_minutes(rules, start_local=vn(2026, 12, 12), all_day=True)


def test_defaults_for_a_timed_event_at_eight() -> None:
    assert timed(list(DEFAULT_RULES)) == [10080, 1440, 90, 60]


def test_before_rule_is_taken_as_is() -> None:
    assert timed([before(30)]) == [30]


def test_fixed_time_same_day() -> None:
    assert timed([at(0, 6, 30)], hour=9) == [150]


def test_fixed_time_evening_before() -> None:
    assert timed([at(1, 20)], hour=8) == [720]  # 20:00 -> 08:00 is 12 h


def test_fixed_time_after_the_start_is_dropped() -> None:
    assert timed([at(0, 6, 30), before(60)], hour=6) == [60]  # 06:30 is after a 06:00 start


def test_more_than_four_weeks_is_dropped() -> None:
    assert timed([before(40321), before(40320)]) == [40320]


def test_duplicates_are_merged_and_sorted_furthest_first() -> None:
    assert timed([before(60), at(0, 7), before(60), before(1440)]) == [1440, 60]


def test_only_five_are_kept() -> None:
    rules = [before(m) for m in (10, 20, 30, 40, 50, 60)]
    assert timed(rules) == [60, 50, 40, 30, 20]


def test_timed_with_nothing_left_is_empty() -> None:
    assert timed([at(0, 9)]) == []


def test_all_day_before_a_week_and_a_day_default() -> None:
    assert all_day(list(DEFAULT_RULES)) == [9540, 900]


def test_all_day_short_before_rule_is_dropped_then_falls_back() -> None:
    assert all_day([before(60)]) == [900]


def test_all_day_fixed_time_needs_a_previous_day() -> None:
    assert all_day([at(1, 20)]) == [240]  # 20:00 the day before is 4 h before 00:00
    assert all_day([at(0, 6), before(2880)]) == [2340]


def test_dump_default_is_none_and_custom_round_trips() -> None:
    assert rr.dump_rules(list(DEFAULT_RULES)) is None
    custom = [before(10080), at(1, 20, 15), at(0, 6, 30)]
    stored = rr.dump_rules(custom)
    assert stored == [
        {"kind": "before", "minutes": 10080},
        {"kind": "at", "days_before": 1, "time": "20:15"},
        {"kind": "at", "days_before": 0, "time": "06:30"},
    ]
    assert list(rr.load_rules(stored)) == custom


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        "x",
        [{"kind": "zzz"}],
        [{"kind": "before"}],
        [{"kind": "before", "minutes": -1}],
        [{"kind": "at", "days_before": 1, "time": "25:99"}],
        [{"kind": "before", "minutes": True}],
    ],
)
def test_unreadable_rules_fall_back_to_defaults(raw: object) -> None:
    assert rr.load_rules(raw) == DEFAULT_RULES


def test_describe_vi() -> None:
    assert rr.describe_vi(before(10080)) == "1 tuần trước"
    assert rr.describe_vi(before(1440)) == "1 ngày trước"
    assert rr.describe_vi(before(60)) == "1 giờ trước"
    assert rr.describe_vi(before(90)) == "90 phút trước"
    assert rr.describe_vi(before(0)) == "Lúc bắt đầu"
    assert rr.describe_vi(at(0, 6, 30)) == "06:30 cùng ngày"
    assert rr.describe_vi(at(1, 20)) == "20:00 hôm trước"
    assert rr.describe_vi(at(3, 8)) == "08:00, 3 ngày trước"
