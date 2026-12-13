"""Plan 6 F3: event body, reconcile, push loop, enable/disable and the OAuth purpose."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.contracts.enums import CalendarStatus
from app.core.crypto import encrypt_secret
from app.core.errors import CalendarUnavailableError, ValidationError
from app.models.calendar import CalendarConnection, CalendarEventLink
from app.modules.calendar import event_sync, google_client, links, oauth, service
from tests.unit.calendar.conftest import make_activity, make_session, vn


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _timed(**over: Any):
    data: dict[str, Any] = {
        "start_at": vn(2026, 11, 20, 9, 0),
        "start_has_time": True,
        "end_at": vn(2026, 11, 20, 11, 0),
    }
    data.update(over)
    return make_activity(**data)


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


def _links(db, uid) -> list[CalendarEventLink]:
    db.expire_all()
    return list(db.scalars(select(CalendarEventLink).where(CalendarEventLink.user_id == uid)))


def _push(cal_clock, **kw: Any) -> int:
    return event_sync.push_pending(cal_clock.at, **kw)


# ------------------------------------------------------------------ pure part


def test_body_with_time_uses_date_time_and_zone() -> None:
    body = event_sync.build_event_body(_timed(), None)
    assert body is not None
    assert body["start"] == {"dateTime": "2026-11-20T02:00:00Z", "timeZone": "Asia/Ho_Chi_Minh"}
    assert body["end"]["dateTime"] == "2026-11-20T04:00:00Z"
    assert body["location"]
    assert body["reminders"]["useDefault"] is False
    assert body["extendedProperties"]["private"]["cq_session"] == "-"


def test_body_without_end_adds_two_hours_and_a_note() -> None:
    body = event_sync.build_event_body(_timed(end_at=None), None)
    assert body is not None
    assert body["end"]["dateTime"] == "2026-11-20T04:00:00Z"
    assert links.MISSING_END_NOTE_VI in body["description"]


def test_body_date_only_is_all_day_with_exclusive_end() -> None:
    activity = make_activity(start_at=vn(2026, 11, 20), start_has_time=False)
    body = event_sync.build_event_body(activity, None)
    assert body is not None
    assert body["start"] == {"date": "2026-11-20"}
    assert body["end"] == {"date": "2026-11-21"}


def test_body_is_none_without_a_start_date() -> None:
    assert event_sync.build_event_body(make_activity(), None) is None


def test_body_of_a_postponed_activity_starts_with_the_note() -> None:
    body = event_sync.build_event_body(_timed(schedule_postponed=True), None)
    assert body is not None
    assert body["description"].splitlines()[0] == event_sync.POSTPONED_NOTE_VI
    assert body["summary"].startswith("[Tạm hoãn]")
    assert body["reminders"] == {"useDefault": False, "overrides": []}
    assert body["transparency"] == "transparent"


def test_calendar_reinstates_reminders_and_availability_when_activity_resumes(
    cal_env, db, fake, cal_clock
):
    uid = _enabled_user(cal_env, db)
    original = _timed()
    event_sync.reconcile(db, uid, original, None)
    db.commit()
    _push(cal_clock)
    event_sync.reconcile(db, uid, original.model_copy(update={"schedule_postponed": True}), None)
    db.commit()
    _push(cal_clock)
    assert _links(db, uid)[0].body["reminders"]["overrides"] == []
    moved = original.model_copy(
        update={"start_at": vn(2026, 11, 22, 10, 0), "end_at": vn(2026, 11, 22, 12, 0)}
    )
    event_sync.reconcile(db, uid, moved, None)
    db.commit()
    _push(cal_clock)
    body = _links(db, uid)[0].body
    assert "[Tạm hoãn]" not in body["summary"]
    assert body["transparency"] == "opaque"
    assert body["reminders"]["overrides"]


def test_body_holds_only_public_keys_and_drops_an_empty_location() -> None:
    body = event_sync.build_event_body(_timed(location_text=None), None)
    assert body is not None
    assert "location" not in body
    assert set(body) <= {
        "summary",
        "description",
        "start",
        "end",
        "reminders",
        "transparency",
        "extendedProperties",
        "source",
    }


def test_event_id_is_stable_52_chars_and_differs_per_session() -> None:
    user, activity = uuid.uuid4(), uuid.uuid4()
    first = event_sync.event_id_for(user, activity, "-")
    assert first == event_sync.event_id_for(user, activity, "-")
    assert len(first) == 52
    assert re.fullmatch(r"[a-v0-9]+", first)
    assert first != event_sync.event_id_for(user, activity, str(uuid.uuid4()))


def test_desired_events_picks_the_chosen_sessions_only() -> None:
    s1 = make_session(vn(2026, 11, 20, 9), vn(2026, 11, 20, 11))
    s2 = make_session(vn(2026, 11, 21, 9), vn(2026, 11, 21, 11))
    activity = make_activity(sessions=[s1, s2])
    assert len(event_sync.desired_events(activity, None)) == 2
    assert list(event_sync.desired_events(activity, [s2.id])) == [str(s2.id)]
    assert event_sync.desired_events(activity, [uuid.uuid4()]) == {}


# ------------------------------------------------------------------ reconcile


def test_reconcile_does_nothing_when_sync_is_off(cal_env, db) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    event_sync.reconcile(db, uid, _timed(), None)
    assert _links(db, uid) == []


def test_reconcile_two_sessions_choose_then_rechoose(cal_env, db, fake, cal_clock) -> None:
    uid = _enabled_user(cal_env, db)
    s1 = make_session(vn(2026, 11, 20, 9), vn(2026, 11, 20, 11))
    s2 = make_session(vn(2026, 11, 21, 9), vn(2026, 11, 21, 11))
    activity = make_activity(sessions=[s1, s2])
    event_sync.reconcile(db, uid, activity, [s1.id])
    db.commit()
    assert [row.session_key for row in _links(db, uid)] == [str(s1.id)]
    _push(cal_clock)

    event_sync.reconcile(db, uid, activity, [s2.id])
    db.commit()
    states = {row.session_key: row.state for row in _links(db, uid)}
    assert states == {
        str(s1.id): event_sync.STATE_PENDING_DELETE,
        str(s2.id): event_sync.STATE_PENDING_UPSERT,
    }


# ------------------------------------------------------------------ push loop


def test_full_loop_push_change_and_idle(cal_env, db, fake, cal_clock) -> None:
    uid = _enabled_user(cal_env, db)
    cal_id = db.get(CalendarConnection, uid).app_calendar_id
    activity = _timed()
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    assert _push(cal_clock) == 1
    [link] = _links(db, uid)
    assert link.state == event_sync.STATE_SYNCED
    event = fake.events[(cal_id, link.google_event_id)]
    assert event["status"] == "confirmed"

    moved = _timed(id=activity.id, start_at=vn(2026, 11, 20, 14), end_at=vn(2026, 11, 20, 16))
    event_sync.reconcile(db, uid, moved, None)
    db.commit()
    _push(cal_clock)
    assert fake.events[(cal_id, link.google_event_id)]["start"]["dateTime"] == (
        "2026-11-20T07:00:00Z"
    )

    event_sync.reconcile(db, uid, moved, None)
    db.commit()
    before = len(fake.calls)
    assert _push(cal_clock) == 0
    assert len(fake.calls) == before


def test_user_deleted_event_is_not_recreated_until_the_state_cycles(
    cal_env, db, fake, cal_clock
) -> None:
    uid = _enabled_user(cal_env, db)
    cal_id = db.get(CalendarConnection, uid).app_calendar_id
    activity = _timed()
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    _push(cal_clock)
    [link] = _links(db, uid)
    key = (cal_id, link.google_event_id)

    fake.user_delete_event(*key)
    moved = _timed(id=activity.id, start_at=vn(2026, 11, 20, 14), end_at=vn(2026, 11, 20, 16))
    event_sync.reconcile(db, uid, moved, None)
    db.commit()
    _push(cal_clock)
    assert _links(db, uid)[0].state == event_sync.STATE_USER_DELETED
    assert fake.events[key]["status"] == "cancelled"

    event_sync.remove(db, uid, activity.id)
    db.commit()
    assert _links(db, uid) == []
    event_sync.reconcile(db, uid, moved, None)
    db.commit()
    _push(cal_clock)
    assert fake.events[key]["status"] == "confirmed"
    assert _links(db, uid)[0].state == event_sync.STATE_SYNCED


def test_remove_cancels_the_event_and_drops_the_row(cal_env, db, fake, cal_clock) -> None:
    uid = _enabled_user(cal_env, db)
    cal_id = db.get(CalendarConnection, uid).app_calendar_id
    activity = _timed()
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    _push(cal_clock)
    [link] = _links(db, uid)
    event_sync.remove(db, uid, activity.id)
    db.commit()
    _push(cal_clock)
    assert fake.events[(cal_id, link.google_event_id)]["status"] == "cancelled"
    assert _links(db, uid) == []


def test_remove_of_a_never_pushed_row_deletes_it_without_google(cal_env, db, fake) -> None:
    uid = _enabled_user(cal_env, db)
    activity = _timed()
    event_sync.reconcile(db, uid, activity, None)
    event_sync.remove(db, uid, activity.id)
    db.commit()
    assert _links(db, uid) == []


def test_remove_after_lost_insert_response_retries_delete(
    cal_env, db, fake, cal_clock, monkeypatch
):
    uid = _enabled_user(cal_env, db)
    activity = _timed()
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    insert = fake.insert_event

    def lost_response(*args):
        insert(*args)
        raise CalendarUnavailableError()

    def unavailable(*args):
        raise CalendarUnavailableError()

    monkeypatch.setattr(fake, "insert_event", lost_response)
    assert _push(cal_clock) == 1
    [link] = _links(db, uid)
    assert link.pushed_hash is None and link.attempts == 1
    # A settings refresh can rebuild the queue before the admin removes the post.
    event_sync.reconcile(db, uid, activity, None)
    event_sync.remove(db, uid, activity.id)
    db.commit()
    with monkeypatch.context() as patch:
        patch.setattr(fake, "delete_event", unavailable)
        assert _push(cal_clock) == 1
    event_sync.remove(db, uid, activity.id)
    db.commit()
    assert _push(cal_clock) == 0
    cal_clock.set(cal_clock.at + timedelta(minutes=3))
    assert _push(cal_clock) == 1
    assert _links(db, uid) == []
    assert next(iter(fake.events.values()))["status"] == "cancelled"


def test_expired_token_marks_the_connection_and_keeps_the_queue(
    cal_env, db, fake, cal_clock
) -> None:
    uid = _enabled_user(cal_env, db)
    event_sync.reconcile(db, uid, _timed(), None)
    db.get(CalendarConnection, uid).encrypted_refresh_token = encrypt_secret(b"expired")
    db.commit()
    _push(cal_clock)
    db.expire_all()
    assert db.get(CalendarConnection, uid).status == CalendarStatus.EXPIRED.value
    assert _links(db, uid)[0].state == event_sync.STATE_PENDING_UPSERT


class _DownClient(google_client.FakeGoogleClient):
    def insert_event(self, *args: Any, **kwargs: Any) -> None:
        raise CalendarUnavailableError()


def test_transient_error_backs_off_and_eight_failures_flag_push_failed(
    cal_env, db, cal_clock, monkeypatch
) -> None:
    google_client.set_client(_DownClient())
    monkeypatch.setattr(event_sync, "get_session_factory", lambda: cal_env.factory)
    uid = _enabled_user(cal_env, db)
    event_sync.reconcile(db, uid, _timed(), None)
    db.commit()
    now = cal_clock.at
    _push(cal_clock)
    [link] = _links(db, uid)
    assert link.attempts == 1
    assert _utc(link.next_attempt_at) == now + timedelta(minutes=2)
    assert link.last_error == "unavailable"
    assert _push(cal_clock) == 0  # not due yet

    for step in range(2, 9):
        cal_clock.set(now + timedelta(hours=7 * step))
        _push(cal_clock)
    [link] = _links(db, uid)
    assert link.attempts == 8
    assert db.get(CalendarConnection, uid).event_sync_error == "push_failed"

    service.retry_event_sync(db, uid)
    db.commit()
    [link] = _links(db, uid)
    assert link.attempts == 0 and link.next_attempt_at is None
    assert db.get(CalendarConnection, uid).event_sync_error is None


def test_deleted_app_calendar_switches_sync_off(cal_env, db, fake, cal_clock) -> None:
    uid = _enabled_user(cal_env, db)
    event_sync.reconcile(db, uid, _timed(), None)
    db.commit()
    fake.calendars.clear()
    _push(cal_clock)
    db.expire_all()
    conn = db.get(CalendarConnection, uid)
    assert conn.event_sync_enabled is False
    assert conn.event_sync_error == "app_calendar_deleted"
    assert conn.app_calendar_id is None
    assert _links(db, uid) == []


def test_push_pending_events_through_the_service(cal_env, db, fake, cal_clock) -> None:
    uid = _enabled_user(cal_env, db)
    event_sync.reconcile(db, uid, _timed(), None)
    db.commit()
    assert service.push_pending_events(cal_clock.at, user_id=uid) == 1
    status = service.get_event_sync_status(db, uid)
    assert status is not None
    assert status.enabled and status.synced_count == 1 and status.pending_count == 0
    assert status.last_pushed_at is not None
    assert service.event_sync_user_ids(db, [uid, uuid.uuid4()]) == {uid}


# ------------------------------------------------------------------ enable / disable


def test_enable_creates_one_calendar_only(cal_env, db, fake) -> None:
    uid = _enabled_user(cal_env, db)
    assert len(fake.calendars) == 1
    service.enable_event_sync(db, uid)
    assert len(fake.calendars) == 1
    assert service.has_event_sync_scope(db, uid)


def test_disable_with_and_without_deleting_the_calendar(cal_env, db, fake, cal_clock) -> None:
    uid = _enabled_user(cal_env, db)
    event_sync.reconcile(db, uid, _timed(), None)
    db.commit()
    assert service.disable_event_sync(db, uid, delete_calendar=False) is True
    db.commit()
    assert len(fake.calendars) == 1
    assert _links(db, uid) == []
    assert db.get(CalendarConnection, uid).app_calendar_id is not None

    service.enable_event_sync(db, uid)
    assert service.disable_event_sync(db, uid, delete_calendar=True) is True
    db.commit()
    assert fake.calendars == {}
    assert db.get(CalendarConnection, uid).app_calendar_id is None


def test_disconnect_can_delete_the_calendar_and_the_links(cal_env, db, fake) -> None:
    uid = _enabled_user(cal_env, db)
    event_sync.reconcile(db, uid, _timed(), None)
    db.commit()
    service.disconnect(db, uid, delete_calendar=True)
    db.commit()
    assert fake.calendars == {}
    assert _links(db, uid) == []


# ------------------------------------------------------------------ OAuth purpose


def test_event_sync_oauth_keeps_the_selected_calendars(cal_env, db, fake) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    row = db.get(CalendarConnection, uid)
    row.calendar_ids = ["primary", "x"]
    db.commit()
    service.finish_oauth(db, uid, "fake-code-events", state, state, verifier, purpose="event_sync")
    db.expire_all()
    row = db.get(CalendarConnection, uid)
    assert row.calendar_ids == ["primary", "x"]
    assert row.event_sync_enabled is True
    assert oauth.EVENTS_SCOPE in row.scopes


def test_event_sync_oauth_without_the_scope_is_refused_and_not_revoked(cal_env, db, fake) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    with pytest.raises(ValidationError) as info:
        service.finish_oauth(db, uid, "no_events", state, state, verifier, purpose="event_sync")
    assert info.value.details["scope"] == "missing_events"
    assert fake.revoked_tokens == []
    assert db.get(CalendarConnection, uid).event_sync_enabled is False


def test_event_sync_oauth_needs_an_existing_connection(cal_env, db, fake) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_event_sync_oauth(uid)
    with pytest.raises(ValidationError):
        service.finish_oauth(
            db, uid, "fake-code-events", state, state, verifier, purpose="event_sync"
        )


def test_old_cookie_without_purpose_decodes_as_connect() -> None:
    secret = "x" * 32
    serializer = oauth._serializer(secret)
    user = uuid.uuid4()
    old = serializer.dumps({"s": "st", "v": "ver", "u": str(user), "n": "/calendar"})
    payload = oauth.decode_oauth_cookie(old, secret)
    assert payload is not None and payload.purpose == "connect"
    new = oauth.encode_oauth_cookie(
        oauth.OAuthStatePayload("st", "ver", user, "/calendar", purpose="event_sync"), secret
    )
    decoded = oauth.decode_oauth_cookie(new, secret)
    assert decoded is not None and decoded.purpose == "event_sync"
    bad = serializer.dumps({"s": "st", "v": "ver", "u": str(user), "n": "/", "p": "other"})
    assert oauth.decode_oauth_cookie(bad, secret) is None


def test_activity_url_uses_the_public_base_url(cal_env) -> None:
    activity_id = uuid.uuid4()
    base = get_settings().public_base_url.rstrip("/")
    assert event_sync.activity_url(activity_id) == f"{base}/activities/{activity_id}"


# ------------------------------------------------------------------ per-activity label


def _label(db, uid, activity) -> str:
    return service.get_activity_sync_label(db, uid, activity.id)


def _set_states(db, uid, *states: str) -> None:
    for row, state in zip(_links(db, uid), states, strict=True):
        row.state = state
    db.commit()


def test_label_is_off_when_not_connected(cal_env, db) -> None:
    assert _label(db, cal_env.user(), _timed()) == "off"


def test_label_is_none_without_links(cal_env, db, fake) -> None:
    assert _label(db, _enabled_user(cal_env, db), _timed()) == "none"


def test_label_follows_the_link_state(cal_env, db, fake, cal_clock) -> None:
    uid = _enabled_user(cal_env, db)
    activity = _timed()
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    assert _label(db, uid, activity) == "pending"
    _push(cal_clock)
    assert _label(db, uid, activity) == "synced"
    _set_states(db, uid, event_sync.STATE_USER_DELETED)
    assert _label(db, uid, activity) == "user_deleted"
    _set_states(db, uid, event_sync.STATE_PENDING_DELETE)
    assert _label(db, uid, activity) == "none"


def test_label_pending_wins_over_synced_with_two_sessions(cal_env, db, fake) -> None:
    uid = _enabled_user(cal_env, db)
    s1 = make_session(vn(2026, 11, 20, 9), vn(2026, 11, 20, 11))
    s2 = make_session(vn(2026, 11, 21, 9), vn(2026, 11, 21, 11))
    activity = make_activity(sessions=[s1, s2])
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    _set_states(db, uid, event_sync.STATE_SYNCED, event_sync.STATE_PENDING_UPSERT)
    assert _label(db, uid, activity) == "pending"


def test_label_ignores_other_students(cal_env, db, fake) -> None:
    other = _enabled_user(cal_env, db)
    me = _enabled_user(cal_env, db)
    activity = _timed()
    event_sync.reconcile(db, other, activity, None)
    db.commit()
    assert _label(db, other, activity) == "pending"
    assert _label(db, me, activity) == "none"


def test_label_of_an_activity_cancelled_after_sync(cal_env, db, fake, cal_clock) -> None:
    uid = _enabled_user(cal_env, db)
    cal_id = db.get(CalendarConnection, uid).app_calendar_id
    activity = _timed()
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    _push(cal_clock)
    cancelled = activity.model_copy(update={"status": "cancelled"})
    event_sync.reconcile(db, uid, cancelled, None)
    db.commit()
    [link] = _links(db, uid)
    assert _label(db, uid, cancelled) == "pending"
    _push(cal_clock)
    assert "[Đã hủy]" in fake.events[(cal_id, link.google_event_id)]["summary"]
    assert _label(db, uid, cancelled) == "synced"


def test_label_of_a_cancelled_activity_without_a_link(cal_env, db, fake) -> None:
    uid = _enabled_user(cal_env, db)
    cancelled = _timed(status="cancelled")
    event_sync.reconcile(db, uid, cancelled, None)
    db.commit()
    assert _links(db, uid) == []
    assert _label(db, uid, cancelled) == "none"


def test_undated_activity_gets_no_link_and_label_none(cal_env, db, fake) -> None:
    uid = _enabled_user(cal_env, db)
    undated = _timed(start_at=None, end_at=None, start_has_time=False)
    event_sync.reconcile(db, uid, undated, None)
    db.commit()
    assert _links(db, uid) == []
    assert _label(db, uid, undated) == "none"
