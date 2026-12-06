"""ORM models: activities, activity_sessions, activity_source_links, activity_revisions.

Owner: M6 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
"""

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Column,
    ForeignKey,
    Index,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    RejectReason,
    RevisionReason,
    ValueSource,
)
from app.models.base import (
    EMPTY_JSONB_ARRAY,
    EMPTY_JSONB_OBJECT,
    EMPTY_TEXT_ARRAY,
    Base,
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_check,
)

# Dimension of the embedding column (docs/02 §1: vector(768); the gateway returns 768 dims).
EMBEDDING_DIMENSIONS = 768


class Activity(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A published or pending activity (docs/02 §4.4).

    A `pending_confirmation` activity is visible only to `created_by` (INV-10, enforced by the M6
    service, not by the database).
    """

    __tablename__ = "activities"

    title: Mapped[str]
    summary: Mapped[str | None]
    organizer: Mapped[str | None]
    format: Mapped[str | None]
    location_text: Mapped[str | None]
    campus_code: Mapped[str | None]
    online_platform: Mapped[str | None]
    start_at: Mapped[datetime | None]
    start_has_time: Mapped[bool] = mapped_column(server_default=text("false"))
    end_at: Mapped[datetime | None]
    attendance_requirement: Mapped[str] = mapped_column(server_default=text("'unknown'"))
    registration_url: Mapped[str | None]
    registration_deadline: Mapped[datetime | None]
    eligibility: Mapped[Any] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_OBJECT)
    )  # EligibilityConstraints
    roles_offered: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )
    required_evidence: Mapped[str | None]
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )  # interest tags
    explicit_drl: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_ARRAY)
    )  # list of ExplicitDRLClaim
    status: Mapped[str]
    schedule_postponed: Mapped[bool] = mapped_column(server_default=text("false"))
    reject_reason: Mapped[str | None]
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("activities.id", ondelete="SET NULL")
    )
    confidence_level: Mapped[str]
    missing_fields: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )  # ActivityField values
    warnings: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_ARRAY)
    )  # list of FieldWarning
    uncertain_fields: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_ARRAY)
    )  # open ones only; cleared on confirmation
    year_inferred: Mapped[bool] = mapped_column(server_default=text("false"))
    field_evidence: Mapped[Any] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_OBJECT)
    )  # {field: verbatim excerpt}
    field_sources: Mapped[Any] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_OBJECT)
    )  # {ActivityField: "ai" | "user"}
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    confirmed_at: Mapped[datetime | None]
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    canonical_url: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )  # the submitter
    last_retrieved_at: Mapped[datetime | None]

    __table_args__ = (
        enum_check("format", ActivityFormat),
        enum_check("attendance_requirement", AttendanceRequirement),
        enum_check("status", ActivityStatus),
        enum_check("reject_reason", RejectReason),
        enum_check("confidence_level", ConfidenceLevel),
        # The composite index also serves queries on `status` alone (docs/02: "status; index").
        Index("ix_activities_status_start_at", "status", "start_at"),
        Index("ix_activities_created_by_status", "created_by", "status"),
        Index("ix_activities_canonical_url", "canonical_url"),
        Index("ix_activities_tags", "tags", postgresql_using="gin"),
        Index(
            "ix_activities_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index(
            "ix_activities_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
    )


class ActivitySession(UUIDPrimaryKeyMixin, Base):
    """One session of a multi-session activity (docs/02 §4.4)."""

    __tablename__ = "activity_sessions"

    activity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str | None]
    start_at: Mapped[datetime | None]
    start_has_time: Mapped[bool] = mapped_column(server_default=text("false"))
    end_at: Mapped[datetime | None]
    location_text: Mapped[str | None]
    campus_code: Mapped[str | None]
    position: Mapped[int]  # order of the session within the activity


class ActivitySourceLink(UUIDPrimaryKeyMixin, Base):
    """Which raw announcements describe an activity (docs/02 §4.4)."""

    __tablename__ = "activity_source_links"

    activity_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("activities.id", ondelete="CASCADE"))
    raw_announcement_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("raw_announcements.id", ondelete="CASCADE")
    )
    url: Mapped[str | None]
    first_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (UniqueConstraint("activity_id", "raw_announcement_id"),)


class ActivityRevision(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """One change of an activity, append-only (docs/02 §4.4, INV-6)."""

    __tablename__ = "activity_revisions"

    activity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), index=True
    )
    changes: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)  # list of FieldChange
    value_source: Mapped[str]
    is_significant: Mapped[bool]
    drl_relevant: Mapped[bool]
    change_summary: Mapped[str | None]  # template in P0; LLM sentence in P1
    source_raw_announcement_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("raw_announcements.id", ondelete="SET NULL")
    )
    changed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )  # null = system
    reason: Mapped[str]

    __table_args__ = (
        enum_check("value_source", ValueSource),
        enum_check("reason", RevisionReason),
    )


# Read-only description of the view `activity_drl_filter` (owned by M5, created in the initial
# migration), for M6 catalog filters and the `overall_basis` badge (IO-04). It lives on its OWN
# MetaData on purpose: `Base.metadata` (create_all, Alembic autogenerate) must not treat the view
# as a table, and M6 must not import M5's model file (IO-02). Its columns are a contract: see the
# view definition in docs/02 §4.6.
ACTIVITY_DRL_FILTER = Table(
    "activity_drl_filter",
    MetaData(),
    Column("activity_id", Uuid()),
    Column("overall_basis", Text),
    Column("category_code", Text),
    Column("basis", Text),
)
