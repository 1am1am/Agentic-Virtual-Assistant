"""Map delivered notifications to DTOs and read recent changes for student plans."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.contracts.activity import FieldChange
from app.contracts.enums import ActivityField, ActivityStatus, NotificationType
from app.contracts.notifications import NotificationDTO, NotificationPayload
from app.core.errors import ValidationError
from app.models.notifications import Notification


def _ensure_utc(dt: datetime, *, field_name: str) -> datetime:
    if dt.tzinfo is None:
        raise ValidationError(
            f"Trường {field_name} phải có múi giờ hợp lệ.",
            details={field_name: "Thiếu múi giờ."},
        )
    return dt.astimezone(UTC)


def _to_dto(row: Notification) -> NotificationDTO:
    due_at = row.due_at if row.due_at.tzinfo is not None else row.due_at.replace(tzinfo=UTC)
    return NotificationDTO(
        id=row.id,
        type=NotificationType(row.type),
        activity_id=row.activity_id,
        title_vi=row.title_vi,
        message_vi=row.message_vi,
        payload=NotificationPayload.model_validate(row.payload or {}),
        due_at=due_at,
        read=row.read_at is not None,
    )


@dataclass(frozen=True)
class DeliveredNotification:
    """Delivery metadata for an owner-scoped mirror. Never marks a notification read."""

    notification: NotificationDTO
    delivered_at: datetime


def _delivered_for(user_id: UUID):
    return select(Notification).where(
        Notification.user_id == user_id,
        Notification.delivered_at.is_not(None),
        Notification.cancelled.is_(False),
    )


def is_catalog_removal(changes: Sequence[FieldChange]) -> bool:
    """Recognize a withdrawn listing without treating an official cancellation as deletion."""
    return any(
        change.field == ActivityField.STATUS
        and change.old
        in (ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED, ActivityStatus.PENDING_REVIEW)
        and change.new == ActivityStatus.REJECTED
        for change in changes
    )


def plan_review_link(item: NotificationDTO) -> str | None:
    """Offer plan review for changes to the schedule, attendance, or status."""
    if item.type != NotificationType.ACTIVITY_CHANGED or item.activity_id is None:
        return None
    if is_catalog_removal(item.payload.changes):
        return None
    relevant = {
        ActivityField.START,
        ActivityField.END,
        ActivityField.SESSIONS,
        ActivityField.ATTENDANCE,
        ActivityField.STATUS,
    }
    if item.payload.field in relevant or any(c.field in relevant for c in item.payload.changes):
        return f"/tracker/review/{item.activity_id}"
    return None


def recent_activity_changes(
    db: Session,
    user_id: UUID,
    activity_ids: Sequence[UUID],
    *,
    since: datetime,
    until: datetime,
    limit: int | None = 3,
) -> list[DeliveredNotification]:
    """Return the latest delivered change per requested activity for one owner."""
    if not activity_ids:
        return []
    newest_per_activity = (
        _delivered_for(user_id)
        .with_only_columns(
            Notification.id,
            func.row_number()
            .over(
                partition_by=Notification.activity_id,
                order_by=(Notification.delivered_at.desc(), Notification.id.desc()),
            )
            .label("position"),
        )
        .where(
            Notification.activity_id.in_(activity_ids),
            Notification.type == NotificationType.ACTIVITY_CHANGED.value,
            Notification.delivered_at >= _ensure_utc(since, field_name="since"),
            Notification.delivered_at <= _ensure_utc(until, field_name="until"),
        )
        .subquery()
    )
    stmt = (
        select(Notification)
        .join(newest_per_activity, Notification.id == newest_per_activity.c.id)
        .where(newest_per_activity.c.position == 1)
        .order_by(Notification.delivered_at.desc(), Notification.id.desc())
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    return [DeliveredNotification(_to_dto(row), row.delivered_at) for row in db.scalars(stmt)]
