"""Google event card: reminders ("Thông báo"), update notes and the cancelled mark (pure part)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.modules.calendar import event_sync
from tests.unit.calendar.conftest import make_activity, vn

ACTIVITY_ID = uuid.uuid4()
CHANGED_AT = datetime(2026, 12, 10, 7, 30, tzinfo=UTC)  # 14:30 in Vietnam


def _body(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": ACTIVITY_ID,
        "title": "Hiến máu nhân đạo",
        "start_at": vn(2026, 12, 12, 8, 0),
        "start_has_time": True,
        "end_at": vn(2026, 12, 12, 11, 0),
        "location_text": "Sảnh I, cơ sở Nguyễn Văn Cừ",
    }
    data.update(over)
    body = event_sync.build_event_body(make_activity(**data), None)
    assert body is not None
    return body


def _minutes(body: dict[str, Any]) -> list[int]:
    return [item["minutes"] for item in body["reminders"]["overrides"]]


def test_timed_event_gets_the_four_default_reminders() -> None:
    # 1 week, 1 day, 06:30 the same day (event at 08:00 -> 90 min), 1 hour
    assert _minutes(_body()) == [10080, 1440, 90, 60]


def test_all_day_event_reminds_a_week_and_a_day_ahead_at_nine() -> None:
    body = _body(start_at=vn(2026, 12, 12), start_has_time=False, end_at=None)
    assert _minutes(body) == [9540, 900]  # 09:00 seven days / one day before


def test_registration_deadline_is_written_on_the_card() -> None:
    body = _body(registration_deadline=vn(2026, 12, 11, 17, 0))
    assert body["description"].splitlines()[0] == "Hạn đăng ký: 17:00 11/12/2026"


def test_new_event_gets_no_update_note() -> None:
    body = _body()
    assert event_sync.with_change_notice(body, None, CHANGED_AT) is body


def test_time_change_tags_the_title_and_explains_old_to_new() -> None:
    old = _body()
    new = event_sync.with_change_notice(_body(start_at=vn(2026, 12, 12, 9, 0)), old, CHANGED_AT)
    assert new["summary"] == "[Đổi giờ] Hiến máu nhân đạo"
    assert new["description"].splitlines()[0] == (
        "🔔 Cập nhật 14:30 10/12 — Giờ: 08:00 12/12/2026 → 09:00 12/12/2026"
    )
    assert new["extendedProperties"]["private"][event_sync.NOTICE_TAG_KEY] == "Đổi giờ"


def test_place_change_names_old_and_new_place() -> None:
    old = _body()
    new = event_sync.with_change_notice(_body(location_text="Hội trường F"), old, CHANGED_AT)
    assert new["summary"].startswith("[Đổi địa điểm] ")
    assert "Địa điểm: Sảnh I, cơ sở Nguyễn Văn Cừ → Hội trường F" in new["description"]


def test_time_and_place_change_together() -> None:
    old = _body()
    changed = _body(
        start_at=vn(2026, 12, 13, 8, 0), end_at=vn(2026, 12, 13, 11, 0), location_text="B"
    )
    new = event_sync.with_change_notice(changed, old, CHANGED_AT)
    assert new["summary"].startswith("[Đổi giờ, Đổi địa điểm] ")


def test_note_survives_a_later_resync_without_schedule_change() -> None:
    noted = event_sync.with_change_notice(_body(location_text="Hội trường F"), _body(), CHANGED_AT)
    later = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)
    again = event_sync.with_change_notice(_body(location_text="Hội trường F"), noted, later)
    assert again == noted
    assert event_sync.content_hash(again) == event_sync.content_hash(noted)  # no extra push


def test_unchanged_event_without_note_stays_plain() -> None:
    body = _body()
    assert event_sync.with_change_notice(body, _body(), CHANGED_AT) == body


def test_cancelled_event_is_kept_tagged_silent_and_free() -> None:
    marked = event_sync.mark_cancelled(_body())
    assert marked["summary"] == "[Đã hủy] Hiến máu nhân đạo"
    assert marked["description"].splitlines()[0] == event_sync.CANCELLED_NOTE_VI
    assert marked["reminders"] == {"useDefault": False, "overrides": []}
    assert marked["transparency"] == "transparent"


def test_un_cancelled_event_does_not_carry_the_cancel_mark() -> None:
    marked = event_sync.mark_cancelled(_body())
    body = _body()
    assert event_sync.with_change_notice(body, marked, CHANGED_AT) is body


# ------------------------------------------------------------------ change e-mail flag (option 1)


def test_time_change_flags_the_body_for_one_email() -> None:
    new = event_sync.with_change_notice(_body(start_at=vn(2026, 12, 12, 9, 0)), _body(), CHANGED_AT)
    assert event_sync.wants_email(new)


def test_new_event_and_plain_resync_are_not_flagged() -> None:
    assert not event_sync.wants_email(_body())
    assert not event_sync.wants_email(event_sync.with_change_notice(_body(), _body(), CHANGED_AT))


def test_flag_survives_a_resync_until_it_is_pushed() -> None:
    noted = event_sync.with_change_notice(_body(location_text="Hội trường F"), _body(), CHANGED_AT)
    later = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)
    again = event_sync.with_change_notice(_body(location_text="Hội trường F"), noted, later)
    assert event_sync.wants_email(again)


def test_a_spent_flag_is_not_set_again_by_a_title_fix() -> None:
    noted = event_sync.with_change_notice(_body(location_text="Hội trường F"), _body(), CHANGED_AT)
    spent = event_sync.strip_notify(noted)  # what is stored after the push
    later = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)
    fixed = event_sync.with_change_notice(
        _body(location_text="Hội trường F", title="Hiến máu nhân đạo 2026"), spent, later
    )
    assert not event_sync.wants_email(fixed)
    assert event_sync.NOTICE_KEY in fixed["extendedProperties"]["private"]  # the note stays


def test_flag_does_not_change_the_hash_and_is_removed_for_google() -> None:
    noted = event_sync.with_change_notice(_body(location_text="Hội trường F"), _body(), CHANGED_AT)
    clean = event_sync.strip_notify(noted)
    assert not event_sync.wants_email(clean)
    assert event_sync.wants_email(noted)  # the original is untouched
    assert event_sync.content_hash(noted) == event_sync.content_hash(clean)
    assert event_sync.NOTIFY_KEY not in str(clean)


def test_with_attendee_adds_only_the_address_and_does_not_mutate() -> None:
    body = _body()
    sent = event_sync.with_attendee(body, "sinh.vien@example.test")
    assert sent["attendees"] == [{"email": "sinh.vien@example.test"}]
    assert "attendees" not in body


def test_change_email_config_defaults_and_validation(tmp_path: Path) -> None:
    default = event_sync.ChangeEmailConfig(enabled=True, send_updates="all")
    assert event_sync.load_change_email_config(tmp_path / "missing.yaml") == default
    assert event_sync.load_change_email_config() == default  # the shipped data/config file
    path = tmp_path / "c.yaml"
    path.write_text(
        "change_email:\n  enabled: false\n  send_updates: externalOnly\n", encoding="utf-8"
    )
    assert event_sync.load_change_email_config(path) == event_sync.ChangeEmailConfig(
        enabled=False, send_updates="externalOnly"
    )
    path.write_text("change_email:\n  send_updates: bogus\n", encoding="utf-8")
    assert event_sync.load_change_email_config(path).send_updates == "all"
    path.write_text("", encoding="utf-8")
    assert event_sync.load_change_email_config(path) == default
