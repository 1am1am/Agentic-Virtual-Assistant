"""Pure schedule helpers: weekly expansion (PRO-04), slot validation, timetable fallback parser."""

from datetime import UTC, date, datetime, time

import pytest

from app.contracts.enums import BusySlotKind, IntervalKind
from app.contracts.profile import BusySlotCreate
from app.core.errors import ValidationError
from app.modules.profile import schedule, timetable
from tests.m8_support import vn

TERM = (date(2026, 9, 1), date(2027, 1, 15))
NOW = vn(2026, 11, 18, 9)  # "now" handed to the pure validate_slot (it never reads the clock)


def validate(slot: BusySlotCreate, now: datetime = NOW) -> BusySlotCreate:
    return schedule.validate_slot(slot, now=now)


def test_weekly_expansion_one_interval_per_matching_day_in_utc() -> None:
    out = schedule.expand_weekly(
        0, time(7, 30), time(9, 30), "CTDL", *TERM, vn(2026, 11, 16), vn(2026, 11, 30)
    )
    assert [i.start for i in out] == [
        datetime(2026, 11, 16, 0, 30, tzinfo=UTC),
        datetime(2026, 11, 23, 0, 30, tzinfo=UTC),
    ]
    assert all(i.kind == IntervalKind.CLASS and i.label == "CTDL" for i in out)


def test_weekly_expansion_ignores_days_outside_term() -> None:
    out = schedule.expand_weekly(
        4, time(8), time(10), None, *TERM, vn(2027, 1, 10), vn(2027, 1, 31)
    )
    assert [i.start.astimezone(vn(2027, 1, 1).tzinfo).date() for i in out] == [date(2027, 1, 15)]


def test_overnight_weekly_slot_rejected() -> None:
    with pytest.raises(ValidationError) as err:
        validate(
            BusySlotCreate(
                kind=BusySlotKind.WEEKLY, weekday=2, start_time=time(22), end_time=time(1)
            )
        )
    assert "end_time" in (err.value.details or {})


def test_weekly_slot_requires_weekday() -> None:
    with pytest.raises(ValidationError):
        validate(BusySlotCreate(kind=BusySlotKind.WEEKLY, start_time=time(7), end_time=time(9)))


def test_one_off_slot_converted_to_utc_and_label_trimmed() -> None:
    clean = validate(
        BusySlotCreate(
            kind=BusySlotKind.ONE_OFF,
            start_at=vn(2026, 12, 1, 8),
            end_at=vn(2026, 12, 1, 10),
            label="  Thi  ",
        )
    )
    assert clean.start_at == datetime(2026, 12, 1, 1, tzinfo=UTC)
    assert clean.label == "Thi"


def test_one_off_end_before_start_rejected() -> None:
    with pytest.raises(ValidationError):
        validate(
            BusySlotCreate(
                kind=BusySlotKind.ONE_OFF, start_at=vn(2026, 12, 1, 10), end_at=vn(2026, 12, 1, 8)
            )
        )


def test_shapes_never_mix() -> None:
    with pytest.raises(ValidationError):
        validate(
            BusySlotCreate(
                kind=BusySlotKind.WEEKLY,
                weekday=1,
                start_time=time(7),
                end_time=time(9),
                start_at=vn(2026, 12, 1, 8),
            )
        )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Thứ 2  07:30-09:30  Cấu trúc dữ liệu", (0, time(7, 30), time(9, 30), "Cấu trúc dữ liệu")),
        ("T4, 13h00 – 16h30, Mạng máy tính", (2, time(13), time(16, 30), "Mạng máy tính")),
        ("Chủ nhật 8g - 11g Tiếng Anh", (6, time(8), time(11), "Tiếng Anh")),
        ("Thứ Bảy: 7:00 đến 9:00", (5, time(7), time(9), None)),
    ],
)
def test_timetable_fallback_parses_simple_lines(line: str, expected: tuple) -> None:
    slot = timetable.parse_line(line)
    assert slot is not None
    assert (slot.weekday, slot.start_time, slot.end_time, slot.label) == expected


def test_timetable_fallback_rejects_unrecognised_text_with_developing_message() -> None:
    with pytest.raises(ValidationError) as err:
        timetable.parse_text("Lịch học của em đây ạ")
    assert "đang phát triển" in err.value.message_vi


def test_timetable_parse_text_dedupes() -> None:
    slots = timetable.parse_text(
        "Thứ 2 7:30-9:30 CTDL\nThứ 2 7:30-9:30 CTDL\nThứ 3 13:00-15:00 OOP"
    )
    assert len(slots) == 2


def test_unknown_kind_is_rejected_with_the_right_message() -> None:
    slot = BusySlotCreate.model_construct(kind="monthly", label=None)  # bypasses enum validation
    with pytest.raises(ValidationError) as err:
        validate(slot)
    assert err.value.message_vi == "Loại lịch bận không hợp lệ."
    assert "kind" in (err.value.details or {})


def _one_off(start: datetime, end: datetime) -> BusySlotCreate:
    return BusySlotCreate(kind=BusySlotKind.ONE_OFF, start_at=start, end_at=end)


def test_one_off_slot_that_already_ended_is_rejected() -> None:
    with pytest.raises(ValidationError) as err:
        validate(_one_off(vn(2026, 11, 17, 8), vn(2026, 11, 17, 10)))  # yesterday
    assert err.value.message_vi == "Lịch bận này đã kết thúc."
    assert "end_at" in (err.value.details or {})
    with pytest.raises(ValidationError):
        validate(_one_off(vn(2020, 1, 1, 8), vn(2020, 1, 1, 10)))


def test_one_off_slot_ending_exactly_now_is_rejected_but_ongoing_and_future_are_kept() -> None:
    with pytest.raises(ValidationError):
        validate(_one_off(vn(2026, 11, 18, 8), NOW))  # end == now: already over (half-open)
    ongoing = validate(_one_off(vn(2026, 11, 18, 8), vn(2026, 11, 18, 10)))
    assert ongoing.end_at == datetime(2026, 11, 18, 3, tzinfo=UTC)
    assert validate(_one_off(vn(2026, 12, 1, 8), vn(2026, 12, 1, 10))).kind == BusySlotKind.ONE_OFF


def test_weekly_slots_are_not_affected_by_now() -> None:
    weekly = BusySlotCreate(
        kind=BusySlotKind.WEEKLY, weekday=0, start_time=time(7), end_time=time(9)
    )
    assert validate(weekly, now=vn(2030, 1, 1)).weekday == 0
