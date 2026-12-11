"""Automatic sync of tracked activities into the CampusQuest calendar the app created (Plan 6).

Owner: M7 (written by M8) | Layer: L2 | Status: implemented (Plan 6 F3; change e-mail option 1)
Three parts: pure event building, reconcile (writes the wanted state, never calls Google), and the
push loop (calls Google, opens its own session). Private to this module; service.py is the entry.

Change e-mail (option 1): when a pushed event changes time or place, or is cancelled, the patch
adds the student's own Google address as attendee and asks Google to send updates (``sendUpdates``).
The body carries a one-shot private flag (``cq_notify``) from ``reconcile`` to the push; it is
removed before sending and after the push, and ``content_hash`` ignores it. The address is read from
Google at push time, never stored, never logged. If Google refuses the attendee, the plain patch
is sent instead.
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
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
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
NOTIFY_KEY = "cq_notify"  # one-shot flag: e-mail this change once (never sent to Google)
CANCELLED_KEY = "cq_cancelled"
CONFIG_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "config" / "calendar_notifications.yaml"
)
_SEND_UPDATES_VALUES = frozenset({"all", "externalOnly", "none"})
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


@dataclass(frozen=True)
class ChangeEmailConfig:
    """Settings of the change e-mail (data/config/calendar_notifications.yaml)."""

    enabled: bool
    send_updates: str  # Google ``sendUpdates``: "all", "externalOnly" or "none"


def load_change_email_config(path: Path = CONFIG_PATH) -> ChangeEmailConfig:
    """Read the change e-mail settings; a missing file or a bad value gives the safe default.

    Example: no file → ``ChangeEmailConfig(enabled=True, send_updates="all")``.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    section = (data or {}).get("change_email") or {}
    send_updates = str(section.get("send_updates", "all"))
    if send_updates not in _SEND_UPDATES_VALUES:
        send_updates = "all"
    return ChangeEmailConfig(enabled=bool(section.get("enabled", True)), send_updates=send_updates)


CHANGE_EMAIL = load_change_email_config()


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
        start_local = to_local(start_utc)
    else:
        first_day = to_local(links.as_utc(schedule.start_at)).date()
        start_local = datetime.combine(first_day, time(0), tzinfo=timeutil.LOCAL_TZ)
        last_day = to_local(links.as_utc(schedule.end_at)).date() if schedule.end_at else first_day
        start = {"date": first_day.isoformat()}
        end = {"date": (max(first_day, last_day) + timedelta(days=1)).isoformat()}

    details = links.event_details(activity, url, end_assumed=end_assumed)
    if activity.registration_deadline is not None:
        deadline = to_local(links.as_utc(activity.registration_deadline))
        details = f"Hạn đăng ký: {deadline:%H:%M %d/%m/%Y}\n{details}"
    description = f"{POSTPONED_NOTE_VI}\n{details}" if activity.schedule_postponed else details
    minutes = reminder_rules.to_override_minutes(
        list(rules), start_local=start_local, all_day=not schedule.start_has_time
    )
    body: dict[str, Any] = {
        "summary": links.event_title(activity, session),
        "description": description,
        "start": start,
        "end": end,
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


def wants_email(body: dict[str, Any] | None) -> bool:
    """True when the body carries the one-shot flag "e-mail this change"."""
    if not body:
        return False
    return body.get("extendedProperties", {}).get("private", {}).get(NOTIFY_KEY) == "1"


def strip_notify(body: dict[str, Any]) -> dict[str, Any]:
    """Copy of ``body`` without the one-shot flag (this is what Google receives)."""
    clean = json.loads(json.dumps(body))
    clean.get("extendedProperties", {}).get("private", {}).pop(NOTIFY_KEY, None)
    return clean


def with_attendee(body: dict[str, Any], email: str) -> dict[str, Any]:
    """Copy of ``body`` with the student's own address as attendee (so Google can e-mail it)."""
    return {**body, "attendees": [{"email": email}]}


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
    _private(marked)[CANCELLED_KEY] = "1"
    return marked


def with_change_notice(
    body: dict[str, Any], previous: dict[str, Any] | None, changed_at: datetime
) -> dict[str, Any]:
    """Add an update note when the time or place differs from the event already stored.

    A new difference also sets the one-shot flag ``cq_notify`` (e-mail once); a later re-sync keeps
    the flag only while the earlier body was not pushed yet.

    ``previous`` is the body stored for the same event (``None`` for a new event). A new difference
    replaces the note; with no difference the earlier note is kept, so later re-syncs (title fixes,
    reminders) do not erase it. The note holds only public activity data.

    Example: start 08:00 → 09:00 gives the title ``"[Đổi giờ] …"`` and a first description line
    ``"🔔 Cập nhật 10/12 14:30 — Giờ: 08:00 12/12/2026 → 09:00 12/12/2026"``.
    """
    if not previous or previous.get("extendedProperties", {}).get("private", {}).get(CANCELLED_KEY):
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
    else:
        return body
    noted = json.loads(json.dumps(body))
    _decorate(noted, tag, note)
    private = _private(noted)
    private[NOTICE_KEY] = note
    private[NOTICE_TAG_KEY] = tag
    if parts or old_private.get(NOTIFY_KEY) == "1":  # new change, or one not yet e-mailed
        private[NOTIFY_KEY] = "1"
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


def content_hash(body: dict[str, Any]) -> str:
    """sha256 of the canonical JSON of ``body``; the one-shot e-mail flag does not count."""
    raw = json.dumps(strip_notify(body), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------- reconcile part


def _set_pending_upsert(link: CalendarEventLink, *, restore: bool = False) -> None:
    link.state = STATE_PENDING_UPSERT
    link.attempts = 0
    link.next_attempt_at = None
    link.last_error = None
    if restore:
        link.restore = True


def _cancellation_needs_email(link: CalendarEventLink) -> bool:
    """True for the first cancellation of an event Google already has, or one not yet e-mailed."""
    if link.pushed_hash is None or link.state == STATE_USER_DELETED:
        return False
    old = ((link.body or {}).get("extendedProperties") or {}).get("private") or {}
    return not old.get(CANCELLED_KEY) or old.get(NOTIFY_KEY) == "1"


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
            if _cancellation_needs_email(link):
                _private(body)[NOTIFY_KEY] = "1"
        elif link is not None and link.pushed_hash is not None:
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
    if wants_email(link.body) and link.body is not None:
        link.body = strip_notify(link.body)  # the flag is spent (sent, or not possible)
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


def _needs_email(link: CalendarEventLink) -> bool:
    """True when pushing this row is a patch of a live event that carries the e-mail flag."""
    return (
        link.state == STATE_PENDING_UPSERT
        and link.pushed_hash is not None
        and not link.restore
        and wants_email(link.body)
    )


def _lookup_attendee_email(
    client: google_client.GoogleCalendarClient, token: str, rows: Sequence[CalendarEventLink]
) -> str | None:
    """The student's Google address, asked only when a row needs it. Never stored or logged."""
    if not CHANGE_EMAIL.enabled or CHANGE_EMAIL.send_updates == "none":
        return None
    if not any(_needs_email(link) for link in rows):
        return None
    try:
        return client.primary_calendar_email(token)
    except (CalendarUnavailableError, CalendarNotConfiguredError) as exc:
        logger.warning("change e-mail address lookup failed: %s", type(exc).__name__)
        return None


def _patch_with_notice(
    client: google_client.GoogleCalendarClient,
    token: str,
    calendar_id: str,
    event_id: str,
    body: dict[str, Any],
    attendee_email: str | None,
) -> str:
    """Patch the event; when an address is given, ask Google to e-mail the change to it.

    If Google refuses the attendee (for example the scope does not allow it), the same patch is
    sent without it, so a change is never lost because of the e-mail.
    """
    if attendee_email and CHANGE_EMAIL.enabled:
        try:
            return client.patch_event(
                token,
                calendar_id,
                event_id,
                with_attendee(body, attendee_email),
                send_updates=CHANGE_EMAIL.send_updates,
            )
        except CalendarUnavailableError as exc:
            logger.warning("change e-mail refused, patching without it: %s", type(exc).__name__)
    return client.patch_event(token, calendar_id, event_id, body)


def _push_link(
    client: google_client.GoogleCalendarClient,
    token: str,
    calendar_id: str,
    link: CalendarEventLink,
    db: Session,
    attendee_email: str | None = None,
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
    outgoing = strip_notify(body)
    if link.pushed_hash is None or link.restore:
        try:
            client.insert_event(token, calendar_id, event_id, outgoing)
        except google_client.CalendarEventConflictError:
            client.patch_event(token, calendar_id, event_id, {**outgoing, "status": "confirmed"})
        _finish_ok(link)
        return
    try:
        status = _patch_with_notice(
            client,
            token,
            calendar_id,
            event_id,
            outgoing,
            attendee_email if wants_email(body) else None,
        )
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

    try:
        attendee_email = _lookup_attendee_email(client, tokens.access_token, rows)
    except CalendarAuthExpiredError:
        _tokens.mark_expired(db, conn)
        return 0

    processed = 0
    succeeded = 0
    for link in rows:
        processed += 1
        try:
            _push_link(client, tokens.access_token, calendar_id, link, db, attendee_email)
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
