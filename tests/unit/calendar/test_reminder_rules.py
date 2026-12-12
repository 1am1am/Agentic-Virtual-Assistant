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


def test_timed_with_nothing_left_uses_the_defaults() -> None:
    assert timed([at(0, 9)]) == [10080, 1440, 90, 60]


def test_all_day_before_a_week_and_a_day_default() -> None:
    assert all_day(list(DEFAULT_RULES)) == [9540, 900]


def test_all_day_short_before_rule_is_dropped_then_uses_the_defaults() -> None:
    assert all_day([before(60)]) == [9540, 900]


def test_all_day_fixed_time_needs_a_previous_day() -> None:
    assert all_day([at(1, 20)]) == [240]  # 20:00 the day before is 4 h before 00:00
    assert all_day([at(0, 6), before(2880)]) == [2340]


def resolve(rules: list[ReminderRule], hour: int = 8, minute: int = 0, *, day: bool = False):
    return rr.resolve_override_minutes(
        rules, start_local=vn(2026, 12, 12, hour, minute), all_day=day
    )


def test_reminder_at_the_start_is_kept() -> None:
    assert resolve([at(0, 8)]) == ([0], False)
    assert resolve([before(0), before(60)]) == ([60, 0], False)


def test_reminder_after_the_start_is_dropped_for_that_event_only() -> None:
    rules = [before(10080), before(1440), at(0, 9, 30), before(60)]
    assert resolve(rules, 8) == ([10080, 1440, 60], False)
    assert resolve(rules, 14) == ([10080, 1440, 270, 60], False)


def test_all_dropped_uses_the_defaults() -> None:
    assert resolve([at(0, 9), at(0, 10)]) == ([10080, 1440, 90, 60], True)
    assert resolve([at(0, 9)], 7, 30) == ([10080, 1440, 60], True)


def test_default_rules_are_never_reported_as_fallback() -> None:
    assert resolve(list(DEFAULT_RULES)) == ([10080, 1440, 90, 60], False)


def test_all_day_with_only_same_day_rules_uses_the_defaults() -> None:
    assert resolve([before(60)], day=True) == ([9540, 900], True)
    assert resolve([at(0, 7)], day=True) == ([9540, 900], True)
    assert resolve([at(1, 20), at(0, 7)], day=True) == ([240], False)


def test_one_rule_left_is_not_a_fallback() -> None:
    assert resolve([at(0, 9), before(240)]) == ([240], False)


def test_default_labels() -> None:
    assert rr.default_labels(start_local=vn(2026, 12, 12, 8), all_day=False) == [
        "1 tuần trước",
        "1 ngày trước",
        "06:30 cùng ngày",
        "1 giờ trước",
    ]
    assert rr.default_labels(start_local=vn(2026, 12, 12, 7, 30), all_day=False) == [
        "1 tuần trước",
        "1 ngày trước",
        "1 giờ trước",
    ]
    assert rr.default_labels(start_local=vn(2026, 12, 12), all_day=True) == [
        "09:00, 7 ngày trước",
        "09:00 hôm trước",
    ]


def test_rule_set_shapes() -> None:
    assert rr.all_same_day_fixed([at(0, 9), at(0, 10)])
    assert not rr.all_same_day_fixed([at(0, 9), before(60)])
    assert not rr.all_same_day_fixed([at(1, 9)])
    assert rr.all_within_event_day([at(0, 9), before(60)])
    assert not rr.all_within_event_day([at(0, 9), before(1440)])
    assert not rr.all_within_event_day([at(1, 20)])
    assert not rr.all_within_event_day([])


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


# ---- settings form (Plan 7 F3) -------------------------------------------------------------


def _form(rows: list[tuple[str, str, str, str, str]]):
    cols = list(zip(*rows, strict=True)) if rows else [(), (), (), (), ()]
    return rr.parse_form(*[list(c) for c in cols])


def test_parse_form_reads_before_and_at_rows_and_skips_unused_ones() -> None:
    rules = _form(
        [
            ("before", "2", "day", "", ""),
            ("at", "", "hour", "1", "20:00"),
            ("", "", "hour", "0", "08:00"),
        ]
    )
    assert rules == (
        ReminderRule("before", minutes=2880),
        ReminderRule("at", days_before=1, at_time=time(20, 0)),
    )


def test_parse_form_rejects_more_than_four_weeks_bad_time_empty_and_duplicates() -> None:
    with pytest.raises(rr.ReminderRuleError) as far:
        _form([("before", "5", "week", "", "")])
    assert far.value.field_errors == {0: "Xa nhất 4 tuần trước hoạt động."}
    with pytest.raises(rr.ReminderRuleError) as bad:
        _form([("at", "", "hour", "1", "25:99")])
    assert bad.value.field_errors == {0: "Giờ không hợp lệ."}
    with pytest.raises(rr.ReminderRuleError) as empty:
        _form([("", "", "hour", "0", "08:00")])
    assert 0 in empty.value.field_errors
    with pytest.raises(rr.ReminderRuleError) as dup:
        _form([("before", "1", "day", "", ""), ("before", "24", "hour", "", "")])
    assert dup.value.field_errors == {1: "Mốc này trùng với mốc phía trên."}


def test_to_form_rows_always_has_five_rows_and_uses_the_largest_unit() -> None:
    rows = rr.to_form_rows(DEFAULT_RULES)
    assert len(rows) == 5
    assert (rows[0]["amount"], rows[0]["unit"]) == ("1", "week")
    assert (rows[1]["amount"], rows[1]["unit"]) == ("1", "day")
    assert (rows[2]["kind"], rows[2]["at_time"]) == ("at", "06:30")
    assert (rows[3]["amount"], rows[3]["unit"]) == ("1", "hour")
    assert rows[4]["kind"] == ""
