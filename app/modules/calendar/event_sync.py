"""Automatic sync of tracked activities into the CampusQuest calendar the app created (Plan 6).

Owner: M7 (written by M8) | Layer: L2 | Status: implemented (Plan 6 F3)
Three parts: pure event building, reconcile (writes the wanted state, never calls Google), and the
push loop (calls Google, opens its own session). Private to this module; service.py is the entry.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.enums import ActivityStatus, CalendarStatus
from app.core.errors import (
    CalendarAuthExpiredError,
    CalendarNotConfiguredError,
    CalendarUnavailableError,
)
from app.core.timeutil import to_local
from app.db import get_session_factory
from app.models.calendar import CalendarConnection, CalendarEventLink
from app.modules.calendar import _tokens, google_client, links, oauth

logger = logging.getLogger(__name__)

STATE_PENDING_UPSERT = "pending_upsert"
STATE_PENDING_DELETE = "pending_delete"
STATE_SYNCED = "synced"
STATE_USER_DELETED = "user_deleted"
_PENDING_STATES = (STATE_PENDING_UPSERT, STATE_PENDING_DELETE)

APP_CALENDAR_NAME = "CampusQuest"
TIME_ZONE = "Asia/Ho_Chi_Minh"
POSTPONED_NOTE_VI = "⚠ Ban tổ chức đã tạm hoãn hoạt động, đang chờ lịch mới."
MAX_ATTEMPTS = 8
BATCH_PER_USER = 50
MAX_BACKOFF = timedelta(hours=6)
NO_SESSION_KEY = "-"

ERROR_UNAVAILABLE = "unavailable"
ERROR_RATE_LIMITED = "rate_limited"
ERROR_APP_CALENDAR_DELETED = "app_calendar_deleted"
ERROR_PUSH_FAILED = "push_failed"


@dataclass(frozen=True)
class EventSyncStatus:
    """What the student sees about automatic sync (counts only, no event content)."""

    enabled: bool
    has_scope: bool
    app_calendar_id: str | None
    synced_count: int
    pending_count: int
    failed_count: int  # pending rows that already failed at least once
    user_deleted_count: int
    last_pushed_at: datetime | None
    error_code: str | None


# --------------------------------------------------------------------------- pure part


def event_id_for(user_id: UUID, activity_id: UUID, session_key: str) -> str:
    """Stable Google event id: lowercase base32hex of sha256, 52 chars in ``[a-v0-9]``."""
    digest = hashlib.sha256(f"{user_id}:{activity_id}:{session_key}".encode()).digest()
    return base64.b32hexencode(digest).decode().lower().rstrip("=")


def session_key_for(session: SessionDTO | None) -> str:
    """``str(session.id)`` or ``"-"`` for an event that is not tied to a session."""
    return str(session.id) if session is not None else NO_SESSION_KEY


def activity_url(activity_id: UUID) -> str:
    """Public link back to the activity page."""
    base = get_settings().public_base_url.rstrip("/")
    return f"{base}/activities/{activity_id}"


def _iso_utc(value: datetime) -> str:
    return links.as_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_event_body(activity: ActivityDTO, session: SessionDTO | None) -> dict[str, Any] | None:
    """Google event body for one activity (or one session); ``None`` when there is no start date.

    Only public activity data goes in: never a student's note, role or evidence.
    """
    schedule: ActivityDTO | SessionDTO = session if session is not None else activity
    if schedule.start_at is None:
        return None
    url = activity_url(activity.id)
    end_assumed = False
    start: dict[str, str]
    end: dict[str, str]
    if schedule.start_has_time:
        resolved = links.resolve_event_times(
            schedule.start_at, schedule.start_has_time, schedule.end_at
        )
        if resolved is None:
            return None
        start_utc, end_utc, end_assumed = resolved
        start = {"dateTime": _iso_utc(start_utc), "timeZone": TIME_ZONE}
        end = {"dateTime": _iso_utc(end_utc), "timeZone": TIME_ZONE}
    else:
        first_day = to_local(links.as_utc(schedule.start_at)).date()
        last_day = to_local(links.as_utc(schedule.end_at)).date() if schedule.end_at else first_day
        start = {"date": first_day.isoformat()}
        end = {"date": (max(first_day, last_day) + timedelta(days=1)).isoformat()}

    details = links.event_details(activity, url, end_assumed=end_assumed)
    description = f"{POSTPONED_NOTE_VI}\n{details}" if activity.schedule_postponed else details
    body: dict[str, Any] = {
        "summary": links.event_title(activity, session),
        "description": description,
        "start": start,
        "end": end,
        "reminders": {
            "useDefault": False,
            "overrides": [
                {"method": "popup", "minutes": 1440},
                {"method": "popup", "minutes": 60},
            ],
        },
        "extendedProperties": {
            "private": {
                "cq_activity_id": str(activity.id),
                "cq_session": session_key_for(session),
            }
        },
        "source": {"title": "CampusQuest", "url": url},
    }
    location = links.event_location(activity, session)
    if location:
        body["location"] = location
    return body


def desired_events(
    activity: ActivityDTO, session_ids: Sequence[UUID] | None
) -> dict[str, dict[str, Any]]:
    """Map ``session_key -> body`` of the events the student should have for this activity."""
    wanted: dict[str, dict[str, Any]] = {}
    if activity.sessions:
        chosen = set(session_ids or [])
        for session in activity.sessions:
            if chosen and session.id not in chosen:
                continue
            body = build_event_body(activity, session)
            if body is not None:
                wanted[session_key_for(session)] = body
        return wanted
    body = build_event_body(activity, None)
    if body is not None:
        wanted[NO_SESSION_KEY] = body
    return wanted


def content_hash(body: dict[str, Any]) -> str:
    """sha256 of the canonical JSON of ``body``."""
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------- reconcile part


def _set_pending_upsert(link: CalendarEventLink, *, restore: bool = False) -> None:
    link.state = STATE_PENDING_UPSERT
    link.attempts = 0
    link.next_attempt_at = None
    link.last_error = None
    if restore:
        link.restore = True


def reconcile(
    db: Session, user_id: UUID, activity: ActivityDTO, session_ids: Sequence[UUID] | None
) -> None:
    """Write the wanted events of one activity into the link table. No Google call, no commit."""
    conn = db.get(CalendarConnection, user_id)
    if conn is None or not conn.event_sync_enabled:
        return
    if activity.status == ActivityStatus.CANCELLED:
        remove(db, user_id, activity.id)
        return
    desired = desired_events(activity, session_ids)
    existing = {
        link.session_key: link
        for link in db.scalars(
            select(CalendarEventLink)
            .where(
                CalendarEventLink.user_id == user_id,
                CalendarEventLink.activity_id == activity.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)  # the locked read must see the real state
        ).all()
    }
    for key, body in desired.items():
        digest = content_hash(body)
        link = existing.get(key)
        if link is None:
            link = CalendarEventLink(
                user_id=user_id,
                activity_id=activity.id,
                session_key=key,
                google_event_id=event_id_for(user_id, activity.id, key),
                body=body,
                content_hash=digest,
                pushed_hash=None,
                state=STATE_PENDING_UPSERT,
                restore=True,
                attempts=0,
            )
            db.add(link)
            continue
        link.body = body
        link.content_hash = digest
        if link.state == STATE_USER_DELETED:
            continue
        if link.state == STATE_PENDING_DELETE:
            _set_pending_upsert(link, restore=True)
        elif digest != link.pushed_hash:
            _set_pending_upsert(link)
    for key, link in existing.items():
        if key in desired:
            continue
        if link.state == STATE_USER_DELETED:
            db.delete(link)
        else:
            link.state = STATE_PENDING_DELETE
            link.body = None
            link.attempts = 0
            link.next_attempt_at = None
            link.last_error = None
    db.flush()


def remove(db: Session, user_id: UUID, activity_id: UUID) -> None:
    """The student no longer wants this activity: queue deletes. No Google call, no commit."""
    rows = db.scalars(
        select(CalendarEventLink)
        .where(
            CalendarEventLink.user_id == user_id,
            CalendarEventLink.activity_id == activity_id,
        )
        .with_for_update()
    ).all()
    for link in rows:
        if link.state == STATE_USER_DELETED or link.pushed_hash is None:
            db.delete(link)
        else:
            link.state = STATE_PENDING_DELETE
            link.body = None
            link.attempts = 0
            link.next_attempt_at = None
            link.last_error = None
    db.flush()


def retry(db: Session, user_id: UUID) -> None:
    """Make every waiting row due now and clear the failure flag. No commit."""
    for link in db.scalars(
        select(CalendarEventLink).where(
            CalendarEventLink.user_id == user_id, CalendarEventLink.state.in_(_PENDING_STATES)
        )
    ).all():
        link.attempts = 0
        link.next_attempt_at = None
    conn = db.get(CalendarConnection, user_id)
    if conn is not None:
        conn.event_sync_error = None
    db.flush()


def build_status(db: Session, conn: CalendarConnection) -> EventSyncStatus:
    """Counts per state in one query."""
    rows = db.execute(
        select(
            CalendarEventLink.state,
            func.count(),
            func.sum(case((CalendarEventLink.attempts > 0, 1), else_=0)),
        )
        .where(CalendarEventLink.user_id == conn.user_id)
        .group_by(CalendarEventLink.state)
    ).all()
    counts = {state: (int(total), int(failed or 0)) for state, total, failed in rows}
    pending = sum(counts.get(state, (0, 0))[0] for state in _PENDING_STATES)
    failed = sum(counts.get(state, (0, 0))[1] for state in _PENDING_STATES)
    return EventSyncStatus(
        enabled=bool(conn.event_sync_enabled),
        has_scope=oauth.EVENTS_SCOPE in list(conn.scopes or []),
        app_calendar_id=conn.app_calendar_id,
        synced_count=counts.get(STATE_SYNCED, (0, 0))[0],
        pending_count=pending,
        failed_count=failed,
        user_deleted_count=counts.get(STATE_USER_DELETED, (0, 0))[0],
        last_pushed_at=(
            links.as_utc(conn.event_sync_pushed_at)
            if conn.event_sync_pushed_at is not None
            else None
        ),
        error_code=conn.event_sync_error,
    )


# --------------------------------------------------------------------------- push part


def _finish_ok(link: CalendarEventLink) -> None:
    link.pushed_hash = link.content_hash
    link.state = STATE_SYNCED
    link.restore = False
    link.attempts = 0
    link.next_attempt_at = None
    link.last_error = None


def _mark_user_deleted(link: CalendarEventLink) -> None:
    link.state = STATE_USER_DELETED
    link.restore = False
    link.attempts = 0
    link.next_attempt_at = None
    link.last_error = None


def _push_link(
    client: google_client.GoogleCalendarClient,
    token: str,
    calendar_id: str,
    link: CalendarEventLink,
    db: Session,
) -> None:
    event_id = link.google_event_id
    if link.state == STATE_PENDING_DELETE:
        client.delete_event(token, calendar_id, event_id)
        db.delete(link)
        return
    body = link.body
    if body is None:  # nothing to write (defensive): drop a row that never reached Google
        if link.pushed_hash is None:
            db.delete(link)
        else:
            link.state = STATE_PENDING_DELETE
        return
    if link.pushed_hash is not None and link.pushed_hash == link.content_hash and not link.restore:
        _finish_ok(link)
        return
    if link.pushed_hash is None or link.restore:
        try:
            client.insert_event(token, calendar_id, event_id, body)
        except google_client.CalendarEventConflictError:
            client.patch_event(token, calendar_id, event_id, {**body, "status": "confirmed"})
        _finish_ok(link)
        return
    try:
        status = client.patch_event(token, calendar_id, event_id, body)
    except google_client.CalendarEventGoneError:
        _mark_user_deleted(link)
        return
    if status == "cancelled":
        _mark_user_deleted(link)
    else:
        _finish_ok(link)


def _backoff(link: CalendarEventLink, exc: Exception, now: datetime) -> None:
    link.attempts = (link.attempts or 0) + 1
    link.next_attempt_at = now + min(timedelta(minutes=2**link.attempts), MAX_BACKOFF)
    code = getattr(exc, "code", ERROR_UNAVAILABLE)
    link.last_error = code if code == ERROR_RATE_LIMITED else ERROR_UNAVAILABLE


def _app_calendar_gone(db: Session, conn: CalendarConnection) -> None:
    conn.event_sync_enabled = False
    conn.event_sync_error = ERROR_APP_CALENDAR_DELETED
    conn.app_calendar_id = None
    db.execute(delete(CalendarEventLink).where(CalendarEventLink.user_id == conn.user_id))
    db.flush()


def _push_user(db: Session, user_id: UUID, now: datetime, budget: int) -> int:
    conn = db.get(CalendarConnection, user_id)
    if (
        conn is None
        or not conn.event_sync_enabled
        or conn.status != CalendarStatus.ACTIVE.value
        or not conn.app_calendar_id
    ):
        return 0
    client = google_client.get_client()
    raw_refresh = _tokens.decrypt_refresh_token(conn)
    try:
        tokens = client.refresh(raw_refresh)
    except CalendarAuthExpiredError:
        _tokens.mark_expired(db, conn)
        return 0
    except (CalendarUnavailableError, CalendarNotConfiguredError):
        return 0  # nothing was tried; the next run starts again
    _tokens.maybe_rotate_refresh_token(conn, raw_refresh, tokens.refresh_token)
    calendar_id = conn.app_calendar_id

    rows = db.scalars(
        select(CalendarEventLink)
        .where(
            CalendarEventLink.user_id == user_id,
            CalendarEventLink.state.in_(_PENDING_STATES),
            or_(
                CalendarEventLink.next_attempt_at.is_(None),
                CalendarEventLink.next_attempt_at <= now,
            ),
        )
        .order_by(CalendarEventLink.updated_at)
        .limit(min(BATCH_PER_USER, budget))
        .with_for_update(skip_locked=True)
    ).all()

    processed = 0
    succeeded = 0
    for link in rows:
        processed += 1
        try:
            _push_link(client, tokens.access_token, calendar_id, link, db)
            succeeded += 1
        except CalendarAuthExpiredError:
            _tokens.mark_expired(db, conn)
            break
        except google_client.CalendarNotFoundError:
            _app_calendar_gone(db, conn)
            return processed
        except (
            CalendarUnavailableError,
            CalendarNotConfiguredError,
            google_client.CalendarEventGoneError,
            google_client.CalendarEventConflictError,
        ) as exc:
            _backoff(link, exc, now)
    if succeeded:
        conn.event_sync_pushed_at = now
    db.flush()
    failed = db.scalar(
        select(func.count())
        .select_from(CalendarEventLink)
        .where(
            CalendarEventLink.user_id == user_id,
            CalendarEventLink.state.in_(_PENDING_STATES),
            CalendarEventLink.attempts >= MAX_ATTEMPTS,
        )
    )
    if failed:
        conn.event_sync_error = ERROR_PUSH_FAILED
    elif conn.event_sync_error == ERROR_PUSH_FAILED:
        conn.event_sync_error = None
    db.flush()
    return processed


def push_pending(now: datetime, *, user_id: UUID | None = None, limit: int = 200) -> int:
    """Send waiting rows to Google, one session per student. Returns how many rows were handled.

    Never raises: an unexpected error is logged by type only and the next student goes on.
    """
    factory = get_session_factory()
    with factory() as db:
        stmt = (
            select(CalendarEventLink.user_id)
            .join(CalendarConnection, CalendarConnection.user_id == CalendarEventLink.user_id)
            .where(
                CalendarConnection.event_sync_enabled.is_(True),
                CalendarConnection.status == CalendarStatus.ACTIVE.value,
                CalendarEventLink.state.in_(_PENDING_STATES),
                or_(
                    CalendarEventLink.next_attempt_at.is_(None),
                    CalendarEventLink.next_attempt_at <= now,
                ),
            )
            .distinct()
        )
        if user_id is not None:
            stmt = stmt.where(CalendarEventLink.user_id == user_id)
        user_ids = list(db.scalars(stmt).all())
    handled = 0
    for uid in user_ids:
        if handled >= limit:
            break
        try:
            with factory() as db:
                handled += _push_user(db, uid, now, limit - handled)
                db.commit()
        except Exception as exc:
            logger.warning("calendar event push failed: %s", type(exc).__name__)
    return handled
