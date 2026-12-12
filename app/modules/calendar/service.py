"""OAuth connect/disconnect, free/busy sync (publishes UserContextChanged), busy intervals, add-to-calendar link and .ics.

Owner: M7 | Layer: L2 | Status: implemented (T7.6, T7.7)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.9, §7
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.calendar import CalendarConnectionDTO, CalendarInfo, CalendarSyncResult
from app.contracts.common import Interval
from app.contracts.enums import CalendarStatus, IntervalKind
from app.contracts.events import UserContextChanged
from app.core import events, timeutil
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.errors import (
    CalendarAuthExpiredError,
    CalendarNotConfiguredError,
    CalendarUnavailableError,
    NotFoundError,
    ValidationError,
)
from app.db import get_session_factory
from app.models.calendar import CalendarBusyInterval, CalendarConnection, CalendarEventLink
from app.modules.calendar import (
    _tokens,
    event_sync,
    google_client,
    ics,
    links,
    oauth,
    reminder_rules,
)
from app.modules.calendar.busy_status import STALE_CONNECTION_AGE, SYNC_WINDOW
from app.modules.calendar.busy_status import busy_snapshot_covers as busy_snapshot_covers
from app.modules.calendar.event_sync import EventSyncStatus
from app.modules.calendar.reminder_rules import DEFAULT_RULES, ReminderRule

logger = logging.getLogger(__name__)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _can_select_calendars(scopes: list[str]) -> bool:
    return oauth.CALENDAR_LIST_SCOPE in scopes or oauth.READONLY_FALLBACK_SCOPE in scopes


def _has_freebusy_scope(scopes: list[str]) -> bool:
    return oauth.FREEBUSY_SCOPE in scopes or oauth.READONLY_FALLBACK_SCOPE in scopes


def _has_valid_token_key() -> bool:
    try:
        encrypt_secret(b"ok")
    except CalendarNotConfiguredError:
        return False
    return True


# Moved to _tokens.py (event_sync.py needs them too); the old names stay for existing callers/tests.
_maybe_rotate_refresh_token = _tokens.maybe_rotate_refresh_token
_mark_expired = _tokens.mark_expired


def _connection_dto(db: Session, row: CalendarConnection) -> CalendarConnectionDTO:
    count = (
        db.scalar(
            select(func.count())
            .select_from(CalendarBusyInterval)
            .where(CalendarBusyInterval.user_id == row.user_id)
        )
        or 0
    )
    scopes = list(row.scopes or [])
    return CalendarConnectionDTO(
        user_id=row.user_id,
        status=CalendarStatus(row.status),
        calendar_ids=list(row.calendar_ids or []),
        last_synced_at=_as_utc(row.last_synced_at) if row.last_synced_at is not None else None,
        busy_interval_count=int(count),
        can_select_calendars=_can_select_calendars(scopes),
    )


def _require_connection(db: Session, user_id: UUID) -> CalendarConnection:
    row = db.get(CalendarConnection, user_id)
    if row is None or row.status == CalendarStatus.REVOKED.value:
        raise NotFoundError("Bạn chưa kết nối Google Calendar.")
    return row


def _count_intervals(db: Session, user_id: UUID) -> int:
    count = db.scalar(
        select(func.count())
        .select_from(CalendarBusyInterval)
        .where(CalendarBusyInterval.user_id == user_id)
    )
    return int(count or 0)


def _replace_busy_intervals(
    db: Session,
    row: CalendarConnection,
    intervals: list[Interval],
    *,
    synced_at: datetime,
    scopes: list[str] | None = None,
) -> None:
    for item in intervals:
        if _as_utc(item.start) >= _as_utc(item.end):
            raise CalendarUnavailableError("Dữ liệu khoảng bận từ Google không hợp lệ.")
    calendar_ids = list(row.calendar_ids or []) or ["primary"]
    primary_id = "primary" if "primary" in calendar_ids else calendar_ids[0]
    db.execute(delete(CalendarBusyInterval).where(CalendarBusyInterval.user_id == row.user_id))
    for item in intervals:
        db.add(
            CalendarBusyInterval(
                user_id=row.user_id,
                calendar_id=primary_id,
                start_at=_as_utc(item.start),
                end_at=_as_utc(item.end),
            )
        )
    row.status = CalendarStatus.ACTIVE.value
    row.last_synced_at = synced_at
    row.last_error = None
    if scopes:
        row.scopes = scopes
    db.flush()


def _sync_with_client(
    db: Session,
    row: CalendarConnection,
    client: google_client.GoogleCalendarClient,
    *,
    access_token: str | None = None,
    scopes: list[str] | None = None,
) -> CalendarSyncResult:
    now = timeutil.now()
    window_start = now
    window_end = now + SYNC_WINDOW
    existing_count = _count_intervals(db, row.user_id)
    # Plan 6: the app's own CampusQuest calendar never counts as busy time.
    selected_ids = [cid for cid in (row.calendar_ids or ["primary"]) if cid != row.app_calendar_id]

    try:
        if not selected_ids:
            _replace_busy_intervals(db, row, [], synced_at=now, scopes=scopes)
            events.publish(db, UserContextChanged(user_id=row.user_id, reason="calendar"))
            return CalendarSyncResult(
                ok=True,
                interval_count=0,
                window_start=window_start,
                window_end=window_end,
                error_code=None,
            )
        token_to_use = access_token
        effective_scopes = scopes
        if token_to_use is None:
            raw_refresh = decrypt_secret(bytes(row.encrypted_refresh_token)).decode("utf-8")
            refreshed = client.refresh(raw_refresh)
            token_to_use = refreshed.access_token
            effective_scopes = list(refreshed.scopes)
            _maybe_rotate_refresh_token(row, raw_refresh, refreshed.refresh_token)
        intervals = client.free_busy(token_to_use, selected_ids, window_start, window_end)
        _replace_busy_intervals(db, row, intervals, synced_at=now, scopes=effective_scopes)
    except CalendarAuthExpiredError:
        _mark_expired(db, row)
        return CalendarSyncResult(
            ok=False,
            interval_count=existing_count,
            window_start=window_start,
            window_end=window_end,
            error_code=CalendarAuthExpiredError.CODE,
        )
    except (CalendarUnavailableError, CalendarNotConfiguredError) as exc:
        row.last_error = exc.code
        db.flush()
        return CalendarSyncResult(
            ok=False,
            interval_count=existing_count,
            window_start=window_start,
            window_end=window_end,
            error_code=exc.code,
        )

    events.publish(db, UserContextChanged(user_id=row.user_id, reason="calendar"))
    return CalendarSyncResult(
        ok=True,
        interval_count=len(intervals),
        window_start=window_start,
        window_end=window_end,
        error_code=None,
    )


def is_configured() -> bool:
    """Return True if Google Calendar is enabled and configured (including a valid Fernet key)."""
    settings = get_settings()
    if not settings.feature_google_calendar:
        return False
    if not _has_valid_token_key():
        return False
    if settings.google_calendar_mode == "fake":
        return True
    return bool(
        settings.google_oauth_client_id.strip()
        and settings.google_oauth_client_secret.get_secret_value().strip()
        and settings.google_oauth_redirect_uri.strip()
    )


def get_connection(db: Session, user_id: UUID) -> CalendarConnectionDTO | None:
    """Return the user's CalendarConnectionDTO, or None if not connected."""
    row = db.get(CalendarConnection, user_id)
    if row is None or row.status == CalendarStatus.REVOKED.value:
        return None
    return _connection_dto(db, row)


def start_oauth(user_id: UUID) -> tuple[str, str, str]:
    """Start Google OAuth2 with state + PKCE; return ``(authorization_url, state, code_verifier)``."""
    del user_id
    state = oauth.generate_state()
    code_verifier = oauth.generate_code_verifier()
    code_challenge = oauth.make_code_challenge(code_verifier)
    auth_url = google_client.get_client().authorization_url(state, code_challenge)
    return auth_url, state, code_verifier


def start_event_sync_oauth(user_id: UUID) -> tuple[str, str, str]:
    """[service][read] Start the extra consent for writing events; return ``(auth_url, state, code_verifier)``."""
    del user_id
    state = oauth.generate_state()
    code_verifier = oauth.generate_code_verifier()
    code_challenge = oauth.make_code_challenge(code_verifier)
    auth_url = google_client.get_client().authorization_url(
        state, code_challenge, scopes=oauth.EVENT_SYNC_SCOPES
    )
    return auth_url, state, code_verifier


def finish_oauth(
    db: Session,
    user_id: UUID,
    code: str,
    state: str,
    expected_state: str,
    code_verifier: str,
    purpose: str = "connect",
) -> CalendarConnectionDTO:
    """[service][write] Complete the OAuth callback.

    ``purpose="connect"``: store the refresh token and sync busy time once.
    ``purpose="event_sync"``: add the event scope to an existing connection and turn sync on.
    """
    if not oauth.verify_state(state, expected_state):
        raise ValidationError("Phiên xác thực Google Calendar không hợp lệ hoặc đã hết hạn.")
    if not code or not code.strip():
        raise ValidationError("Thiếu mã xác thực từ Google Calendar.")
    if purpose not in oauth.PURPOSES:
        raise ValidationError("Phiên xác thực Google Calendar không hợp lệ hoặc đã hết hạn.")
    if purpose == "event_sync":
        return _finish_event_sync_oauth(db, user_id, code.strip(), code_verifier)

    client = google_client.get_client()
    tokens = client.exchange_code(code.strip(), code_verifier)
    if not _has_freebusy_scope(tokens.scopes):
        try:
            client.revoke(tokens.refresh_token)
        except Exception as exc:
            logger.warning("google calendar scope revoke skipped: %s", type(exc).__name__)
        raise ValidationError(
            "Bạn chưa cấp quyền xem thời gian bận/rảnh của Google Calendar.",
            details={"scope": "missing_freebusy"},
        )
    encrypted = encrypt_secret(tokens.refresh_token.encode("utf-8"))
    now = timeutil.now()

    row = db.get(CalendarConnection, user_id)
    if row is None:
        row = CalendarConnection(
            user_id=user_id,
            provider="google",
            encrypted_refresh_token=encrypted,
            scopes=list(tokens.scopes),
            calendar_ids=["primary"],
            status=CalendarStatus.ACTIVE.value,
            last_synced_at=None,
            last_error=None,
            connected_at=now,
        )
        db.add(row)
    else:
        row.provider = "google"
        row.encrypted_refresh_token = encrypted
        row.scopes = list(tokens.scopes)
        row.calendar_ids = ["primary"]
        row.status = CalendarStatus.ACTIVE.value
        row.last_error = None
        row.connected_at = now
    db.flush()

    result = _sync_with_client(
        db, row, client, access_token=tokens.access_token, scopes=list(tokens.scopes)
    )
    if not result.ok:
        events.publish(db, UserContextChanged(user_id=user_id, reason="calendar"))
    return _connection_dto(db, row)


def _finish_event_sync_oauth(
    db: Session, user_id: UUID, code: str, code_verifier: str
) -> CalendarConnectionDTO:
    row = db.get(CalendarConnection, user_id)
    if row is None or row.status == CalendarStatus.REVOKED.value:
        raise ValidationError("Hãy kết nối Google Calendar trước.")
    client = google_client.get_client()
    tokens = client.exchange_code(code, code_verifier)
    if oauth.EVENTS_SCOPE not in tokens.scopes:
        # No revoke here: it would also cancel the free/busy permission the student already gave.
        raise ValidationError(
            "Bạn chưa cấp quyền để CampusQuest tạo lịch riêng trong Google Calendar.",
            details={"scope": "missing_events"},
        )
    row.encrypted_refresh_token = encrypt_secret(tokens.refresh_token.encode("utf-8"))
    row.scopes = list(tokens.scopes)
    row.status = CalendarStatus.ACTIVE.value
    row.last_error = None
    db.flush()
    enable_event_sync(db, user_id, _access_token=tokens.access_token)
    return _connection_dto(db, row)


def has_event_sync_scope(db: Session, user_id: UUID) -> bool:
    """[service][read] True when the student has granted the scope to write the CampusQuest calendar."""
    row = db.get(CalendarConnection, user_id)
    if row is None or row.status == CalendarStatus.REVOKED.value:
        return False
    return oauth.EVENTS_SCOPE in list(row.scopes or [])


def enable_event_sync(db: Session, user_id: UUID, *, _access_token: str | None = None) -> None:
    """[service][write] Turn automatic sync on; create the CampusQuest calendar once if needed.

    The only Google call made inside a request; it is a deliberate action by the student.
    """
    row = _require_connection(db, user_id)
    if row.status == CalendarStatus.EXPIRED.value:
        raise CalendarAuthExpiredError()
    if oauth.EVENTS_SCOPE not in list(row.scopes or []):
        raise ValidationError(
            "Bạn chưa cấp quyền để CampusQuest tạo lịch riêng trong Google Calendar.",
            details={"scope": "missing_events"},
        )
    if row.app_calendar_id is None:
        client = google_client.get_client()
        try:
            token = _access_token
            if token is None:
                raw_refresh = _tokens.decrypt_refresh_token(row)
                refreshed = client.refresh(raw_refresh)
                _tokens.maybe_rotate_refresh_token(row, raw_refresh, refreshed.refresh_token)
                token = refreshed.access_token
            row.app_calendar_id = client.create_calendar(
                token, event_sync.APP_CALENDAR_NAME, event_sync.TIME_ZONE
            )
        except CalendarAuthExpiredError:
            _mark_expired(db, row)
            raise
        except (CalendarUnavailableError, CalendarNotConfiguredError) as exc:
            logger.warning("create app calendar failed: %s", type(exc).__name__)
            raise ValidationError(
                "Chưa tạo được lịch CampusQuest trên Google Calendar. Hãy thử lại sau."
            ) from exc
    row.event_sync_enabled = True
    row.event_sync_error = None
    db.flush()


def _delete_app_calendar(row: CalendarConnection) -> bool:
    """Best effort: delete the CampusQuest calendar at Google. Returns False on any failure."""
    calendar_id = row.app_calendar_id
    if not calendar_id:
        return True
    client = google_client.get_client()
    try:
        raw_refresh = _tokens.decrypt_refresh_token(row)
        refreshed = client.refresh(raw_refresh)
        _tokens.maybe_rotate_refresh_token(row, raw_refresh, refreshed.refresh_token)
        client.delete_calendar(refreshed.access_token, calendar_id)
    except Exception as exc:
        logger.warning("delete app calendar skipped: %s", type(exc).__name__)
        return False
    return True


def disable_event_sync(db: Session, user_id: UUID, *, delete_calendar: bool) -> bool:
    """[service][write] Turn sync off and drop the queue. False = the calendar could not be deleted."""
    row = db.get(CalendarConnection, user_id)
    if row is None:
        return True
    row.event_sync_enabled = False
    row.event_sync_error = None
    db.execute(delete(CalendarEventLink).where(CalendarEventLink.user_id == user_id))
    ok = True
    if delete_calendar and row.app_calendar_id:
        ok = _delete_app_calendar(row)
        if ok:
            row.app_calendar_id = None
    db.flush()
    return ok


def get_event_sync_status(db: Session, user_id: UUID) -> EventSyncStatus | None:
    """[service][read] Sync state and counters for the student, or None when not connected."""
    row = db.get(CalendarConnection, user_id)
    if row is None or row.status == CalendarStatus.REVOKED.value:
        return None
    return event_sync.build_status(db, row)


def event_sync_user_ids(db: Session, user_ids: Sequence[UUID]) -> set[UUID]:
    """[service][read] Which of ``user_ids`` have automatic sync on (one query)."""
    if not user_ids:
        return set()
    return set(
        db.scalars(
            select(CalendarConnection.user_id).where(
                CalendarConnection.user_id.in_(list(user_ids)),
                CalendarConnection.event_sync_enabled.is_(True),
                CalendarConnection.status == CalendarStatus.ACTIVE.value,
            )
        ).all()
    )


def is_event_sync_active(db: Session, user_id: UUID) -> bool:
    """[service][read] True when this student's automatic sync is on and working."""
    return user_id in event_sync_user_ids(db, [user_id])


ActivitySyncLabel = Literal["off", "none", "pending", "synced", "user_deleted"]


def get_activity_sync_label(db: Session, user_id: UUID, activity_id: UUID) -> ActivitySyncLabel:
    """[service][read] How this activity stands in the student's CampusQuest calendar."""
    states = event_sync.activity_link_states(db, user_id, activity_id)
    if not states:
        return "none" if is_event_sync_active(db, user_id) else "off"
    if event_sync.STATE_PENDING_UPSERT in states:
        return "pending"
    if event_sync.STATE_SYNCED in states:
        return "synced"
    return "user_deleted"


def reminder_fallbacks(
    db: Session, user_id: UUID, activity: ActivityDTO, session_ids: Sequence[UUID] | None
) -> list[event_sync.ReminderFallback]:
    """[service][read] Events of this activity whose reminders fell back to the defaults (Plan 7c).

    Empty when automatic sync is not active or the student uses the default reminders.
    """
    if not is_event_sync_active(db, user_id):
        return []
    return event_sync.default_fallbacks(activity, session_ids, get_reminder_rules(db, user_id))


def get_reminder_rules(db: Session, user_id: UUID) -> tuple[ReminderRule, ...]:
    """[service][read] The student's reminder rules; the defaults when none were saved or not connected."""
    row = db.get(CalendarConnection, user_id)
    return reminder_rules.load_rules(row.reminder_rules if row is not None else None)


def is_default_reminder_rules(db: Session, user_id: UUID) -> bool:
    """[service][read] True when the student still uses the default reminders."""
    return get_reminder_rules(db, user_id) == DEFAULT_RULES


def set_reminder_rules(db: Session, user_id: UUID, rules: Sequence[ReminderRule] | None) -> None:
    """[service][write] Save the reminder rules (``None`` = back to default). No Google call, no commit.

    Raises NotFoundError when not connected, ValidationError for 0 or more than 5 rules or duplicates.
    The caller re-queues the upcoming events (``reconcile_activity_events``) afterwards.
    """
    row = _require_connection(db, user_id)
    if rules is None:
        row.reminder_rules = None
        db.flush()
        return
    chosen = tuple(rules)
    if not 1 <= len(chosen) <= reminder_rules.MAX_RULES:
        raise ValidationError(f"Chọn từ 1 đến {reminder_rules.MAX_RULES} mốc nhắc.")
    if len(set(chosen)) != len(chosen):
        raise ValidationError("Các mốc nhắc bị trùng nhau.")
    row.reminder_rules = reminder_rules.dump_rules(chosen)
    db.flush()


def reconcile_activity_events(
    db: Session, user_id: UUID, activity: ActivityDTO, session_ids: Sequence[UUID] | None
) -> None:
    """[service][write] Record the events the student should have for this activity (no Google call)."""
    event_sync.reconcile(db, user_id, activity, session_ids)


def remove_activity_events(db: Session, user_id: UUID, activity_id: UUID) -> None:
    """[service][write] Queue deletion of the student's events for this activity (no Google call)."""
    event_sync.remove(db, user_id, activity_id)


def push_pending_events(now: datetime, *, user_id: UUID | None = None, limit: int = 200) -> int:
    """[service][write] Send queued events to Google (own sessions, never raises); returns rows handled."""
    if not is_configured():
        return 0
    return event_sync.push_pending(now, user_id=user_id, limit=limit)


def retry_event_sync(db: Session, user_id: UUID) -> None:
    """[service][write] Make queued events due now and clear the failure flag."""
    event_sync.retry(db, user_id)


def list_calendars(db: Session, user_id: UUID) -> list[CalendarInfo]:
    """List selectable calendars for the user (falls back to ``primary`` if list scope was not granted)."""
    row = _require_connection(db, user_id)
    if row.status == CalendarStatus.EXPIRED.value:
        raise CalendarAuthExpiredError()
    scopes = list(row.scopes or [])
    if not _can_select_calendars(scopes):
        return [CalendarInfo(id="primary", name="Lịch chính", primary=True)]

    client = google_client.get_client()
    try:
        raw_refresh = decrypt_secret(bytes(row.encrypted_refresh_token)).decode("utf-8")
        tokens = client.refresh(raw_refresh)
        if _maybe_rotate_refresh_token(row, raw_refresh, tokens.refresh_token):
            db.flush()
        items = client.list_calendars(tokens.access_token)
        return [item for item in items if item.id != row.app_calendar_id]
    except CalendarAuthExpiredError:
        _mark_expired(db, row)
        raise


def select_calendars(db: Session, user_id: UUID, calendar_ids: list[str]) -> CalendarConnectionDTO:
    """Persist selected calendar IDs and immediately re-sync busy intervals."""
    deduped = list(dict.fromkeys(cid.strip() for cid in calendar_ids if cid and cid.strip()))
    if not deduped:
        raise ValidationError(
            "Hãy chọn ít nhất một lịch Google.",
            details={"calendar_ids": "Chọn ít nhất một lịch."},
        )

    row = _require_connection(db, user_id)
    if row.status == CalendarStatus.EXPIRED.value:
        raise CalendarAuthExpiredError()
    if row.app_calendar_id and row.app_calendar_id in deduped:
        raise ValidationError(
            "Lịch CampusQuest do ứng dụng tạo, không dùng để tính giờ bận.",
            details={"calendar_ids": "Không chọn lịch CampusQuest."},
        )

    scopes = list(row.scopes or [])
    if _can_select_calendars(scopes):
        available = list_calendars(db, user_id)
        allowed = {item.id for item in available}
        primary_ids = {item.id for item in available if item.primary}
        if primary_ids:
            allowed.add("primary")
        if allowed and not set(deduped) <= allowed:
            raise ValidationError(
                "Có lịch không hợp lệ trong lựa chọn của bạn.",
                details={"calendar_ids": "Lịch không thuộc danh sách của tài khoản."},
            )
        normalized = list(
            dict.fromkeys("primary" if cid in primary_ids else cid for cid in deduped)
        )
    elif deduped != ["primary"]:
        raise ValidationError(
            "Tài khoản chưa cấp quyền chọn nhiều lịch; chỉ dùng lịch chính.",
            details={"calendar_ids": "Chỉ hỗ trợ lịch chính."},
        )
    else:
        normalized = deduped

    previous_ids = list(row.calendar_ids or [])
    row.calendar_ids = normalized
    db.flush()

    sync_result = sync_busy_intervals(db, user_id)
    if not sync_result.ok:
        row.calendar_ids = previous_ids
        db.flush()
        if sync_result.error_code == CalendarAuthExpiredError.CODE:
            raise CalendarAuthExpiredError()
        raise CalendarUnavailableError(
            "Không thể đồng bộ lịch Google lúc này; lựa chọn cũ được giữ lại."
        )
    return _connection_dto(db, row)


def sync_busy_intervals(db: Session, user_id: UUID) -> CalendarSyncResult:
    """Refresh access token and replace stored busy intervals for ``now -> +60 days``."""
    row = _require_connection(db, user_id)
    client = google_client.get_client()
    return _sync_with_client(db, row, client)


def list_busy_intervals(
    db: Session, user_id: UUID, start: datetime, end: datetime
) -> list[Interval]:
    """Return stored Google busy intervals for ``user_id`` overlapping ``[start, end)``."""
    start_utc = _as_utc(start)
    end_utc = _as_utc(end)
    if end_utc <= start_utc:
        return []
    rows = db.scalars(
        select(CalendarBusyInterval)
        .where(
            CalendarBusyInterval.user_id == user_id,
            CalendarBusyInterval.start_at < end_utc,
            CalendarBusyInterval.end_at > start_utc,
        )
        .order_by(CalendarBusyInterval.start_at, CalendarBusyInterval.end_at)
    ).all()
    return [
        Interval(
            start=_as_utc(item.start_at),
            end=_as_utc(item.end_at),
            kind=IntervalKind.GOOGLE,
            label=None,
        )
        for item in rows
    ]


def disconnect(db: Session, user_id: UUID, *, delete_calendar: bool = False) -> None:
    """[service][write] Revoke token at Google (best effort), delete connection, links and busy intervals.

    ``delete_calendar=True`` first tries to delete the CampusQuest calendar at Google as well.
    """
    row = db.get(CalendarConnection, user_id)
    if row is None:
        return
    if delete_calendar and row.app_calendar_id:
        _delete_app_calendar(row)
    try:
        raw_refresh = decrypt_secret(bytes(row.encrypted_refresh_token)).decode("utf-8")
        google_client.get_client().revoke(raw_refresh)
    except Exception as exc:
        logger.warning("google calendar revoke skipped: %s", type(exc).__name__)
    db.execute(delete(CalendarBusyInterval).where(CalendarBusyInterval.user_id == user_id))
    # No reliance on ON DELETE CASCADE (SQLite tests do not enable foreign keys).
    db.execute(delete(CalendarEventLink).where(CalendarEventLink.user_id == user_id))
    db.delete(row)
    db.flush()
    events.publish(db, UserContextChanged(user_id=user_id, reason="calendar"))


def sync_stale_connections(now: datetime) -> int:
    """Start-up catch-up: sync active connections whose ``last_synced_at`` is older than 24 h."""
    if not is_configured():
        return 0
    cutoff = _as_utc(now) - STALE_CONNECTION_AGE
    factory = get_session_factory()
    with factory() as db:
        stale_user_ids = list(
            db.scalars(
                select(CalendarConnection.user_id).where(
                    CalendarConnection.status == CalendarStatus.ACTIVE.value,
                    (
                        CalendarConnection.last_synced_at.is_(None)
                        | (CalendarConnection.last_synced_at < cutoff)
                    ),
                )
            ).all()
        )
    synced = 0
    for uid in stale_user_ids:
        try:
            with factory() as db:
                result = sync_busy_intervals(db, uid)
                db.commit()
                if result.ok:
                    synced += 1
        except Exception as exc:
            logger.warning("stale calendar sync failed: %s", type(exc).__name__)
    return synced


def google_calendar_link(
    activity: ActivityDTO, session: SessionDTO | None, activity_url: str
) -> str | None:
    """Build a pre-filled Google Calendar 'create event' URL, or None if time is unknown."""
    return links.google_calendar_link(activity, session, activity_url)


def build_ics(activity: ActivityDTO, sessions: list[SessionDTO], activity_url: str) -> str:
    """Build an ``.ics`` iCalendar payload for ``activity`` and ``sessions``."""
    return ics.build_ics(activity, sessions, activity_url)
