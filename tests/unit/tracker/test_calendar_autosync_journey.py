"""Plan 6 F6: one student's whole auto-sync journey, plus the privacy guarantees.

Runs the real tracker service and handlers, the real calendar service and push job, and the Fake
Google client on the in-memory test database. (The Postgres-backed tests/e2e fixtures are not
needed: nothing here depends on a Postgres-only feature.)
"""
# ruff: noqa: F811  (pytest fixtures are re-imported and then used as arguments)

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import String, Text, select

from app.contracts.common import Interval
from app.contracts.enums import ActivityField, ActivityStatus, IntervalKind, ParticipationStatus
from app.contracts.events import ActivityCancelled, ActivityMerged
from app.contracts.tracker import TransitionRequest
from app.models.calendar import CalendarBusyInterval, CalendarConnection, CalendarEventLink
from app.modules.calendar import event_sync, google_client
from app.modules.calendar import service as calendar_service
from app.modules.tracker import handlers, reminders, service
from tests import m8_fakes as fakes
from tests.m8_support import register, vn
from tests.unit.tracker.test_calendar_sync import (  # noqa: F401  (fixture re-export)
    _activity,
    _changed,
    _enable,
    _links,
    _push,
    _to,
    fake,  # noqa: F401
)

PS = ParticipationStatus
SECRET_TITLE = "Họp nhóm bí mật của riêng tôi"


def _event(fake_client: google_client.FakeGoogleClient, cal_id: str, db, user) -> dict[str, Any]:
    [link] = _links(db, user).values()
    return fake_client.events[(cal_id, link.google_event_id)]


def test_the_whole_auto_sync_journey(env, db, clock, fake) -> None:
    user = env.user()
    cal_id = _enable(env, db, user)  # 1. connected, sync on

    act = _activity("Ngày hội việc làm")
    p = _to(db, user, act)  # 2. following creates no event ...
    _push(db, clock)
    assert fake.events == {}
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.PLANNED))
    assert _push(db, clock) == 1
    body = _event(fake, cal_id, db, user)
    assert body["status"] == "confirmed" and body["summary"].endswith("Ngày hội việc làm")
    assert body["start"]["dateTime"] == "2026-11-28T01:00:00Z"

    # 3. the organizer moves it: the event follows and the notice says so
    moved = _activity(
        "Ngày hội việc làm", id=act.id, start_at=vn(2026, 11, 28, 14), end_at=vn(2026, 11, 28, 16)
    )
    fakes.FAKE_OUTBOX.clear()
    handlers.handle_activity_changed(db, _changed(moved, [ActivityField.START], significant=True))
    _push(db, clock)
    moved_body = _event(fake, cal_id, db, user)
    assert moved_body["start"]["dateTime"] == "2026-11-28T07:00:00Z"
    assert moved_body["summary"] == "[Đổi giờ] Ngày hội việc làm"
    assert "Giờ: 08:00 28/11/2026 → 14:00 28/11/2026" in moved_body["description"].splitlines()[0]
    assert any(reminders.CALENDAR_AUTO_HINT_VI in n.message_vi for n in fakes.FAKE_OUTBOX)

    # 4. postponed (note), then a new date (note gone)
    postponed = _activity("Ngày hội việc làm", id=act.id, schedule_postponed=True)
    handlers.handle_activity_changed(
        db, _changed(postponed, [ActivityField.START], significant=True)
    )
    _push(db, clock)
    assert event_sync.POSTPONED_NOTE_VI in _event(fake, cal_id, db, user)["description"]
    fresh = _activity(
        "Ngày hội việc làm", id=act.id, start_at=vn(2026, 12, 2, 9), end_at=vn(2026, 12, 2, 11)
    )
    handlers.handle_activity_changed(db, _changed(fresh, [ActivityField.START], significant=True))
    _push(db, clock)
    body = _event(fake, cal_id, db, user)
    assert event_sync.POSTPONED_NOTE_VI not in body["description"]
    assert body["start"]["dateTime"] == "2026-12-02T02:00:00Z"

    # 5. withdraw -> cancelled, plan again -> confirmed
    [first_link] = _links(db, user).values()
    event_key = (cal_id, first_link.google_event_id)
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.WITHDRAWN))
    _push(db, clock)
    assert fake.events[event_key]["status"] == "cancelled"
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.PLANNED))
    _push(db, clock)
    assert fake.events[event_key]["status"] == "confirmed"

    # 6. the student deletes the event: nothing brings it back, settings counts it
    [link] = _links(db, user).values()
    fake.user_delete_event(cal_id, link.google_event_id)
    _push(db, clock)  # the push notices the deletion
    relocated = _activity(
        "Ngày hội việc làm (đổi phòng)",
        id=act.id,
        start_at=fresh.start_at,
        end_at=fresh.end_at,
    )
    handlers.handle_activity_changed(
        db, _changed(relocated, [ActivityField.TITLE], significant=False)
    )
    _push(db, clock)
    assert _event(fake, cal_id, db, user)["status"] == "cancelled"
    status = calendar_service.get_event_sync_status(db, user)
    assert status is not None and status.user_deleted_count == 1

    # 7. an activity the student still follows is cancelled by its organizer
    second = _activity("Hội thảo khởi nghiệp")
    _to(db, user, second, PS.PLANNED)
    _push(db, clock)
    live = [e for e in fake.events.values() if e["summary"].endswith("Hội thảo khởi nghiệp")]
    assert [e["status"] for e in live] == ["confirmed"]
    register(second.model_copy(update={"status": ActivityStatus.CANCELLED}))
    handlers.handle_activity_cancelled(
        db, ActivityCancelled(activity_id=second.id, revision_id=uuid.uuid4(), actor_user_id=None)
    )
    _push(db, clock)
    live = [e for e in fake.events.values() if e["summary"].endswith("Hội thảo khởi nghiệp")]
    assert [e["status"] for e in live] == ["confirmed"]  # kept on the calendar, marked cancelled
    assert live[0]["summary"] == "[Đã hủy] Hội thảo khởi nghiệp"
    assert live[0]["reminders"]["overrides"] == []

    # 8. a registered activity is merged into another one
    old, kept = _activity("Bản cũ"), _activity("Bản giữ lại")
    _to(db, user, old, PS.PLANNED, PS.REGISTERED)
    _push(db, clock)
    handlers.handle_activity_merged(
        db, ActivityMerged(from_activity_id=old.id, into_activity_id=kept.id, actor_user_id=user)
    )
    _push(db, clock)

    def status_of(title: str) -> str:
        [event] = [e for e in fake.events.values() if e["summary"].endswith(title)]
        return event["status"]

    assert status_of("Bản cũ") == "cancelled"
    assert status_of("Bản giữ lại") == "confirmed"

    # 9. switch sync off and delete the CampusQuest calendar
    assert calendar_service.disable_event_sync(db, user, delete_calendar=True) is True
    assert cal_id not in fake.calendars
    assert _links(db, user) == {}


class _SnoopingClient(google_client.FakeGoogleClient):
    """Fake that returns busy intervals carrying a private title and records every call."""

    def __init__(self) -> None:
        super().__init__()
        self.busy_queries: list[list[str]] = []

    def free_busy(
        self, access_token: str, calendar_ids: list[str], start: datetime, end: datetime
    ) -> list[Interval]:
        self.busy_queries.append(list(calendar_ids))
        return [
            Interval(
                start=start,
                end=end,
                kind=IntervalKind.GOOGLE,
                label=SECRET_TITLE,
            )
        ]


@pytest.fixture
def snoop(env, fake, monkeypatch) -> _SnoopingClient:  # noqa: F811
    client = _SnoopingClient()
    google_client.set_client(client)
    return client


def test_no_text_column_ever_holds_a_google_event_title(env, db, clock, snoop) -> None:
    user = env.user()
    cal_id = _enable(env, db, user)
    calendar_service.select_calendars(db, user, ["hoc-tap@group.calendar.google.com"])
    calendar_service.sync_busy_intervals(db, user)
    _to(db, user, _activity(), PS.PLANNED)
    _push(db, clock)
    db.commit()

    for model in (CalendarConnection, CalendarBusyInterval, CalendarEventLink):
        text_columns = [
            c.name for c in model.__table__.columns if isinstance(c.type, (String, Text))
        ]
        for row in db.scalars(select(model)):
            for name in text_columns:
                assert SECRET_TITLE not in str(getattr(row, name) or "")
    # the busy sync never asked Google about the CampusQuest calendar
    assert snoop.busy_queries
    assert all(cal_id not in query for query in snoop.busy_queries)


def test_logs_never_carry_tokens_or_event_bodies(env, db, clock, snoop, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    user = env.user()
    cal_id = _enable(env, db, user)
    act = _activity("Tiêu đề rất riêng tư")
    _to(db, user, act, PS.PLANNED)
    _push(db, clock)
    snoop.events[(cal_id, next(iter(_links(db, user).values())).google_event_id)]["status"] = (
        "cancelled"
    )
    handlers.handle_activity_changed(db, _changed(act, [ActivityField.LOCATION], significant=True))
    _push(db, clock)
    calendar_service.sync_busy_intervals(db, user)
    calendar_service.disable_event_sync(db, user, delete_calendar=True)

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "Tiêu đề rất riêng tư" not in text
    assert SECRET_TITLE not in text
    assert "fake-refresh" not in text and "fake-access" not in text


# ---- Plan 7: reminders ---------------------------------------------------------------------


def _overrides(fake_client, cal_id, db, user) -> list[int]:
    body = _event(fake_client, cal_id, db, user)
    assert body["reminders"]["useDefault"] is False
    return [o["minutes"] for o in body["reminders"]["overrides"]]


def _change_rules(db, clock, user, rules) -> None:
    """What the settings route does: save, re-queue the plan, push."""
    calendar_service.set_reminder_rules(db, user, rules)
    db.commit()
    service.resync_calendar_events(db, user)
    _push(db, clock)


def test_reminder_journey_default_custom_reset_and_cancelled(env, db, clock, fake) -> None:
    from datetime import time

    from app.modules.calendar.reminder_rules import KIND_AT, KIND_BEFORE, ReminderRule

    user = env.user()
    cal_id = _enable(env, db, user)
    act = _activity("Hội thảo kỹ năng")  # 08:00 on 2026-11-28
    _to(db, user, act, PS.PLANNED)
    _push(db, clock)
    assert _overrides(fake, cal_id, db, user) == [10080, 1440, 90, 60]  # the 4 defaults

    custom = [
        ReminderRule(KIND_BEFORE, minutes=2880),
        ReminderRule(KIND_AT, days_before=1, at_time=time(20, 0)),
    ]
    _change_rules(db, clock, user, custom)
    assert _overrides(fake, cal_id, db, user) == [2880, 720]  # 2 days; 20:00 the evening before
    assert not _event(fake, cal_id, db, user)["summary"].startswith("[Đổi giờ]")

    _change_rules(db, clock, user, None)  # reset
    assert _overrides(fake, cal_id, db, user) == [10080, 1440, 90, 60]

    _change_rules(db, clock, user, custom)
    register(act.model_copy(update={"status": ActivityStatus.CANCELLED}))
    handlers.handle_activity_cancelled(
        db, ActivityCancelled(activity_id=act.id, revision_id=uuid.uuid4(), actor_user_id=None)
    )
    _push(db, clock)
    body = _event(fake, cal_id, db, user)
    assert body["summary"].startswith("[Đã hủy]")
    assert body["reminders"]["overrides"] == []  # a cancelled activity never reminds


def test_reminder_rules_apply_to_all_day_events_and_vanish_on_disconnect(
    env, db, clock, fake
) -> None:
    from datetime import time

    from app.modules.calendar.reminder_rules import KIND_AT, KIND_BEFORE, ReminderRule

    user = env.user()
    cal_id = _enable(env, db, user)
    act = _activity("Ngày hội cả ngày", start_has_time=False, end_at=None)
    _to(db, user, act, PS.PLANNED)
    _push(db, clock)
    assert _overrides(fake, cal_id, db, user) == [9540, 900]

    _change_rules(
        db,
        clock,
        user,
        [
            ReminderRule(KIND_BEFORE, minutes=60),
            ReminderRule(KIND_AT, days_before=0, at_time=time(7)),
        ],
    )
    assert _overrides(fake, cal_id, db, user) == [
        9540,
        900,
    ]  # all drop out: the defaults apply (Plan 7c)

    calendar_service.disconnect(db, user)
    db.commit()
    assert calendar_service.get_reminder_rules(db, user) == calendar_service.DEFAULT_RULES


def test_event_reminders_hold_nothing_but_popups_with_minutes(env, db, clock, fake) -> None:
    user = env.user()
    cal_id = _enable(env, db, user)
    _to(db, user, _activity("Buổi riêng tư"), PS.PLANNED)
    _push(db, clock)
    body = _event(fake, cal_id, db, user)
    assert set(body["reminders"]) == {"useDefault", "overrides"}
    for item in body["reminders"]["overrides"]:
        assert set(item) == {"method", "minutes"}
        assert item["method"] == "popup" and isinstance(item["minutes"], int)
