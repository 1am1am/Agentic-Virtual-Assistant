"""Service tests for M7 Google Calendar: Fernet storage, sync replacement, expiry, disconnect, M8 hook."""

from __future__ import annotations

from datetime import UTC

import pytest
from sqlalchemy import select

from app.contracts.common import Interval
from app.contracts.enums import CalendarStatus, ConflictStatus, IntervalKind
from app.contracts.events import UserContextChanged
from app.core import events
from app.core.errors import CalendarAuthExpiredError, CalendarUnavailableError, ValidationError
from app.models.calendar import CalendarBusyInterval, CalendarConnection
from app.modules.calendar import google_client, service
from app.modules.profile import integrations as profile_integrations
from app.modules.profile import service as profile_service
from tests.unit.calendar.conftest import make_activity, vn


def _queued(db) -> list[UserContextChanged]:
    return [
        getattr(item, "event", item)
        for item in db.info.get("events", [])
        if isinstance(getattr(item, "event", item), UserContextChanged)
    ]


def test_connect_stores_encrypted_token_and_syncs_busy_intervals(cal_env, db) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    conn = service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    assert conn.status == CalendarStatus.ACTIVE
    assert conn.calendar_ids == ["primary"]
    assert conn.busy_interval_count > 0
    assert conn.can_select_calendars is True

    row = db.get(CalendarConnection, uid)
    assert row is not None
    assert b"fake-refresh-token" not in row.encrypted_refresh_token
    assert any(e.user_id == uid and e.reason == "calendar" for e in _queued(db))

    intervals = service.list_busy_intervals(db, uid, vn(2026, 11, 12, 0, 0), vn(2026, 12, 31, 0, 0))
    assert all(i.kind == IntervalKind.GOOGLE and i.label is None for i in intervals)


def test_sync_replaces_rows_and_preserves_on_failure(cal_env, db) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    initial_count = db.query(CalendarBusyInterval).filter_by(user_id=uid).count()
    assert initial_count > 0

    class CustomClient(google_client.FakeGoogleClient):
        def __init__(self, fail: bool = False):
            super().__init__()
            self.fail = fail

        def free_busy(self, access_token, calendar_ids, start, end):
            if self.fail:
                raise CalendarUnavailableError()
            return [
                Interval(
                    start=vn(2026, 11, 20, 8, 0).astimezone(UTC),
                    end=vn(2026, 11, 20, 9, 30).astimezone(UTC),
                    kind=IntervalKind.GOOGLE,
                )
            ]

    google_client.set_client(CustomClient(fail=False))
    res = service.sync_busy_intervals(db, uid)
    assert res.ok is True and res.interval_count == 1
    assert db.query(CalendarBusyInterval).filter_by(user_id=uid).count() == 1

    google_client.set_client(CustomClient(fail=True))
    res_fail = service.sync_busy_intervals(db, uid)
    assert res_fail.ok is False and res_fail.error_code == "CALENDAR_UNAVAILABLE"
    assert db.query(CalendarBusyInterval).filter_by(user_id=uid).count() == 1


def test_expired_token_marks_connection_expired_and_keeps_old_intervals(cal_env, db) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)

    class ExpiredClient(google_client.FakeGoogleClient):
        def refresh(self, refresh_token: str):
            raise CalendarAuthExpiredError()

    google_client.set_client(ExpiredClient())
    result = service.sync_busy_intervals(db, uid)
    assert result.ok is False and result.error_code == "CALENDAR_AUTH_EXPIRED"
    conn = service.get_connection(db, uid)
    assert conn is not None and conn.status == CalendarStatus.EXPIRED
    assert conn.busy_interval_count > 0


def test_select_calendars_validates_and_disconnect_deletes_everything(cal_env, db) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)

    with pytest.raises(ValidationError):
        service.select_calendars(db, uid, [])
    with pytest.raises(ValidationError):
        service.select_calendars(db, uid, ["not-a-calendar"])

    updated = service.select_calendars(db, uid, ["hoc-tap@group.calendar.google.com"])
    assert updated.calendar_ids == ["hoc-tap@group.calendar.google.com"]
    assert updated.busy_interval_count > 0

    fake = google_client.FakeGoogleClient()
    google_client.set_client(fake)
    service.disconnect(db, uid)
    assert fake.revoked_tokens == ["fake-refresh-token"]
    assert service.get_connection(db, uid) is None
    assert db.scalars(select(CalendarBusyInterval)).all() == []


def test_sync_stale_connections_syncs_only_stale_active_rows(
    cal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "get_session_factory", lambda: cal_env.factory)
    u_stale = cal_env.user()
    u_fresh = cal_env.user()
    with cal_env.session() as db:
        _, s1, v1 = service.start_oauth(u_stale)
        service.finish_oauth(db, u_stale, "fake-code", s1, s1, v1)
        _, s2, v2 = service.start_oauth(u_fresh)
        service.finish_oauth(db, u_fresh, "fake-code", s2, s2, v2)
        db.get(CalendarConnection, u_stale).last_synced_at = vn(2026, 11, 10, 8, 0).astimezone(UTC)
        db.commit()

    synced = service.sync_stale_connections(vn(2026, 11, 12, 9, 0).astimezone(UTC))
    assert synced == 1


def test_profile_conflict_uses_real_google_intervals_end_to_end(cal_env, db) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    db.commit()

    # S9: Saturday 07:30-11:00 overlaps FakeGoogleClient Saturday 07:00-12:00 block on primary
    assert profile_integrations.google_connected(db, uid) is True
    act = make_activity(
        title="Ngày hội Hiến máu",
        start_at=vn(2026, 11, 21, 7, 30).astimezone(UTC),
        start_has_time=True,
        end_at=vn(2026, 11, 21, 11, 0).astimezone(UTC),
    )
    conflict = profile_service.check_conflict(db, uid, act)
    assert conflict.status == ConflictStatus.CONFLICT
    assert "Lịch Google" in conflict.message_vi

    # Events dispatched after commit only
    seen: list[UserContextChanged] = []
    events.subscribe(UserContextChanged, seen.append)
    try:
        service.disconnect(db, uid)
        assert seen == []
        db.commit()
        assert [e.reason for e in seen] == ["calendar"]
    finally:
        events.clear_subscribers()
