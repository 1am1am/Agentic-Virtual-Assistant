"""ORM models: notifications.

Owner: M4 | Layer: data | Status: implemented (T1.3; change-email state columns, migration 0011)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.contracts.enums import NotificationType
from app.models.base import (
    EMPTY_JSONB_OBJECT,
    Base,
    CreatedAtMixin,
    UUIDPrimaryKeyMixin,
    enum_check,
)


class Notification(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """An in-app notification or reminder (docs/02 §4.5). INV-7: no duplicate `dedupe_key`."""

    __tablename__ = "notifications"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    activity_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE")
    )
    type: Mapped[str]
    title_vi: Mapped[str]
    message_vi: Mapped[str]
    payload: Mapped[Any] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_OBJECT)
    )  # NotificationPayload
    dedupe_key: Mapped[str] = mapped_column(unique=True)  # built by the notifications service
    due_at: Mapped[datetime]  # when it should appear
    delivered_at: Mapped[datetime | None]
    read_at: Mapped[datetime | None]
    cancelled: Mapped[bool] = mapped_column(server_default=text("false"))
    # Email copy of an `activity_changed` row. The other types never use these columns.
    email_attempts: Mapped[int] = mapped_column(server_default=text("0"))  # send attempts so far
    email_next_at: Mapped[datetime | None]  # no new attempt before this time (retry / claim)
    email_sent_at: Mapped[datetime | None]  # the SMTP server accepted the message
    email_done_at: Mapped[datetime | None]  # finished (sent, skipped or given up): never retried

    __table_args__ = (
        enum_check("type", NotificationType),
        Index(
            "ix_notifications_due_pending",
            "due_at",
            postgresql_where=text("delivered_at IS NULL AND NOT cancelled"),
        ),
        # The email job reads this every minute.
        Index(
            "ix_notifications_email_pending",
            "delivered_at",
            postgresql_where=text(
                "type = 'activity_changed' AND email_done_at IS NULL AND NOT cancelled"
            ),
        ),
    )


# (user_id, delivered_at desc): the bell and the notification list (docs/02 §4.5).
Index(
    "ix_notifications_user_id_delivered_at", Notification.user_id, Notification.delivered_at.desc()
)
