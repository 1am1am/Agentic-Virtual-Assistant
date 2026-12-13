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
from datetime import datetime, time, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.enums import ActivityStatus, CalendarStatus
from app.core import timeutil
from app.core.errors import (
    CalendarAuthExpiredError,
    CalendarNotConfiguredError,
    CalendarUnavailableError,
)
from app.core.timeutil import to_local
from app.db import get_session_factory
from app.models.calendar import CalendarConnection, CalendarEventLink
from app.modules.calendar import _tokens, google_client, links, oauth, reminder_rules
from app.modules.calendar.reminder_rules import DEFAULT_RULES, ReminderRule

logger = logging.getLogger(__name__)

STATE_PENDING_UPSERT = "pending_upsert"
STATE_PENDING_DELETE = "pending_delete"
STATE_SYNCED = "synced"
STATE_USER_DELETED = "user_deleted"
_PENDING_STATES = (STATE_PENDING_UPSERT, STATE_PENDING_DELETE)

APP_CALENDAR_NAME = "CampusQuest"
TIME_ZONE = "Asia/Ho_Chi_Minh"
POSTPONED_NOTE_VI = "⚠ Ban tổ chức đã tạm hoãn hoạt động, đang chờ lịch mới."
CANCELLED_NOTE_VI = "❌ Ban tổ chức đã hủy hoạt động này. Bạn có thể xóa sự kiện khỏi lịch."
CANCELLED_TAG_VI = "Đã hủy"
CHANGED_TIME_TAG_VI = "Đổi giờ"
CHANGED_PLACE_TAG_VI = "Đổi địa điểm"
UNKNOWN_VALUE_VI = "chưa rõ"
NOTICE_KEY = "cq_notice"
NOTICE_TAG_KEY = "cq_notice_tag"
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


def schedule_start(schedule: ActivityDTO | SessionDTO) -> tuple[datetime, bool] | None:
    """``(start_local, all_day)`` of an activity or session; ``None`` when it has no usable start.

    An all-day event starts at 00:00 local on its first day.
    """
    if schedule.start_at is None:
        return None
    if schedule.start_has_time:
        resolved = links.resolve_event_times(
            schedule.start_at, schedule.start_has_time, schedule.end_at
        )
        if resolved is None:
            return None
        return to_local(resolved[0]), False
    first_day = to_local(links.as_utc(schedule.start_at)).date()
    return datetime.combine(first_day, time(0), tzinfo=timeutil.LOCAL_TZ), True


def build_event_body(
    activity: ActivityDTO,
    session: SessionDTO | None,
    rules: Sequence[ReminderRule] = DEFAULT_RULES,
) -> dict[str, Any] | None:
    """Google event body for one activity (or one session); ``None`` when there is no start date.

    Only public activity data goes in: never a student's note, role or evidence. ``rules`` are the
    student's reminder rules (Plan 7); they only change ``reminders.overrides``.
    """
    schedule: ActivityDTO | SessionDTO = session if session is not None else activity
    start_info = schedule_start(schedule)
    if schedule.start_at is None or start_info is None:
        return None
    start_local, all_day = start_info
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
        first_day = start_local.date()
        last_day = to_local(links.as_utc(schedule.end_at)).date() if schedule.end_at else first_day
        start = {"date": first_day.isoformat()}
        end = {"date": (max(first_day, last_day) + timedelta(days=1)).isoformat()}

    details = links.event_details(activity, url, end_assumed=end_assumed)
    if activity.registration_deadline is not None:
        deadline = to_local(links.as_utc(activity.registration_deadline))
        details = f"Hạn đăng ký: {deadline:%H:%M %d/%m/%Y}\n{details}"
    minutes = (
        []
        if activity.schedule_postponed
        else reminder_rules.to_override_minutes(
            list(rules), start_local=start_local, all_day=all_day
        )
    )
    body: dict[str, Any] = {
        "summary": links.event_title(activity, session),
        "description": details,
        "start": start,
        "end": end,
        "transparency": "transparent" if activity.schedule_postponed else "opaque",
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": m} for m in minutes],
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
    if activity.schedule_postponed:
        _decorate(body, "Tạm hoãn", POSTPONED_NOTE_VI)
        _private(body)["cq_postponed"] = "1"
    return body


def _format_when(value: dict[str, str] | None) -> str:
    """Vietnam-local label of a Google ``start``/``end`` value, e.g. ``08:00 12/12/2026``."""
    if not value:
        return UNKNOWN_VALUE_VI
    if "dateTime" in value:
        moment = datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))
        return f"{to_local(moment):%H:%M %d/%m/%Y}"
    if "date" in value:
        return datetime.fromisoformat(value["date"]).strftime("%d/%m/%Y")
    return UNKNOWN_VALUE_VI


def _private(body: dict[str, Any]) -> dict[str, str]:
    return body.setdefault("extendedProperties", {}).setdefault("private", {})


def _decorate(body: dict[str, Any], tag: str, note: str) -> None:
    body["summary"] = f"[{tag}] {body['summary']}"
    body["description"] = f"{note}\n{body['description']}"


def mark_cancelled(body: dict[str, Any]) -> dict[str, Any]:
    """Keep the event but say it is cancelled: title tag, note, no popups, not busy.

    Example: ``"Hiến máu"`` becomes ``"[Đã hủy] Hiến máu"`` and its reminders are emptied.
    """
    marked = json.loads(json.dumps(body))
    _decorate(marked, CANCELLED_TAG_VI, CANCELLED_NOTE_VI)
    marked["reminders"] = {"useDefault": False, "overrides": []}
    marked["transparency"] = "transparent"
    _private(marked)["cq_cancelled"] = "1"
    return marked


def with_change_notice(
    body: dict[str, Any], previous: dict[str, Any] | None, changed_at: datetime
) -> dict[str, Any]:
    """Add an update note when the time or place differs from the event already stored.

    ``previous`` is the body stored for the same event (``None`` for a new event). A new difference
    replaces the note; with no difference the earlier note is kept, so later re-syncs (title fixes,
    reminders) do not erase it. The note holds only public activity data.

    Example: start 08:00 → 09:00 gives the title ``"[Đổi giờ] …"`` and a first description line
    ``"🔔 Cập nhật 10/12 14:30 — Giờ: 08:00 12/12/2026 → 09:00 12/12/2026"``.
    """
    if not previous or previous.get("extendedProperties", {}).get("private", {}).get(
        "cq_cancelled"
    ):
        return body
    old_private = previous.get("extendedProperties", {}).get("private", {})
    tags: list[str] = []
    parts: list[str] = []
    if (previous.get("start"), previous.get("end")) != (body.get("start"), body.get("end")):
        tags.append(CHANGED_TIME_TAG_VI)
        old_when = _format_when(previous.get("start"))
        parts.append(f"Giờ: {old_when} → {_format_when(body.get('start'))}")
    if previous.get("location", "") != body.get("location", ""):
        tags.append(CHANGED_PLACE_TAG_VI)
        old_place = previous.get("location") or UNKNOWN_VALUE_VI
        parts.append(f"Địa điểm: {old_place} → {body.get('location') or UNKNOWN_VALUE_VI}")
    if parts:
        tag = ", ".join(tags)
        note = f"🔔 Cập nhật {to_local(changed_at):%H:%M %d/%m} — " + "; ".join(parts)
    elif old_private.get(NOTICE_KEY):
        tag, note = old_private.get(NOTICE_TAG_KEY, CHANGED_TIME_TAG_VI), old_private[NOTICE_KEY]
    elif old_private.get("cq_postponed"):
        tag, note = "Có lịch mới", "Hoạt động đã có lịch mới. Xem thời gian trên sự kiện."
    else:
        return body
    noted = json.loads(json.dumps(body))
    _decorate(noted, tag, note)
    private = _private(noted)
    private[NOTICE_KEY] = note
    private[NOTICE_TAG_KEY] = tag
    return noted


def desired_events(
    activity: ActivityDTO,
    session_ids: Sequence[UUID] | None,
    rules: Sequence[ReminderRule] = DEFAULT_RULES,
) -> dict[str, dict[str, Any]]:
    """Map ``session_key -> body`` of the events the student should have for this activity."""
    wanted: dict[str, dict[str, Any]] = {}
    if activity.sessions:
        chosen = set(session_ids or [])
        for session in activity.sessions:
            if chosen and session.id not in chosen:
                continue
            body = build_event_body(activity, session, rules)
            if body is not None:
                wanted[session_key_for(session)] = body
        return wanted
    body = build_event_body(activity, None, rules)
    if body is not None:
        wanted[NO_SESSION_KEY] = body
    return wanted


@dataclass(frozen=True)
class ReminderFallback:
    """One event whose reminders fell back to the defaults (Plan 7c): shown as a notice."""

    session_key: str
    all_day: bool
    labels: tuple[str, ...]


def default_fallbacks(
    activity: ActivityDTO,
    session_ids: Sequence[UUID] | None,
    rules: Sequence[ReminderRule] = DEFAULT_RULES,
) -> list[ReminderFallback]:
    """Events of this activity that use the default reminders because every custom one dropped."""
    if tuple(rules) == DEFAULT_RULES or activity.schedule_postponed:
        return []  # postponed events carry no reminders at all
    schedules: list[tuple[str, ActivityDTO | SessionDTO]]
    if activity.sessions:
        chosen = set(session_ids or [])
        schedules = [
            (session_key_for(s), s) for s in activity.sessions if not chosen or s.id in chosen
        ]
    else:
        schedules = [(NO_SESSION_KEY, activity)]
    out: list[ReminderFallback] = []
    for key, schedule in schedules:
        info = schedule_start(schedule)
        if info is None:
            continue
        start_local, all_day = info
        _, used_default = reminder_rules.resolve_override_minutes(
            list(rules), start_local=start_local, all_day=all_day
        )
        if used_default:
            labels = reminder_rules.default_labels(start_local=start_local, all_day=all_day)
            out.append(ReminderFallback(key, all_day, tuple(labels)))
    return out


def content_hash(body: dict[str, Any]) -> str:
    """sha256 of the canonical JSON of ``body``."""
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------- reconcile part


def _set_pending_upsert(link: CalendarEventLink, *, restore: bool = False) -> None:
    link.state = STATE_PENDING_UPSERT
    link.attempts = 0
    link.next_attempt_at = None
    # Preserve evidence of an ambiguous insert until Google confirms the event.
    if link.pushed_hash is not None:
        link.last_error = None
    if restore:
        link.restore = True


def reconcile(
    db: Session, user_id: UUID, activity: ActivityDTO, session_ids: Sequence[UUID] | None
) -> None:
    """Write the wanted events of one activity into the link table. No Google call, no commit.

    A cancelled activity keeps its existing events, marked "[Đã hủy]" without reminders; a changed
    time or place adds an update note to the event card (``with_change_notice``).
    """
    conn = db.get(CalendarConnection, user_id)
    if conn is None or not conn.event_sync_enabled:
        return
    cancelled = activity.status == ActivityStatus.CANCELLED
    rules = reminder_rules.load_rules(conn.reminder_rules)
    desired = desired_events(activity, session_ids, rules)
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
    changed_at = timeutil.now()
    for key, body in desired.items():
        link = existing.get(key)
        if cancelled:
            if link is None:  # never create an event for an activity that is already cancelled
                continue
            body = mark_cancelled(body)
        elif not activity.schedule_postponed and link is not None and link.pushed_hash is not None:
            body = with_change_notice(body, link.body, changed_at)
        digest = content_hash(body)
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
        _queue_delete(db, link)
    db.flush()


def _queue_delete(db: Session, link: CalendarEventLink) -> None:
    """Keep existing backoff and delete even when an insert response was lost."""
    if link.state == STATE_PENDING_DELETE:
        return
    if link.state == STATE_USER_DELETED or (
        link.pushed_hash is None and not link.attempts and link.last_error is None
    ):
        db.delete(link)
        return
    link.state = STATE_PENDING_DELETE
    link.body = None
    link.attempts = 0
    link.next_attempt_at = None


def remove(db: Session, user_id: UUID, activity_id: UUID) -> None:
    """The student no longer wants this activity: queue deletes. No Google call, no commit."""
    rows = db.scalars(
        select(CalendarEventLink)
        .where(
            CalendarEventLink.user_id == user_id,
            CalendarEventLink.activity_id == activity_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for link in rows:
        _queue_delete(db, link)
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


def activity_link_states(db: Session, user_id: UUID, activity_id: UUID) -> frozenset[str]:
    """States of this student's event links for one activity (pending_delete left out). Read only."""
    return frozenset(
        db.scalars(
            select(CalendarEventLink.state).where(
                CalendarEventLink.user_id == user_id,
                CalendarEventLink.activity_id == activity_id,
                CalendarEventLink.state != STATE_PENDING_DELETE,
            )
        ).all()
    )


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
