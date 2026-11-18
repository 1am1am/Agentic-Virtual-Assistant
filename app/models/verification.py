"""ORM models: verification_tasks, activity_feedback.

Owner: M9 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.contracts.enums import (
    ActivityField,
    FeedbackKind,
    FeedbackStatus,
    TaskStatus,
    VerificationTaskType,
)
from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin, enum_check

# Value of activity_feedback.field for "Thông tin đúng" feedback (docs/02 §4.2): not an ActivityField.
FEEDBACK_FIELD_ALL = "all"


class VerificationTask(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """A question the submitting student must answer (docs/02 §4.2; there is no moderator)."""

    __tablename__ = "verification_tasks"

    type: Mapped[str]
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    activity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), index=True
    )
    candidate_activity_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE")
    )  # possible duplicate
    raw_announcement_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("raw_announcements.id", ondelete="SET NULL")
    )
    payload: Mapped[Any] = mapped_column(JSONB, nullable=False)  # VerificationPayload
    status: Mapped[str] = mapped_column(index=True)
    answer: Mapped[Any | None] = mapped_column(JSONB)  # what the user chose
    answered_at: Mapped[datetime | None]
    expires_at: Mapped[datetime]  # created + 14 days (data/config/verification.yaml)

    __table_args__ = (
        enum_check("type", VerificationTaskType),
        enum_check("status", TaskStatus),
        Index("ix_verification_tasks_user_id_status", "user_id", "status"),
        # INV-12: one open task per (user, type, activity). A report_resolution task exists per
        # reported FIELD (M09 §7, payload.report_field), so the field joins the key; for the other
        # task types report_field is null, which coalesce turns into '' (contract change C-INV12,
        # see docs/notes/t1-3-model-notes.md).
        Index(
            "uq_verification_tasks_one_open",
            "user_id",
            "type",
            "activity_id",
            func.coalesce(payload["report_field"].astext, ""),
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
    )


class ActivityFeedback(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """A student's report "wrong" / "correct" about one field of a published activity."""

    __tablename__ = "activity_feedback"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    activity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str]
    field: Mapped[str]  # ActivityField value (data/vocab/report_fields.yaml) or 'all'
    suggested_value: Mapped[str | None]  # <= 300 chars
    status: Mapped[str] = mapped_column(server_default=text("'open'"))

    __table_args__ = (
        enum_check("kind", FeedbackKind),
        enum_check("field", ActivityField, extra=(FEEDBACK_FIELD_ALL,)),
        enum_check("status", FeedbackStatus),
        CheckConstraint("char_length(suggested_value) <= 300", name="suggested_value_max_300"),
        UniqueConstraint("user_id", "activity_id", "field", "kind"),
    )
