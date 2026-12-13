"""In-app notification store: notify, cancel_pending, list, unread count, mark read.

Owner: M4 | Layer: L1 | Status: implemented (T4.6)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.6, docs/handoff/Module_IO_Rules.md §10.4
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select, text, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationDTO, NotificationPayload
from app.core import timeutil
from app.core.errors import NotFoundError, ValidationError
from app.models.notifications import Notification
from app.modules.notifications.delivery import deliver_due_notifications
from app.modules.notifications.read_model import DeliveredNotification as DeliveredNotification
from app.modules.notifications.read_model import (
    _delivered_for,
    _ensure_utc,
    _to_dto,
    is_catalog_removal,
    plan_review_link,
    recent_activity_changes,
)

TRACKER_REMINDER_TYPES: tuple[NotificationType, ...] = (
    NotificationType.REMINDER_DEADLINE,
    NotificationType.REMINDER_START,
    NotificationType.TIME_UNKNOWN,
)
_TRACKER_REMINDER_TYPE_SET = frozenset(TRACKER_REMINDER_TYPES)


@dataclass(frozen=True)
class ReminderSpec:
    """One desired tracker reminder for ``reconcile_reminders`` (M8 -> M4)."""

    type: NotificationType
    due_at: datetime
    title_vi: str
    message_vi: str
    payload: NotificationPayload


@dataclass(frozen=True)
class ReminderReconcileResult:
    """Summary of reminder row mutations performed by ``reconcile_reminders``."""

    created: int = 0
    kept: int = 0
    restored: int = 0
    cancelled: int = 0
    delivered_preserved: int = 0


__all__ = [
    "TRACKER_REMINDER_TYPES",
    "ReminderReconcileResult",
    "ReminderSpec",
    "cancel_pending",
    "deliver_due_notifications",
    "dismiss_verification_notifications",
    "get_delivered_notification",
    "is_catalog_removal",
    "page_delivered_notifications",
    "recent_activity_changes",
    "plan_review_link",
    "list_notifications",
    "mark_all_read",
    "mark_read",
    "notify",
    "reconcile_reminders",
    "unread_count",
]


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

    if type == NotificationType.MODERATION_DECISION:
        if activity_id is None:
            raise ValidationError(
                "Thông báo kết quả duyệt bài cần mã hoạt động.",
                details={"activity_id": "Thiếu activity_id."},
            )
        rev_part = str(payload.revision_id) if payload.revision_id is not None else "decision"
        return f"moderation_decision:{user_id}:{activity_id}:{rev_part}"

    raise ValidationError(
        "Loại thông báo không được hỗ trợ.",
        details={"type": str(type)},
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

    existing = select(Notification.id).where(Notification.dedupe_key == dedupe_key)
    if db.scalars(existing).first() is not None:
        return

    current_time = timeutil.now().astimezone(UTC)
    effective_due_at = normalized_due_at if normalized_due_at is not None else current_time
    delivered_at = current_time if normalized_due_at is None else None

    if (
        type == NotificationType.ACTIVITY_CHANGED
        and activity_id
        and is_catalog_removal(payload.changes)
    ):
        # Close older mail even if the student reads the removal before the next
        # mail tick. Keep delivered web history and start a fresh retry budget.
        db.execute(
            update(Notification)
            .where(
                Notification.user_id == user_id,
                Notification.activity_id == activity_id,
                Notification.type == type.value,
                Notification.email_done_at.is_(None),
                Notification.dedupe_key != dedupe_key,
            )
            .values(email_done_at=current_time)
        )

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
            # Only a concurrent insert of this notice is a successful no-op.
            if not db.is_active or db.scalars(existing).first() is None:
                raise
    else:
        db.add(row)
        db.flush()


def _is_postgresql(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def _lock_user_activity_reminders(db: Session, user_id: UUID, activity_id: UUID) -> None:
    """Serialize concurrent reminder reconciliations for one ``(user_id, activity_id)``."""
    if not _is_postgresql(db):
        return
    digest = hashlib.sha256(f"reconcile_reminders:{user_id}:{activity_id}".encode()).digest()
    lock_key = int.from_bytes(digest[:8], "big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})


def _is_catchup_eligible(payload: NotificationPayload, now: datetime) -> bool:
    """Match ``delivery.py`` catch-up rules: valid while ``activity_end_at`` has not passed."""
    if payload.activity_end_at is None:
        return True
    return payload.activity_end_at.astimezone(UTC) >= now


def reconcile_reminders(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
    desired: Sequence[ReminderSpec],
    *,
    managed_types: Sequence[NotificationType] = TRACKER_REMINDER_TYPES,
) -> ReminderReconcileResult:
    """Reconcile tracker-managed reminder rows for ``(user_id, activity_id)`` in one transaction.

    Caller owns commit/rollback (IO-06). Only Tracker reminder types
    (``reminder_deadline``, ``reminder_start``, ``time_unknown``) are allowed; non-reminder
    notifications are never touched. Delivered rows keep their ``id``, ``delivered_at`` and
    ``read_at`` untouched so web and Discord mirrors never re-send them.
    """
    scoped_types = tuple(dict.fromkeys(managed_types))
    if not scoped_types:
        raise ValidationError(
            "Danh sách loại nhắc nhở cần đối soát không được rỗng.",
            details={"managed_types": "Cần ít nhất một loại nhắc nhở của Tracker."},
        )
    invalid_types = [item.value for item in scoped_types if item not in _TRACKER_REMINDER_TYPE_SET]
    if invalid_types:
        raise ValidationError(
            "Chỉ hỗ trợ đối soát các loại nhắc nhở của Tracker.",
            details={"managed_types": ", ".join(invalid_types)},
        )
    scoped_set = frozenset(scoped_types)

    desired_by_key: dict[str, tuple[ReminderSpec, datetime]] = {}
    for item in desired:
        if item.type not in scoped_set:
            raise ValidationError(
                "Loại nhắc nhở không nằm trong phạm vi đối soát.",
                details={"type": item.type.value},
            )
        if item.payload.activity_end_at is not None:
            _ensure_utc(item.payload.activity_end_at, field_name="activity_end_at")
        normalized_due_at = _ensure_utc(item.due_at, field_name="due_at")
        key = _build_dedupe_key(
            user_id=user_id,
            type=item.type,
            activity_id=activity_id,
            payload=item.payload,
            due_at=normalized_due_at,
        )
        desired_by_key[key] = (item, normalized_due_at)

    _lock_user_activity_reminders(db, user_id, activity_id)

    current_time = timeutil.now().astimezone(UTC)
    stmt = (
        select(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.activity_id == activity_id,
            Notification.type.in_([item.value for item in scoped_types]),
        )
        .order_by(Notification.id)
        .execution_options(populate_existing=True)
    )
    if _is_postgresql(db):
        stmt = stmt.with_for_update()

    existing_rows = list(db.scalars(stmt).all())
    existing_by_key = {row.dedupe_key: row for row in existing_rows}

    created = 0
    kept = 0
    restored = 0
    cancelled = 0
    delivered_preserved = 0

    for row in existing_rows:
        if row.delivered_at is not None:
            delivered_preserved += 1
            continue

        target = desired_by_key.get(row.dedupe_key)
        if target is None:
            if not row.cancelled:
                row.cancelled = True
                cancelled += 1
            continue

        spec, normalized_due_at = target
        payload_data = spec.payload.model_dump(mode="json")

        if not row.cancelled:
            if normalized_due_at > current_time or _is_catchup_eligible(spec.payload, current_time):
                row.due_at = normalized_due_at
                row.title_vi = spec.title_vi
                row.message_vi = spec.message_vi
                row.payload = payload_data
                kept += 1
            else:
                row.cancelled = True
                cancelled += 1
        elif normalized_due_at > current_time:
            row.cancelled = False
            row.due_at = normalized_due_at
            row.title_vi = spec.title_vi
            row.message_vi = spec.message_vi
            row.payload = payload_data
            restored += 1

    for key, (spec, normalized_due_at) in desired_by_key.items():
        if key in existing_by_key:
            continue
        if normalized_due_at <= current_time:
            continue
        row = Notification(
            user_id=user_id,
            activity_id=activity_id,
            type=spec.type.value,
            title_vi=spec.title_vi,
            message_vi=spec.message_vi,
            payload=spec.payload.model_dump(mode="json"),
            dedupe_key=key,
            due_at=normalized_due_at,
            delivered_at=None,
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
                continue
        else:
            db.add(row)
            db.flush()
        created += 1

    db.flush()
    return ReminderReconcileResult(
        created=created,
        kept=kept,
        restored=restored,
        cancelled=cancelled,
        delivered_preserved=delivered_preserved,
    )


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


def dismiss_verification_notifications(
    db: Session,
    user_id: UUID,
    task_ids: Sequence[UUID],
) -> int:
    """Remove delivered or pending `verification_needed` notifications for closed `task_ids`.

    Marks matching notifications `cancelled=True` so they disappear from both
    `list_notifications` and `unread_count` (bell badge) while leaving other open tasks
    and other notification types intact. Never commits the session.
    """
    unique_ids = list(dict.fromkeys(task_ids))
    if not unique_ids:
        return 0
    dedupe_keys = [f"verification_needed:{tid}" for tid in unique_ids]
    stmt = (
        update(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.type == NotificationType.VERIFICATION_NEEDED.value,
            Notification.dedupe_key.in_(dedupe_keys),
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


def _notification_page(
    db: Session, user_id: UUID, *, unread_only: bool, before: tuple[datetime, UUID] | None
) -> tuple[list[DeliveredNotification], bool]:
    """Read one owner-scoped page and indicate whether older items exist."""
    stmt = _delivered_for(user_id)
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    if before is not None:
        stmt = stmt.where(tuple_(Notification.delivered_at, Notification.id) < tuple_(*before))
    rows = db.scalars(
        stmt.order_by(Notification.delivered_at.desc(), Notification.id.desc()).limit(31)
    ).all()
    return [DeliveredNotification(_to_dto(row), row.delivered_at) for row in rows[:30]], len(
        rows
    ) > 30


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
