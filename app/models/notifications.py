"""ORM models: notifications.

Owner: M4 | Layer: data | Status: implemented (T1.3)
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

    __table_args__ = (
        enum_check("type", NotificationType),
        Index(
            "ix_notifications_due_pending",
            "due_at",
            postgresql_where=text("delivered_at IS NULL AND NOT cancelled"),
        ),
    )


# (user_id, delivered_at desc): the bell and the notification list (docs/02 §4.5).
Index(
    "ix_notifications_user_id_delivered_at", Notification.user_id, Notification.delivered_at.desc()
)
