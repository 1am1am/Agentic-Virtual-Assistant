"""Scheduled notification delivery: every 15 minutes and once at start-up.

Owner: M4 | Layer: L1 | Status: implemented (T4.6)
Scheduled / background work. Registered from app/jobs.py; never imported by other modules.
Contract: docs/03 §4.6, docs/handoff/Module_IO_Rules.md §10.4
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationPayload
from app.core.errors import ValidationError
from app.db import get_session_factory
from app.models.notifications import Notification

_REMINDER_TYPES = (
    NotificationType.REMINDER_DEADLINE.value,
    NotificationType.REMINDER_START.value,
)


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValidationError(
            "Thời điểm giao thông báo phải có múi giờ hợp lệ.",
            details={"now": "Thiếu múi giờ."},
        )
    return dt.astimezone(UTC)


def deliver_due_notifications_in_session(
    db: Session,
    now: datetime,
    *,
    startup: bool = False,
) -> int:
    """Deliver due notifications inside an existing DB session without committing.

    When ``startup=True``, cancels undelivered reminder notifications whose
    ``payload.activity_end_at < now`` before delivering all remaining due items.
    """
    current = _normalize_utc(now)

    if startup:
        pending_reminders = db.scalars(
            select(Notification).where(
                Notification.delivered_at.is_(None),
                Notification.cancelled.is_(False),
                Notification.type.in_(_REMINDER_TYPES),
            )
        ).all()
        for row in pending_reminders:
            payload = NotificationPayload.model_validate(row.payload or {})
            if (
                payload.activity_end_at is not None
                and payload.activity_end_at.astimezone(UTC) < current
            ):
                row.cancelled = True
        db.flush()

    stmt = (
        update(Notification)
        .where(
            Notification.delivered_at.is_(None),
            Notification.cancelled.is_(False),
            Notification.due_at <= current,
        )
        .values(delivered_at=current)
        .execution_options(synchronize_session="fetch")
    )
    result = db.execute(stmt)
    return int(result.rowcount or 0)


def deliver_due_notifications(now: datetime, *, startup: bool = False) -> int:
    """[job] Deliver due notifications (every 15 min and once at start-up)."""
    with get_session_factory()() as db:
        delivered = deliver_due_notifications_in_session(db, now, startup=startup)
        db.commit()
    return delivered
