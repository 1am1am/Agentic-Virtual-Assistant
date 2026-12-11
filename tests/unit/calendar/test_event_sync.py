"""Plan 6 F3: event body, reconcile, push loop, enable/disable and the OAuth purpose."""

from __future__ import annotations

import json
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


# ------------------------------------------------------------------ change e-mail (option 1)


def _pushed_event(cal_env, db, cal_clock):
    """A student with one event already at Google. Returns ``(uid, cal_id, activity, event_id)``."""
    uid = _enabled_user(cal_env, db)
    cal_id = db.get(CalendarConnection, uid).app_calendar_id
    activity = _timed()
    event_sync.reconcile(db, uid, activity, None)
    db.commit()
    _push(cal_clock)
    [link] = _links(db, uid)
    return uid, cal_id, activity, link.google_event_id


def _moved(activity, **over: Any):
    data: dict[str, Any] = {
        "id": activity.id,
        "start_at": vn(2026, 11, 20, 14),
        "end_at": vn(2026, 11, 20, 16),
    }
    data.update(over)
    return _timed(**data)


def _change(db, uid, activity) -> None:
    event_sync.reconcile(db, uid, activity, None)
    db.commit()


def test_new_event_is_inserted_without_an_email(cal_env, db, fake, cal_clock) -> None:
    uid, cal_id, _, event_id = _pushed_event(cal_env, db, cal_clock)
    assert fake.update_modes == []
    assert "attendees" not in fake.events[(cal_id, event_id)]


def test_time_change_is_emailed_once_through_the_attendee(cal_env, db, fake, cal_clock) -> None:
    uid, cal_id, activity, event_id = _pushed_event(cal_env, db, cal_clock)
    _change(db, uid, _moved(activity))
    _push(cal_clock)
    assert fake.update_modes == [(event_id, "all")]
    event = fake.events[(cal_id, event_id)]
    assert event["attendees"] == [{"email": google_client.FAKE_PRIMARY_EMAIL}]
    assert event_sync.NOTIFY_KEY not in json.dumps(event)  # the flag never reaches Google
    [link] = _links(db, uid)
    assert link.state == event_sync.STATE_SYNCED
    assert not event_sync.wants_email(link.body)
    # the address is never stored, only sent
    assert "attendees" not in link.body
    assert google_client.FAKE_PRIMARY_EMAIL not in json.dumps(link.body)
    before = len(fake.calls)
    _change(db, uid, _moved(activity))
    assert _push(cal_clock) == 0 and len(fake.calls) == before


def test_title_fix_after_the_email_is_pushed_silently(cal_env, db, fake, cal_clock) -> None:
    uid, _, activity, event_id = _pushed_event(cal_env, db, cal_clock)
    _change(db, uid, _moved(activity))
    _push(cal_clock)
    _change(db, uid, _moved(activity, title="Tên mới"))
    _push(cal_clock)
    assert fake.update_modes == [(event_id, "all"), (event_id, None)]


def test_flag_survives_a_resync_before_the_push_and_sends_one_email(
    cal_env, db, fake, cal_clock
) -> None:
    uid, cal_id, activity, event_id = _pushed_event(cal_env, db, cal_clock)
    _change(db, uid, _moved(activity))  # not pushed yet
    _change(db, uid, _moved(activity, title="Tên mới"))  # another re-sync, no new time change
    _push(cal_clock)
    assert fake.update_modes == [(event_id, "all")]
    assert "Tên mới" in fake.events[(cal_id, event_id)]["summary"]


def test_cancellation_is_emailed_once(cal_env, db, fake, cal_clock) -> None:
    uid, cal_id, activity, event_id = _pushed_event(cal_env, db, cal_clock)
    cancelled = _timed(id=activity.id, status="cancelled")
    _change(db, uid, cancelled)
    _push(cal_clock)
    assert fake.update_modes == [(event_id, "all")]
    assert fake.events[(cal_id, event_id)]["summary"].startswith("[Đã hủy] ")
    _change(db, uid, cancelled)
    assert _push(cal_clock) == 0
    assert len(fake.update_modes) == 1


def test_switched_off_config_patches_silently(cal_env, db, fake, cal_clock, monkeypatch) -> None:
    monkeypatch.setattr(
        event_sync, "CHANGE_EMAIL", event_sync.ChangeEmailConfig(enabled=False, send_updates="all")
    )
    uid, cal_id, activity, event_id = _pushed_event(cal_env, db, cal_clock)
    _change(db, uid, _moved(activity))
    _push(cal_clock)
    assert fake.update_modes == [(event_id, None)]
    assert "attendees" not in fake.events[(cal_id, event_id)]
    assert _links(db, uid)[0].state == event_sync.STATE_SYNCED


class _RefusesAttendee(google_client.FakeGoogleClient):
    """Google answers an error as soon as the patch asks to send updates."""

    def patch_event(self, access_token, calendar_id, event_id, body, *, send_updates=None):
        if send_updates is not None:
            raise CalendarUnavailableError()
        return super().patch_event(access_token, calendar_id, event_id, body)


class _NoAddress(google_client.FakeGoogleClient):
    def primary_calendar_email(self, access_token: str) -> str | None:
        return None


@pytest.mark.parametrize("client_class", [_RefusesAttendee, _NoAddress])
def test_change_is_never_lost_when_the_email_is_not_possible(
    client_class, cal_env, db, cal_clock, monkeypatch
) -> None:
    client = client_class()
    google_client.set_client(client)
    monkeypatch.setattr(event_sync, "get_session_factory", lambda: cal_env.factory)
    uid, cal_id, activity, event_id = _pushed_event(cal_env, db, cal_clock)
    _change(db, uid, _moved(activity))
    _push(cal_clock)
    event = client.events[(cal_id, event_id)]
    assert event["start"]["dateTime"] == "2026-11-20T07:00:00Z"
    assert "attendees" not in event
    assert client.update_modes == [(event_id, None)]
    [link] = _links(db, uid)
    assert link.state == event_sync.STATE_SYNCED and link.attempts == 0
    assert not event_sync.wants_email(link.body)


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
