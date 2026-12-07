"""Regression coverage for locally grounded extraction candidates."""

import json
from pathlib import Path

from app.modules.extraction.candidates import build_candidates

_ROOT = Path(__file__).resolve().parents[3]


def _read(path: str) -> dict:
    return json.loads((_ROOT / path).read_text(encoding="utf-8"))


def test_postponement_extracts_both_original_and_replacement_range() -> None:
    cases = _read("tests/fixtures/llm/extraction/t2-7-inputs.json")["cases"]
    index = build_candidates(cases["postponed-with-date"])
    assert [(c.role, c.value, c.end_value) for c in index.for_kind("schedule")] == [
        ("original", "2026-11-21T08:00", "2026-11-21T11:00"),
        ("replacement", "2026-11-28T09:00", "2026-11-28T12:00"),
    ]


def test_one_clock_range_applies_to_an_explicit_schedule_date_list() -> None:
    index = build_candidates(_read("data/golden/items/G050.json")["text"])
    (anchor,) = index.for_kind("title")
    schedules = index.for_activity(anchor, "schedule")
    assert any(
        (c.value, c.end_value) == ("XXXX-08-08T17:30", "XXXX-08-17T19:30")
        for c in schedules
        if c.role == "event"
    )
    assert {c.value for c in schedules if c.role == "session"} == {
        "XXXX-08-08T17:30",
        "XXXX-08-10T17:30",
        "XXXX-08-15T17:30",
        "XXXX-08-17T17:30",
    }


def test_numbered_section_prefixes_are_excluded_from_schedule_dates() -> None:
    index = build_candidates(
        "Hội thảo Dữ liệu Mở\n"
        "2.1. Đối tượng: mọi sinh viên.\n"
        "2.2. Thời gian: Từ ngày 09/09/2025 đến hết ngày 18/09/2025.\n"
        "Lịch gặp mặt ngày 9.9.2025."
    )
    schedules = index.for_kind("schedule")
    assert [(c.value, c.end_value) for c in schedules] == [
        ("2025-09-09", "2025-09-18"),
        ("2025-09-09", None),
    ]


def test_labelled_morning_and_afternoon_sessions_inherit_the_activity_date() -> None:
    index = build_candidates(
        "Hội thảo Dữ liệu Mở\n"
        "Thời gian: ngày 06/12/2026\n"
        "- Buổi sáng (bắt đầu lúc 08g00): Nhóm thứ nhất\n"
        "- Buổi chiều (bắt đầu lúc 14g00): Nhóm thứ hai\n"
    )
    assert [(c.role, c.value, c.end_value) for c in index.for_kind("schedule")] == [
        ("event", "2026-12-06", None),
        ("session", "2026-12-06T08:00", None),
        ("session", "2026-12-06T14:00", None),
    ]


def test_moved_from_date_range_pairs_each_clock_with_its_own_date() -> None:
    source = "Hội thảo vật liệu mới được chuyển từ ngày 17/12/2026 lúc 08:00 sang ngày 21/12/2026 lúc 09:00."
    index = build_candidates(source)
    (anchor,) = index.for_kind("title")
    assert anchor.value == "Hội thảo vật liệu mới"
    assert [(c.role, c.value) for c in index.for_activity(anchor, "schedule")] == [
        ("original", "2026-12-17T08:00"),
        ("replacement", "2026-12-21T09:00"),
    ]


def test_notice_heading_and_body_share_the_original_schedule() -> None:
    source = (
        "Tạm hoãn Hội thảo Bảo mật\n"
        "Hội thảo Bảo mật dự kiến bắt đầu lúc 08g30 ngày 23/12/2026. "
        "Ngày mới sẽ công bố sau."
    )
    index = build_candidates(source)
    (anchor,) = index.for_kind("title")
    assert anchor.value == "Hội thảo Bảo mật"
    assert [(c.role, c.value) for c in index.for_activity(anchor, "schedule")] == [
        ("original", "2026-12-23T08:30")
    ]
