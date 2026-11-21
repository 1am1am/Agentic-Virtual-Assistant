"""ORM models: participations, evidence.

Owner: M8 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md
"""

import uuid
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, UniqueConstraint, Uuid, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.contracts.enums import EvidenceKind, ParticipantRole, ParticipationStatus
from app.models.base import (
    EMPTY_JSONB_ARRAY,
    EMPTY_UUID_ARRAY,
    Base,
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_check,
)


class _UUIDListJSON(TypeDecorator[list[uuid.UUID]]):
    """SQLite-only stand-in for `uuid[]`: a JSON list of UUID strings (M8 unit tests only)."""

    impl = JSON
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return None if value is None else [str(v) for v in value]

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return None if value is None else [uuid.UUID(str(v)) for v in value]


# docs/02 §4.8 and spec §6.6.12: an evidence file is at most 5 MB. Read as 5 MiB (C3).
EVIDENCE_MAX_BYTES = 5 * 1024 * 1024


class Participation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A student's participation in an activity, from "interested" to "confirmed" (docs/02 §4.8).

    INV-4: one participation per user per activity. `status_history` is a JSON list of
    `{status, at}` (contract `StatusHistoryEntry`); the state machine itself is M8 code.
    """

    __tablename__ = "participations"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    activity_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("activities.id", ondelete="CASCADE"))
    term_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("terms.id", ondelete="RESTRICT"))
    status: Mapped[str]
    role: Mapped[str] = mapped_column(server_default=text(f"'{ParticipantRole.PARTICIPANT.value}'"))
    selected_session_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid()).with_variant(_UUIDListJSON(), "sqlite"),
        nullable=False,
        server_default=text(EMPTY_UUID_ARRAY),
    )
    evaluation_id_at_planning: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drl_evaluations.id", ondelete="SET NULL")
    )
    has_evidence: Mapped[bool] = mapped_column(server_default=text("false"))
    status_history: Mapped[Any] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"),
        nullable=False,
        server_default=text(EMPTY_JSONB_ARRAY),
    )
    note: Mapped[str | None]

    __table_args__ = (
        enum_check("status", ParticipationStatus),
        enum_check("role", ParticipantRole),
        UniqueConstraint("user_id", "activity_id"),
    )


class Evidence(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Proof of participation: a note or link in P0, a file in P1 (docs/02 §4.8).

    Evidence is personal data: it never reaches the LLM (IO-57).
    """

    __tablename__ = "evidence"

    participation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("participations.id", ondelete="CASCADE")
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str]
    text_or_url: Mapped[str | None]
    storage_key: Mapped[str | None]  # P1: where the file is stored
    mime_type: Mapped[str | None]
    size_bytes: Mapped[int | None]
    sha256: Mapped[str | None]

    __table_args__ = (
        enum_check("kind", EvidenceKind),
        CheckConstraint(f"size_bytes BETWEEN 0 AND {EVIDENCE_MAX_BYTES}", name="size_bytes_range"),
    )
