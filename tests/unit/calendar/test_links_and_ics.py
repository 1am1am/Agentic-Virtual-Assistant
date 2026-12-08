"""Pure unit tests for google_calendar_link and build_ics (T7.7)."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

from icalendar import Calendar

from app.contracts.enums import ActivityStatus
from app.modules.calendar.ics import build_ics
from app.modules.calendar.links import (
    MISSING_END_NOTE_VI,
    google_calendar_day_link,
    google_calendar_link,
)
from tests.unit.calendar.conftest import make_activity, make_session, vn


def test_google_calendar_link_uses_utc_and_includes_activity_url() -> None:
    act = make_activity(
        title="Ngày hội Hiến máu",
        start_at=vn(2026, 11, 21, 7, 30),
        start_has_time=True,
        end_at=vn(2026, 11, 21, 11, 0),
        location_text="Sảnh nhà I, cơ sở Nguyễn Văn Cừ",
    )
    url = google_calendar_link(act, None, f"http://localhost:8000/activities/{act.id}")
    assert url is not None
    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "calendar.google.com"
    qs = parse_qs(parsed.query)
    assert qs["action"] == ["TEMPLATE"]
    assert qs["text"] == ["Ngày hội Hiến máu"]
    assert qs["dates"] == ["20261121T003000Z/20261121T040000Z"]
    assert qs["location"] == ["Sảnh nhà I, cơ sở Nguyễn Văn Cừ"]
    assert f"http://localhost:8000/activities/{act.id}" in qs["details"][0]
    assert MISSING_END_NOTE_VI not in qs["details"][0]


def test_google_calendar_link_end_fallback_adds_two_hours_and_note() -> None:
    sess = make_session(
        vn(2026, 11, 25, 14, 0), None, label="Buổi chiều", location_text="Phòng C32"
    )
    act = make_activity(title="Workshop Git", sessions=[sess])
    url = google_calendar_link(act, sess, "http://localhost:8000/activities/1")
    assert url is not None
    qs = parse_qs(urlparse(url).query)
    assert qs["text"] == ["Workshop Git — Buổi chiều"]
    assert qs["dates"] == ["20261125T070000Z/20261125T090000Z"]
    assert qs["location"] == ["Phòng C32"]
    assert MISSING_END_NOTE_VI in qs["details"][0]


def test_google_calendar_link_returns_none_when_time_unknown() -> None:
    no_start = make_activity(start_at=None, start_has_time=False)
    date_only = make_activity(start_at=vn(2026, 11, 25, 0, 0), start_has_time=False)
    sess_no_time = make_session(vn(2026, 11, 25, 0, 0), has_time=False)
    assert google_calendar_link(no_start, None, "http://localhost:8000/a") is None
    assert google_calendar_link(date_only, None, "http://localhost:8000/a") is None
    assert google_calendar_link(no_start, sess_no_time, "http://localhost:8000/a") is None


def test_google_calendar_day_link_preserves_a_local_date_range() -> None:
    activity = make_activity(
        start_at=vn(2026, 12, 31, 0, 0).astimezone(UTC),
        end_at=vn(2027, 1, 1, 0, 0).astimezone(UTC),
        start_has_time=False,
    )
    url = google_calendar_day_link(activity, None, "https://campusquest.example/activities/a")
    assert url is not None
    params = parse_qs(urlparse(url).query)
    assert params["dates"] == ["20261231/20270102"]
    assert MISSING_END_NOTE_VI not in params["details"][0]

    postponed = activity.model_copy(update={"schedule_postponed": True})
    cancelled = activity.model_copy(update={"status": ActivityStatus.CANCELLED})
    assert google_calendar_day_link(postponed, None, "") is None
    assert google_calendar_day_link(cancelled, None, "") is None


def test_build_ics_round_trip_with_sessions_and_uids() -> None:
    s1 = make_session(vn(2026, 11, 25, 8, 0), vn(2026, 11, 25, 10, 30), label="Ca sáng")
    s2 = make_session(vn(2026, 11, 26, 13, 30), None, label="Ca chiều")
    s3_unknown = make_session(None, label="Chưa rõ")
    act = make_activity(title="Tập huấn", sessions=[s1, s2, s3_unknown])

    raw_ics = build_ics(act, [s1, s2, s3_unknown], f"http://localhost:8000/activities/{act.id}")
    cal = Calendar.from_ical(raw_ics)
    vevents = cal.walk("VEVENT")
    assert len(vevents) == 2

    assert str(vevents[0]["uid"]) == f"{s1.id}@campusquest.local"
    assert vevents[0].decoded("dtstart").astimezone(UTC) == datetime(2026, 11, 25, 1, 0, tzinfo=UTC)
    assert vevents[0].decoded("dtend").astimezone(UTC) == datetime(2026, 11, 25, 3, 30, tzinfo=UTC)
    assert str(vevents[0]["summary"]) == "Tập huấn — Ca sáng"

    assert str(vevents[1]["uid"]) == f"{s2.id}@campusquest.local"
    assert vevents[1].decoded("dtend").astimezone(UTC) == datetime(2026, 11, 26, 8, 30, tzinfo=UTC)
    assert MISSING_END_NOTE_VI in str(vevents[1]["description"])


def test_build_ics_without_sessions_uses_activity_id_uid() -> None:
    act = make_activity(
        title="Seminar Toán",
        start_at=vn(2026, 12, 1, 9, 0),
        start_has_time=True,
        end_at=vn(2026, 12, 1, 11, 0),
    )
    cal = Calendar.from_ical(build_ics(act, [], "http://localhost:8000/a"))
    vevents = cal.walk("VEVENT")
    assert len(vevents) == 1
    assert str(vevents[0]["uid"]) == f"{act.id}@campusquest.local"
