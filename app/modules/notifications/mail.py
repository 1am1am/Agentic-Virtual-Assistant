"""Email copies of `activity_changed` notifications: who is due, what is sent, what is recorded.

Owner: M4 | Layer: L1 | Status: implemented (net changes)
Private file of the package: only `jobs.py` uses it.
Module doc: docs/modules/M04_Regulation_and_Notifications.md

One email covers every pending change of one activity for one user and tells the NET result
(`net_change.py`): a change that a later one undid is not listed, and when nothing is left no
email is sent. State per notification row:
`email_done_at` empty = still to decide; set with `email_sent_at` = sent; set without it = skipped
or given up. A row is claimed (attempt counted, next try postponed) and committed BEFORE the SMTP
call, so a crash leaves a retry, never a tight loop. No database transaction is open while sending.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, PositiveInt
from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.contracts.enums import NotificationType
from app.core.account_mail import SendOutcome, send_mail
from app.core.accounts import change_mail_address
from app.core.urls import activity_url
from app.models.notifications import Notification
from app.modules.notifications import net_change
from app.modules.notifications.read_model import is_catalog_removal

logger = logging.getLogger(__name__)

LIMITS_FILE = Path(__file__).resolve().parents[3] / "data" / "config" / "notification_email.yaml"

# (db, user_id, activity_id) -> does the user still have the activity planned or registered?
# This package may not call the tracker (IO rules §2.2), so app/jobs.py supplies the answer.
StillPlanned = Callable[[Session, UUID, UUID], bool]


class MailLimits(BaseModel):
    """Contents of data/config/notification_email.yaml."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    delay_minutes: PositiveInt
    max_age_hours: PositiveInt
    daily_cap: PositiveInt
    max_attempts: PositiveInt
    retry_minutes: PositiveInt
    batch_limit: PositiveInt


@dataclass(frozen=True)
class _Claim:
    """One email that is about to be sent and the rows it covers."""

    ids: list[UUID]
    attempts: int
    address: str
    subject: str
    body: str


def load_limits() -> MailLimits:
    """Read and validate the limits file."""
    return MailLimits.model_validate(yaml.safe_load(LIMITS_FILE.read_text(encoding="utf-8")))


def _utc(value: datetime) -> datetime:
    """Database datetimes as aware UTC (SQLite, used by unit tests, returns naive ones)."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _open_changes() -> tuple[ColumnElement[bool], ...]:
    """Conditions of a change notification whose email is still undecided."""
    return (
        Notification.type == NotificationType.ACTIVITY_CHANGED.value,
        Notification.email_done_at.is_(None),
        Notification.cancelled.is_(False),
        Notification.delivered_at.is_not(None),
        Notification.activity_id.is_not(None),
    )


def _mark(db: Session, ids: list[UUID], **values: object) -> None:
    db.execute(update(Notification).where(Notification.id.in_(ids)).values(**values))


def _close_without_mail(db: Session, now: datetime, cutoff: datetime) -> None:
    """Close rows already read in the web inbox, and rows too old or from before the switch-on."""
    db.execute(
        update(Notification)
        .where(
            *_open_changes(),
            or_(Notification.read_at.is_not(None), Notification.delivered_at < cutoff),
        )
        .values(email_done_at=now)
        .execution_options(synchronize_session=False)
    )


def _sent_in_last_day(db: Session, now: datetime) -> int:
    """Count emails (not rows) accepted by the relay during the last 24 hours."""
    emails = (
        select(Notification.user_id, Notification.activity_id, Notification.email_sent_at)
        .where(Notification.email_sent_at > now - timedelta(hours=24))
        .distinct()
        .subquery()
    )
    return db.scalar(select(func.count()).select_from(emails)) or 0


def _due_groups(db: Session, now: datetime, delay: timedelta) -> list[tuple[UUID, UUID]]:
    """(user, activity) pairs whose oldest unread change has waited long enough, oldest first."""
    oldest = func.min(Notification.delivered_at)
    rows = db.execute(
        select(Notification.user_id, Notification.activity_id)
        .where(*_open_changes(), Notification.read_at.is_(None))
        .group_by(Notification.user_id, Notification.activity_id)
        .having(oldest <= now - delay)
        .order_by(oldest)
    )
    return [(user_id, activity_id) for user_id, activity_id in rows]


def _items(rows: list[Notification]) -> list[net_change.Item]:
    """The rows of one email, oldest first, as the input of `net_change.summarize`."""
    return [
        net_change.Item(row.title_vi, row.message_vi, net_change.parse_payload(row.payload))
        for row in rows
    ]


def render(
    rows: list[Notification],
    activity_id: UUID,
    settings: Settings,
    *,
    summary: net_change.Summary | None = None,
) -> tuple[str, str]:
    """Subject and plain-text body for the changes of one activity, oldest first."""
    latest = rows[-1]
    payload = net_change.parse_payload(latest.payload)
    base = settings.public_base_url.rstrip("/")
    if payload and is_catalog_removal(payload.changes):
        description = f"{latest.title_vi}\n{latest.message_vi}"
        destination = f"Xem thông báo: {base}/notifications#notice-{latest.id}"
    else:
        description = net_change.describe(summary or net_change.summarize(_items(rows)))
        destination = f"Xem hoạt động: {activity_url(activity_id)}"
    subject = f"[CampusQuest] {latest.title_vi}"
    account = f"{base}/account"
    body = (
        "Chào bạn,\n\n"
        "Một hoạt động trong kế hoạch của bạn vừa có thay đổi:\n\n"
        f"{description}\n\n"
        f"{destination}\n\n"
        "Bạn nhận thư này vì đã lên kế hoạch hoặc đăng ký hoạt động trên CampusQuest.\n"
        f"Tắt email thay đổi hoạt động tại: {account}\n"
    )
    return subject, body


def _claim(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
    now: datetime,
    *,
    settings: Settings,
    limits: MailLimits,
    still_planned: StillPlanned,
) -> _Claim | None:
    """Lock the rows of one email, decide again whether to send it, and count the attempt.

    Returns None when nothing is to be sent now; rows that can never be sent are closed.
    """
    rows = list(
        db.scalars(
            select(Notification)
            .where(
                *_open_changes(),
                Notification.read_at.is_(None),
                Notification.user_id == user_id,
                Notification.activity_id == activity_id,
            )
            .order_by(Notification.delivered_at, Notification.id)
            .with_for_update(skip_locked=True)
        )
    )
    if not rows or any(r.email_next_at and _utc(r.email_next_at) > now for r in rows):
        return None
    ids = [row.id for row in rows]
    summary = net_change.summarize(_items(rows))
    if summary.nothing_to_say:  # every change was undone by a later one: nothing to tell
        _mark(db, ids, email_done_at=now)
        logger.info("change email skipped: the changes cancelled out")
        return None
    attempts = max(row.email_attempts for row in rows)
    latest = net_change.parse_payload(rows[-1].payload)
    end = latest.activity_end_at if latest is not None else None
    address = None
    if (
        attempts < limits.max_attempts
        and (end is None or _utc(end) > now)
        and still_planned(db, user_id, activity_id)
    ):
        address = change_mail_address(db, user_id)
    if address is None:
        _mark(db, ids, email_done_at=now)
        return None
    subject, body = render(rows, activity_id, settings, summary=summary)
    retry_at = now + timedelta(minutes=limits.retry_minutes)
    _mark(db, ids, email_attempts=attempts + 1, email_next_at=retry_at)
    return _Claim(ids, attempts + 1, address, subject, body)


def _record(
    db: Session, claim: _Claim, outcome: SendOutcome, now: datetime, limits: MailLimits
) -> None:
    """Store what happened. A temporary failure with attempts left stays open."""
    if outcome is SendOutcome.SENT:
        _mark(db, claim.ids, email_sent_at=now, email_done_at=now)
    elif outcome is SendOutcome.PERMANENT or claim.attempts >= limits.max_attempts:
        _mark(db, claim.ids, email_done_at=now)


def send_due(
    session_factory: Callable[[], Session],
    now: datetime,
    *,
    settings: Settings,
    limits: MailLimits,
    still_planned: StillPlanned,
) -> int:
    """Send the change emails that are due. Returns how many the relay accepted.

    One failing email is logged by exception class and does not stop the others (IO-19).
    """
    if settings.change_email_since is None:
        return 0
    now = now.astimezone(UTC)
    since = settings.change_email_since.astimezone(UTC)
    with session_factory() as db:
        _close_without_mail(db, now, max(since, now - timedelta(hours=limits.max_age_hours)))
        db.commit()
        budget = min(limits.batch_limit, limits.daily_cap - _sent_in_last_day(db, now))
        groups = _due_groups(db, now, timedelta(minutes=limits.delay_minutes))

    attempted = sent = 0
    for user_id, activity_id in groups:
        if attempted >= budget:
            break
        try:
            with session_factory() as db:
                claim = _claim(
                    db,
                    user_id,
                    activity_id,
                    now,
                    settings=settings,
                    limits=limits,
                    still_planned=still_planned,
                )
                db.commit()
            if claim is None:
                continue
            attempted += 1
            outcome = send_mail(settings, claim.address, claim.subject, claim.body)
            with session_factory() as db:
                _record(db, claim, outcome, now, limits)
                db.commit()
            sent += outcome is SendOutcome.SENT
        except Exception as exc:
            logger.error("change email failed: %s", type(exc).__name__)
    if sent:
        logger.info("change emails sent: %d", sent)
    return sent
