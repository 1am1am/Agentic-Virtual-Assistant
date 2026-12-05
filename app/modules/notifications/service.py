"""In-app notification store: notify, cancel_pending, list, unread count, mark read.

Owner: M4 | Layer: L1 | Status: implemented (T4.6)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.6, docs/handoff/Module_IO_Rules.md §10.4
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationDTO, NotificationPayload
from app.core import timeutil
from app.core.errors import NotFoundError, ValidationError
from app.models.notifications import Notification
from app.modules.notifications.delivery import deliver_due_notifications

__all__ = [
    "cancel_pending",
    "deliver_due_notifications",
    "get_delivered_notification",
    "page_delivered_notifications",
    "list_notifications",
    "mark_all_read",
    "mark_read",
    "notify",
    "unread_count",
]


def _ensure_utc(dt: datetime, *, field_name: str) -> datetime:
    if dt.tzinfo is None:
        raise ValidationError(
            f"Trường {field_name} phải có múi giờ hợp lệ.",
            details={field_name: "Thiếu múi giờ."},
        )
    return dt.astimezone(UTC)


def _format_utc_key(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%MZ")


def _build_dedupe_key(
    *,
    user_id: UUID,
    type: NotificationType,
    activity_id: UUID | None,
    payload: NotificationPayload,
    due_at: datetime | None,
) -> str:
    """Build the deterministic dedupe key per Module_IO_Rules.md §10.4."""
    if type == NotificationType.REMINDER_DEADLINE:
        if activity_id is None:
            raise ValidationError(
                "Thông báo nhắc hạn đăng ký cần mã hoạt động.",
                details={"activity_id": "Thiếu activity_id."},
            )
        if due_at is None:
            raise ValidationError(
                "Thông báo nhắc hạn đăng ký cần thời điểm gửi.",
                details={"due_at": "Thiếu due_at."},
            )
        return f"reminder_deadline:{user_id}:{activity_id}:{_format_utc_key(due_at)}"

    if type == NotificationType.REMINDER_START:
        if activity_id is None:
            raise ValidationError(
                "Thông báo nhắc bắt đầu buổi cần mã hoạt động.",
                details={"activity_id": "Thiếu activity_id."},
            )
        if due_at is None:
            raise ValidationError(
                "Thông báo nhắc bắt đầu buổi cần thời điểm gửi.",
                details={"due_at": "Thiếu due_at."},
            )
        session_part = str(payload.session_id) if payload.session_id is not None else "activity"
        return f"reminder_start:{user_id}:{activity_id}:{session_part}:{_format_utc_key(due_at)}"

    if type == NotificationType.TIME_UNKNOWN:
        if activity_id is None:
            raise ValidationError(
                "Thông báo chưa rõ thời gian cần mã hoạt động.",
                details={"activity_id": "Thiếu activity_id."},
            )
        return f"time_unknown:{user_id}:{activity_id}"

    if type == NotificationType.ACTIVITY_CHANGED:
        if payload.revision_id is None:
            raise ValidationError(
                "Thông báo thay đổi hoạt động cần mã phiên bản thay đổi.",
                details={"revision_id": "Thiếu payload.revision_id."},
            )
        return f"activity_changed:{user_id}:{payload.revision_id}"

    if type == NotificationType.VERIFICATION_NEEDED:
        if payload.task_id is None:
            raise ValidationError(
                "Thông báo cần xác nhận phải có mã nhiệm vụ xác minh.",
                details={"task_id": "Thiếu payload.task_id."},
            )
        return f"verification_needed:{payload.task_id}"

    if type == NotificationType.REPORT_RECEIVED:
        missing: dict[str, str] = {}
        if activity_id is None:
            missing["activity_id"] = "Thiếu activity_id."
        if payload.task_id is None:
            missing["task_id"] = "Thiếu payload.task_id."
        if payload.field is None:
            missing["field"] = "Thiếu payload.field."
        if missing:
            raise ValidationError(
                "Thông báo báo sai cần mã hoạt động, mã nhiệm vụ và trường bị báo sai.",
                details=missing,
            )
        assert payload.field is not None
        return f"report_received:{user_id}:{activity_id}:{payload.field.value}"

    raise ValidationError(
        "Loại thông báo không được hỗ trợ.",
        details={"type": str(type)},
    )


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


def notify(
    db: Session,
    user_id: UUID,
    type: NotificationType,
    activity_id: UUID | None,
    title_vi: str,
    message_vi: str,
    *,
    payload: NotificationPayload,
    due_at: datetime | None = None,
) -> None:
    """Store a deduplicated notification; ``due_at=None`` delivers immediately.

    Duplicate ``dedupe_key`` calls are a silent no-op (INV-7). Missing required
    payload identifiers raise ``ValidationError``. Never commits the session.
    """
    if payload.activity_end_at is not None:
        _ensure_utc(payload.activity_end_at, field_name="activity_end_at")

    normalized_due_at = _ensure_utc(due_at, field_name="due_at") if due_at is not None else None
    dedupe_key = _build_dedupe_key(
        user_id=user_id,
        type=type,
        activity_id=activity_id,
        payload=payload,
        due_at=normalized_due_at,
    )

    existing_id = db.scalars(
        select(Notification.id).where(Notification.dedupe_key == dedupe_key)
    ).first()
    if existing_id is not None:
        return

    current_time = timeutil.now().astimezone(UTC)
    effective_due_at = normalized_due_at if normalized_due_at is not None else current_time
    delivered_at = current_time if normalized_due_at is None else None

    row = Notification(
        user_id=user_id,
        activity_id=activity_id,
        type=type.value,
        title_vi=title_vi,
        message_vi=message_vi,
        payload=payload.model_dump(mode="json"),
        dedupe_key=dedupe_key,
        due_at=effective_due_at,
        delivered_at=delivered_at,
        read_at=None,
        cancelled=False,
    )

    begin_nested = getattr(db, "begin_nested", None)
    if callable(begin_nested):
        try:
            with begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:
            return
    else:
        db.add(row)
        db.flush()


def cancel_pending(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
    types: list[NotificationType],
) -> int:
    """Cancel undelivered notifications for a user and activity matching ``types``."""
    if not types:
        return 0
    type_values = [item.value for item in types]
    stmt = (
        update(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.activity_id == activity_id,
            Notification.type.in_(type_values),
            Notification.delivered_at.is_(None),
            Notification.cancelled.is_(False),
        )
        .values(cancelled=True)
    )
    result = db.execute(stmt)
    return int(result.rowcount or 0)


def list_notifications(
    db: Session,
    user_id: UUID,
    unread_only: bool = False,
    limit: int = 30,
) -> list[NotificationDTO]:
    """Return delivered, non-cancelled notifications belonging to ``user_id``."""
    if limit <= 0:
        return []
    stmt = select(Notification).where(
        Notification.user_id == user_id,
        Notification.delivered_at.is_not(None),
        Notification.cancelled.is_(False),
    )
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    stmt = stmt.order_by(Notification.delivered_at.desc(), Notification.created_at.desc()).limit(
        limit
    )
    rows = db.scalars(stmt).all()
    return [_to_dto(row) for row in rows]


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


def page_delivered_notifications(
    db: Session,
    user_id: UUID,
    *,
    since: datetime,
    after: tuple[datetime, UUID] | None = None,
    limit: int = 50,
) -> list[DeliveredNotification]:
    """Read a bounded, forward page including already-read rows for one owner."""
    stmt = _delivered_for(user_id).where(
        Notification.delivered_at >= _ensure_utc(since, field_name="since")
    )
    if after is not None:
        stmt = stmt.where(tuple_(Notification.delivered_at, Notification.id) > tuple_(*after))
    stmt = stmt.order_by(Notification.delivered_at, Notification.id).limit(max(0, min(limit, 100)))
    return [DeliveredNotification(_to_dto(row), row.delivered_at) for row in db.scalars(stmt)]


def get_delivered_notification(
    db: Session,
    user_id: UUID,
    notification_id: UUID,
) -> DeliveredNotification | None:
    """A removed, cancelled, pending or foreign notification is absent."""
    row = db.scalar(_delivered_for(user_id).where(Notification.id == notification_id))
    return DeliveredNotification(_to_dto(row), row.delivered_at) if row else None


def unread_count(db: Session, user_id: UUID) -> int:
    """Return the count of delivered, unread notifications for ``user_id``."""
    stmt = select(func.count(Notification.id)).where(
        Notification.user_id == user_id,
        Notification.delivered_at.is_not(None),
        Notification.cancelled.is_(False),
        Notification.read_at.is_(None),
    )
    return int(db.scalar(stmt) or 0)


def mark_read(db: Session, user_id: UUID, notification_id: UUID) -> None:
    """Mark one delivered notification as read; raises ``NotFoundError`` if not owned."""
    row = db.scalar(
        select(Notification).where(
            Notification.id == notification_id,
            Notification.user_id == user_id,
            Notification.delivered_at.is_not(None),
            Notification.cancelled.is_(False),
        )
    )
    if row is None:
        raise NotFoundError("Không tìm thấy thông báo.")
    if row.read_at is None:
        row.read_at = timeutil.now().astimezone(UTC)
        db.flush()


def mark_all_read(db: Session, user_id: UUID) -> None:
    """Mark all delivered unread notifications for ``user_id`` as read."""
    current_time = timeutil.now().astimezone(UTC)
    stmt = (
        update(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.delivered_at.is_not(None),
            Notification.cancelled.is_(False),
            Notification.read_at.is_(None),
        )
        .values(read_at=current_time)
    )
    db.execute(stmt)
