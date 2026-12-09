"""Service tests for M7 Google Calendar: Fernet storage, sync replacement, expiry, disconnect, M8 hook."""

from __future__ import annotations

from datetime import UTC, timedelta

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.contracts.calendar import CalendarInfo
from app.contracts.common import Interval
from app.contracts.enums import CalendarStatus, ConflictStatus, IntervalKind
from app.contracts.events import UserContextChanged
from app.core import events
from app.core.crypto import decrypt_secret
from app.core.errors import CalendarAuthExpiredError, CalendarUnavailableError, ValidationError
from app.models.calendar import CalendarBusyInterval, CalendarConnection, CalendarEventLink
from app.modules.calendar import google_client, oauth, service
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


def test_is_configured_requires_valid_fernet_key_and_real_oauth_settings(
    cal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    valid_key = get_settings().calendar_token_key.get_secret_value()
    assert service.is_configured() is True

    monkeypatch.setenv("CALENDAR_TOKEN_KEY", "")
    get_settings.cache_clear()
    assert service.is_configured() is False

    monkeypatch.setenv("CALENDAR_TOKEN_KEY", "not-a-valid-fernet-key")
    get_settings.cache_clear()
    assert service.is_configured() is False

    monkeypatch.setenv("GOOGLE_CALENDAR_MODE", "real")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "csec")
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "http://localhost:8000/calendar/oauth/callback")
    get_settings.cache_clear()
    assert service.is_configured() is False

    monkeypatch.setenv("CALENDAR_TOKEN_KEY", valid_key)
    get_settings.cache_clear()
    assert service.is_configured() is True

    monkeypatch.setenv("CALENDAR_TOKEN_KEY", "")
    get_settings.cache_clear()
    assert service.sync_stale_connections(vn(2026, 11, 15, 9, 0).astimezone(UTC)) == 0


def test_finish_oauth_rejects_missing_freebusy_scope_and_revokes(cal_env, db) -> None:
    uid = cal_env.user()
    fake = google_client.FakeGoogleClient()
    google_client.set_client(fake)
    _, state, verifier = service.start_oauth(uid)
    with pytest.raises(ValidationError) as caught:
        service.finish_oauth(db, uid, "no_freebusy", state, state, verifier)
    assert caught.value.details == {"scope": "missing_freebusy"}
    assert fake.revoked_tokens == ["fake-refresh-token"]
    assert db.get(CalendarConnection, uid) is None


def test_refresh_without_scopes_preserves_freebusy_only_permission(cal_env, db) -> None:
    uid = cal_env.user()

    class FreeBusyOnlyClient(google_client.FakeGoogleClient):
        def exchange_code(self, code: str, code_verifier: str) -> google_client.GoogleTokens:
            del code, code_verifier
            return google_client.GoogleTokens(
                refresh_token="ref-fb-only",
                access_token="acc-1",
                scopes=[oauth.FREEBUSY_SCOPE],
                expires_at=vn(2026, 11, 12, 10, 0).astimezone(UTC),
            )

        def refresh(self, refresh_token: str) -> google_client.GoogleTokens:
            return google_client.GoogleTokens(
                refresh_token=refresh_token,
                access_token="acc-2",
                scopes=[],
                expires_at=vn(2026, 11, 12, 11, 0).astimezone(UTC),
            )

    google_client.set_client(FreeBusyOnlyClient())
    _, state, verifier = service.start_oauth(uid)
    conn = service.finish_oauth(db, uid, "fb-only", state, state, verifier)
    assert conn.can_select_calendars is False

    synced = service.sync_busy_intervals(db, uid)
    assert synced.ok is True
    after = service.get_connection(db, uid)
    assert after is not None and after.can_select_calendars is False


def test_select_calendars_normalizes_primary_email_and_list_persists_rotation(cal_env, db) -> None:
    uid = cal_env.user()

    class PrimaryEmailClient(google_client.FakeGoogleClient):
        def refresh(self, refresh_token: str) -> google_client.GoogleTokens:
            return google_client.GoogleTokens(
                refresh_token="rotated-refresh-token",
                access_token="acc-rotated",
                scopes=list(oauth.SCOPES),
                expires_at=vn(2026, 11, 12, 10, 0).astimezone(UTC),
            )

        def list_calendars(self, access_token: str) -> list[CalendarInfo]:
            del access_token
            return [
                CalendarInfo(id="sv.secret@gmail.com", name="Chính", primary=True),
                CalendarInfo(id="hk3@group.calendar.google.com", name="HK3", primary=False),
            ]

        def free_busy(self, access_token, calendar_ids, start, end):
            del access_token, start, end
            assert calendar_ids == ["primary", "hk3@group.calendar.google.com"]
            return [
                Interval(
                    start=vn(2026, 11, 20, 8, 0).astimezone(UTC),
                    end=vn(2026, 11, 20, 9, 0).astimezone(UTC),
                    kind=IntervalKind.GOOGLE,
                )
            ]

    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)

    google_client.set_client(PrimaryEmailClient())
    listed = service.list_calendars(db, uid)
    assert [c.id for c in listed] == ["sv.secret@gmail.com", "hk3@group.calendar.google.com"]
    row = db.get(CalendarConnection, uid)
    assert row is not None
    assert decrypt_secret(bytes(row.encrypted_refresh_token)) == b"rotated-refresh-token"

    updated = service.select_calendars(
        db, uid, ["sv.secret@gmail.com", "hk3@group.calendar.google.com"]
    )
    assert updated.calendar_ids == ["primary", "hk3@group.calendar.google.com"]
    intervals = db.scalars(
        select(CalendarBusyInterval).where(CalendarBusyInterval.user_id == uid)
    ).all()
    assert len(intervals) == 1
    assert intervals[0].calendar_id == "primary"
    assert timedelta(minutes=60) == intervals[0].end_at - intervals[0].start_at


APP_CAL = "cq-fake-1@group.calendar.google.com"


class _RecordingClient(google_client.FakeGoogleClient):
    def __init__(self) -> None:
        super().__init__()
        self.free_busy_ids: list[list[str]] = []

    def list_calendars(self, access_token: str) -> list[CalendarInfo]:
        del access_token
        return [
            CalendarInfo(id="primary", name="Chính", primary=True),
            CalendarInfo(id=APP_CAL, name="CampusQuest", primary=False),
        ]

    def free_busy(self, access_token, calendar_ids, start, end):
        self.free_busy_ids.append(list(calendar_ids))
        return super().free_busy(access_token, calendar_ids, start, end)


def _connect_with_app_calendar(cal_env, db):
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    row = db.get(CalendarConnection, uid)
    row.app_calendar_id = APP_CAL
    row.calendar_ids = ["primary", APP_CAL]
    db.flush()
    return uid, row


def test_sync_excludes_app_calendar_from_free_busy(cal_env, db) -> None:
    uid, _ = _connect_with_app_calendar(cal_env, db)
    client = _RecordingClient()
    google_client.set_client(client)
    assert service.sync_busy_intervals(db, uid).ok is True
    assert client.free_busy_ids == [["primary"]]


def test_sync_with_only_app_calendar_is_ok_with_no_intervals(cal_env, db) -> None:
    uid, row = _connect_with_app_calendar(cal_env, db)
    row.calendar_ids = [APP_CAL]
    db.flush()
    client = _RecordingClient()
    google_client.set_client(client)
    result = service.sync_busy_intervals(db, uid)
    assert result.ok is True and result.interval_count == 0
    assert client.free_busy_ids == []
    assert db.query(CalendarBusyInterval).filter_by(user_id=uid).count() == 0


def test_list_calendars_hides_app_calendar_and_select_rejects_it(cal_env, db) -> None:
    uid, _ = _connect_with_app_calendar(cal_env, db)
    google_client.set_client(_RecordingClient())
    assert [c.id for c in service.list_calendars(db, uid)] == ["primary"]
    with pytest.raises(ValidationError):
        service.select_calendars(db, uid, [APP_CAL])
    with pytest.raises(ValidationError):
        service.select_calendars(db, uid, ["primary", APP_CAL])


def test_reconnect_keeps_event_sync_settings_and_disconnect_deletes_links(cal_env, db) -> None:
    uid, row = _connect_with_app_calendar(cal_env, db)
    row.event_sync_enabled = True
    db.add(
        CalendarEventLink(
            user_id=uid,
            activity_id=uid,
            session_key="-",
            google_event_id="a" * 52,
            state="synced",
        )
    )
    db.flush()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    db.refresh(row)
    assert row.event_sync_enabled is True and row.app_calendar_id == APP_CAL
    assert row.calendar_ids == ["primary"]

    service.disconnect(db, uid)
    assert db.query(CalendarEventLink).filter_by(user_id=uid).count() == 0
    assert db.get(CalendarConnection, uid) is None
