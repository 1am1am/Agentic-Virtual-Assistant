"""Custom reminder rules stored per student and applied to synced events (Plan 7 F2)."""

from __future__ import annotations

import uuid
from datetime import time
from typing import Any

import pytest
from sqlalchemy import select

from app.core.errors import NotFoundError, ValidationError
from app.models.calendar import CalendarConnection, CalendarEventLink
from app.modules.calendar import event_sync, google_client, service
from app.modules.calendar.reminder_rules import DEFAULT_RULES, ReminderRule
from tests.unit.calendar.conftest import make_activity, make_session, vn


def _before(minutes: int) -> ReminderRule:
    return ReminderRule("before", minutes=minutes)


@pytest.fixture
def fake(cal_env, monkeypatch) -> google_client.FakeGoogleClient:
    client = google_client.FakeGoogleClient()
    google_client.set_client(client)
    monkeypatch.setattr(event_sync, "get_session_factory", lambda: cal_env.factory)
    return client


def _enabled_user(cal_env, db) -> uuid.UUID:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    _, state, verifier = service.start_event_sync_oauth(uid)
    service.finish_oauth(db, uid, "fake-code-events", state, state, verifier, purpose="event_sync")
    db.commit()
    return uid


def _activity(**over: Any):
    data: dict[str, Any] = {
        "start_at": vn(2026, 11, 20, 9, 0),
        "start_has_time": True,
        "end_at": vn(2026, 11, 20, 11, 0),
    }
    data.update(over)
    return make_activity(**data)


def _minutes(db, uid) -> list[int]:
    db.expire_all()
    [link] = db.scalars(select(CalendarEventLink).where(CalendarEventLink.user_id == uid)).all()
    assert link.body is not None
    return [o["minutes"] for o in link.body["reminders"]["overrides"]]


def test_no_saved_rules_means_defaults(cal_env, db) -> None:
    uid = _enabled_user(cal_env, db)
    assert service.get_reminder_rules(db, uid) == DEFAULT_RULES
    assert service.is_default_reminder_rules(db, uid)


def test_not_connected_reads_defaults_and_refuses_to_save(cal_env, db) -> None:
    uid = cal_env.user()
    assert service.get_reminder_rules(db, uid) == DEFAULT_RULES
    with pytest.raises(NotFoundError):
        service.set_reminder_rules(db, uid, [_before(30)])


def test_custom_rules_round_trip(cal_env, db) -> None:
    uid = _enabled_user(cal_env, db)
    rules = [_before(120), ReminderRule("at", days_before=1, at_time=time(20, 0))]
    service.set_reminder_rules(db, uid, rules)
    db.commit()
    assert service.get_reminder_rules(db, uid) == tuple(rules)
    assert not service.is_default_reminder_rules(db, uid)


def test_saving_the_default_set_stores_null(cal_env, db) -> None:
    uid = _enabled_user(cal_env, db)
    service.set_reminder_rules(db, uid, [_before(30)])
    service.set_reminder_rules(db, uid, list(DEFAULT_RULES))
    db.commit()
    assert db.get(CalendarConnection, uid).reminder_rules is None


def test_none_resets_to_default(cal_env, db) -> None:
    uid = _enabled_user(cal_env, db)
    service.set_reminder_rules(db, uid, [_before(30)])
    service.set_reminder_rules(db, uid, None)
    assert service.is_default_reminder_rules(db, uid)


@pytest.mark.parametrize(
    "rules",
    [[], [_before(m) for m in (10, 20, 30, 40, 50, 60)], [_before(30), _before(30)]],
)
def test_bad_rule_sets_are_refused(cal_env, db, rules) -> None:
    uid = _enabled_user(cal_env, db)
    with pytest.raises(ValidationError):
        service.set_reminder_rules(db, uid, rules)


def test_reconcile_uses_the_students_rules(cal_env, db) -> None:
    uid = _enabled_user(cal_env, db)
    activity = _activity()
    event_sync.reconcile(db, uid, activity, None)
    assert _minutes(db, uid) == [10080, 1440, 150, 60]  # 06:30 before a 09:00 start = 150
    service.set_reminder_rules(db, uid, [_before(45)])
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    assert _minutes(db, uid) == [45]


def test_changing_rules_queues_a_push_but_adds_no_change_note(cal_env, db, fake, cal_clock) -> None:
    uid = _enabled_user(cal_env, db)
    cal_id = db.get(CalendarConnection, uid).app_calendar_id
    activity = _activity()
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    assert event_sync.push_pending(cal_clock.at) == 1

    service.set_reminder_rules(db, uid, [_before(15), _before(5)])
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    db.expire_all()
    [link] = db.scalars(select(CalendarEventLink).where(CalendarEventLink.user_id == uid)).all()
    assert link.state == event_sync.STATE_PENDING_UPSERT
    assert event_sync.push_pending(cal_clock.at) == 1

    event = fake.events[(cal_id, link.google_event_id)]
    assert [o["minutes"] for o in event["reminders"]["overrides"]] == [15, 5]
    assert event_sync.CHANGED_TIME_TAG_VI not in event["summary"]
    assert event_sync.NOTICE_KEY not in event["extendedProperties"]["private"]


def test_cancelled_activity_keeps_no_reminders_whatever_the_rules(cal_env, db) -> None:
    body = event_sync.build_event_body(_activity(), None, [_before(30)])
    assert body is not None
    marked = event_sync.mark_cancelled(body)
    assert marked["reminders"] == {"useDefault": False, "overrides": []}


def test_disconnect_returns_to_defaults(cal_env, db) -> None:
    uid = _enabled_user(cal_env, db)
    service.set_reminder_rules(db, uid, [_before(30)])
    db.commit()
    service.disconnect(db, uid)
    db.commit()
    assert service.get_reminder_rules(db, uid) == DEFAULT_RULES


# ---- fall back to the defaults (Plan 7c) ---------------------------------------------------


def _at(days: int, hour: int, minute: int = 0) -> ReminderRule:
    return ReminderRule("at", days_before=days, at_time=time(hour, minute))


_SAME_DAY_NINE_TEN = [_at(0, 9), _at(0, 10)]


def test_body_drops_late_rules_and_keeps_the_rest(cal_env, db) -> None:
    uid = _enabled_user(cal_env, db)
    activity = _activity(start_at=vn(2026, 11, 20, 8), end_at=vn(2026, 11, 20, 10))
    service.set_reminder_rules(db, uid, [_before(10080), _before(1440), _at(0, 9, 30), _before(60)])
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    assert _minutes(db, uid) == [10080, 1440, 60]


def test_body_uses_the_defaults_when_every_custom_rule_is_late(cal_env, db) -> None:
    uid = _enabled_user(cal_env, db)
    activity = _activity(start_at=vn(2026, 11, 20, 8), end_at=vn(2026, 11, 20, 10))
    service.set_reminder_rules(db, uid, _SAME_DAY_NINE_TEN)
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    assert _minutes(db, uid) == [10080, 1440, 90, 60]


def test_default_fallbacks_per_session() -> None:
    early = make_session(vn(2026, 11, 20, 7), vn(2026, 11, 20, 9), label="Sáng")
    late = make_session(vn(2026, 11, 20, 15), vn(2026, 11, 20, 17), label="Chiều")
    activity = make_activity(sessions=[early, late])
    found = event_sync.default_fallbacks(activity, None, _SAME_DAY_NINE_TEN)
    assert [f.session_key for f in found] == [str(early.id)]
    assert found[0].all_day is False
    assert found[0].labels == ("1 tuần trước", "1 ngày trước", "1 giờ trước", "06:30 cùng ngày")
    only_late = event_sync.default_fallbacks(activity, [late.id], _SAME_DAY_NINE_TEN)
    assert only_late == []


def test_default_fallbacks_for_an_all_day_activity() -> None:
    activity = make_activity(start_at=vn(2026, 11, 20), start_has_time=False)
    [found] = event_sync.default_fallbacks(activity, None, [_before(60)])
    assert found.all_day is True
    assert found.labels == ("09:00, 7 ngày trước", "09:00 hôm trước")


def test_default_fallbacks_empty_for_default_rules_and_undated() -> None:
    timed = _activity(start_at=vn(2026, 11, 20, 8), end_at=vn(2026, 11, 20, 10))
    assert event_sync.default_fallbacks(timed, None, DEFAULT_RULES) == []
    undated = make_activity(start_at=None)
    assert event_sync.default_fallbacks(undated, None, _SAME_DAY_NINE_TEN) == []


def test_default_fallbacks_empty_for_a_postponed_activity() -> None:
    timed = _activity(start_at=vn(2026, 11, 20, 8), end_at=vn(2026, 11, 20, 10))
    assert len(event_sync.default_fallbacks(timed, None, _SAME_DAY_NINE_TEN)) == 1
    postponed = timed.model_copy(update={"schedule_postponed": True})
    assert event_sync.default_fallbacks(postponed, None, _SAME_DAY_NINE_TEN) == []


def test_service_fallbacks_need_active_sync_and_saved_rules(cal_env, db) -> None:
    activity = _activity(start_at=vn(2026, 11, 20, 8), end_at=vn(2026, 11, 20, 10))
    stranger = cal_env.user()
    assert service.reminder_fallbacks(db, stranger, activity, None) == []
    uid = _enabled_user(cal_env, db)
    assert service.reminder_fallbacks(db, uid, activity, None) == []
    service.set_reminder_rules(db, uid, _SAME_DAY_NINE_TEN)
    db.commit()
    assert len(service.reminder_fallbacks(db, uid, activity, None)) == 1


def test_saving_rules_that_now_fall_back_queues_a_push(cal_env, db) -> None:
    uid = _enabled_user(cal_env, db)
    activity = _activity(start_at=vn(2026, 11, 20, 8), end_at=vn(2026, 11, 20, 10))
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    for link in db.scalars(select(CalendarEventLink).where(CalendarEventLink.user_id == uid)):
        link.state = event_sync.STATE_SYNCED
    db.commit()
    service.set_reminder_rules(db, uid, [_before(10080), _before(1440), _at(0, 9, 30), _before(60)])
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    db.expire_all()
    [link] = db.scalars(select(CalendarEventLink).where(CalendarEventLink.user_id == uid)).all()
    assert link.state == event_sync.STATE_PENDING_UPSERT
