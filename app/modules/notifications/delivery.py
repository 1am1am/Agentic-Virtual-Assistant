"""Scheduled notification delivery: every minute and once at start-up.

Owner: M4 | Layer: L1 | Status: implemented (T4.6)
Scheduled / background work. Registered from app/jobs.py; never imported by other modules.
Contract: docs/03 §4.6, docs/handoff/Module_IO_Rules.md §10.4
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationDTO, NotificationPayload
from app.core.errors import ValidationError
from app.db import get_session_factory
from app.models.notifications import Notification

_REMINDER_TYPES = (
    NotificationType.REMINDER_DEADLINE.value,
    NotificationType.REMINDER_START.value,
)
ReminderExpiry = Callable[[Session, UUID, NotificationDTO], datetime | None]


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
    reminder_expiry: ReminderExpiry | None = None,
) -> int:
    """Deliver due notifications inside an existing DB session without committing.

    The runtime resolver checks the current deadline or selected session on every
    run. Standalone callers can use the stored end as a legacy fallback.
    """
    current = _normalize_utc(now)

    pending = (
        Notification.delivered_at.is_(None),
        Notification.cancelled.is_(False),
        Notification.due_at <= current,
    )
    reminders = db.scalars(
        select(Notification)
        .where(*pending, Notification.type.in_(_REMINDER_TYPES))
        .order_by(Notification.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for row in reminders:
        payload = NotificationPayload.model_validate(row.payload or {})
        expiry = payload.activity_end_at
        if reminder_expiry is not None:
            dto = NotificationDTO(
                id=row.id,
                type=NotificationType(row.type),
                activity_id=row.activity_id,
                title_vi=row.title_vi,
                message_vi=row.message_vi,
                payload=payload,
                due_at=row.due_at,
                read=row.read_at is not None,
            )
            expiry = reminder_expiry(db, row.user_id, dto)
        if (expiry is None and reminder_expiry is not None) or (
            expiry is not None and expiry.astimezone(UTC) <= current
        ):
            row.cancelled = True
        else:
            row.delivered_at = current

    stmt = (
        update(Notification)
        .where(*pending, Notification.type.not_in(_REMINDER_TYPES))
        .values(delivered_at=current)
        .execution_options(synchronize_session="fetch")
    )
    result = db.execute(stmt)
    return sum(not row.cancelled for row in reminders) + int(result.rowcount or 0)


def deliver_due_notifications(
    now: datetime, *, startup: bool = False, reminder_expiry: ReminderExpiry | None = None
) -> int:
    """Deliver due notifications with the same rules at start-up and at each tick."""
    with get_session_factory()() as db:
        delivered = deliver_due_notifications_in_session(
            db, now, startup=startup, reminder_expiry=reminder_expiry
        )
        db.commit()
    return delivered
