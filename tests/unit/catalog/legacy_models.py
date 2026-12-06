"""ORM models: activities, activity_sessions, activity_source_links, activity_revisions.

Owner: M6 | Layer: data | Status: implementation (M6-009)
SQLAlchemy ORM models of this owner's tables (docs/02 §4.4).
Only the owning module imports them.
Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
"""

from __future__ import annotations

import threading
import uuid as uuid_pkg
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    RejectReason,
    RevisionReason,
    ValueSource,
)
from app.modules.catalog.storage import _CatalogModelsBundle

__all__ = [
    "_catalog_models_for",
]


# Private thread-safe registry to ensure idempotent model declaration per DeclarativeBase
_registry: dict[type[DeclarativeBase], tuple[Callable[[], datetime], _CatalogModelsBundle]] = {}
_registry_lock = threading.Lock()


def _empty_list(context: Any = None) -> list[Any]:
    """Return a fresh empty list for column defaults."""
    return []


def _empty_dict(context: Any = None) -> dict[str, Any]:
    """Return a fresh empty dict for column defaults."""
    return {}


def _catalog_models_for(
    base: type[DeclarativeBase],
    *,
    now_fn: Callable[[], datetime],
) -> _CatalogModelsBundle:
    """Explicit private factory binding M6 catalog ORM classes to an injected DeclarativeBase and clock.

    [seam]
    Prepares SQLAlchemy 2.0 typed mappings pending M1 platform declarative base
    and core timeutil integration. Does not perform database I/O, connect to PostgreSQL,
    or invoke now_fn at declaration time.

    Parameters:
        base: The DeclarativeBase subclass to map the tables against.
        now_fn: Callable returning the current timezone-aware UTC datetime.

    Returns:
        _CatalogModelsBundle containing (Activity, ActivitySession, ActivitySourceLink, ActivityRevision).

    Raises:
        TypeError: If base is not a DeclarativeBase subclass or now_fn is not callable.
        ValueError: If base is already bound with a different now_fn callback.
    """
    if not (isinstance(base, type) and issubclass(base, DeclarativeBase)):
        raise TypeError(f"base must be a subclass of DeclarativeBase, got {base!r}")
    if not callable(now_fn):
        raise TypeError(f"now_fn must be callable, got {now_fn!r}")

    with _registry_lock:
        if base in _registry:
            cached_fn, cached_bundle = _registry[base]
            if cached_fn is not now_fn:
                raise ValueError(
                    f"Base {base!r} is already bound to a different clock callback. "
                    "Cannot rebind with a different now_fn."
                )
            return cached_bundle

        # Lazy timestamp default wrapper evaluated during flush; never invoked at factory declaration.
        def _timestamp_default(context: Any = None) -> datetime:
            ts = now_fn()
            if not isinstance(ts, datetime):
                raise TypeError(f"now_fn must return datetime, got {type(ts).__name__}")
            if ts.tzinfo is None or ts.utcoffset() != timedelta(0):
                raise ValueError(f"now_fn must return timezone-aware UTC datetime, got {ts}")
            return ts

        class Activity(base):
            __tablename__ = "activities"

            id: Mapped[uuid_pkg.UUID] = mapped_column(
                UUID(as_uuid=True), primary_key=True, default=uuid_pkg.uuid4
            )
            title: Mapped[str] = mapped_column(Text, nullable=False)
            summary: Mapped[str | None] = mapped_column(Text, nullable=True)
            organizer: Mapped[str | None] = mapped_column(Text, nullable=True)
            format: Mapped[str | None] = mapped_column(Text, nullable=True)
            location_text: Mapped[str | None] = mapped_column(Text, nullable=True)
            campus_code: Mapped[str | None] = mapped_column(Text, nullable=True)
            online_platform: Mapped[str | None] = mapped_column(Text, nullable=True)
            start_at: Mapped[datetime | None] = mapped_column(
                TIMESTAMP(timezone=True), nullable=True
            )
            start_has_time: Mapped[bool] = mapped_column(
                Boolean, nullable=False, default=False, server_default=text("false")
            )
            end_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
            attendance_requirement: Mapped[str] = mapped_column(
                Text,
                nullable=False,
                default=AttendanceRequirement.UNKNOWN.value,
                server_default=text("'unknown'"),
            )
            registration_url: Mapped[str | None] = mapped_column(Text, nullable=True)
            registration_deadline: Mapped[datetime | None] = mapped_column(
                TIMESTAMP(timezone=True), nullable=True
            )
            eligibility: Mapped[dict[str, Any]] = mapped_column(
                JSONB, nullable=False, default=_empty_dict, server_default=text("'{}'::jsonb")
            )
            roles_offered: Mapped[list[str]] = mapped_column(
                ARRAY(Text),
                nullable=False,
                default=_empty_list,
                server_default=text("'{}'::text[]"),
            )
            required_evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
            tags: Mapped[list[str]] = mapped_column(
                ARRAY(Text),
                nullable=False,
                default=_empty_list,
                server_default=text("'{}'::text[]"),
            )
            explicit_drl: Mapped[list[Any]] = mapped_column(
                JSONB, nullable=False, default=_empty_list, server_default=text("'[]'::jsonb")
            )
            status: Mapped[str] = mapped_column(Text, nullable=False)
            schedule_postponed: Mapped[bool] = mapped_column(
                Boolean, nullable=False, default=False, server_default=text("false")
            )
            reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
            merged_into_id: Mapped[uuid_pkg.UUID | None] = mapped_column(
                UUID(as_uuid=True),
                ForeignKey("activities.id", ondelete="SET NULL"),
                nullable=True,
            )
            confidence_level: Mapped[str] = mapped_column(Text, nullable=False)
            missing_fields: Mapped[list[str]] = mapped_column(
                ARRAY(Text),
                nullable=False,
                default=_empty_list,
                server_default=text("'{}'::text[]"),
            )
            warnings: Mapped[list[Any]] = mapped_column(
                JSONB, nullable=False, default=_empty_list, server_default=text("'[]'::jsonb")
            )
            uncertain_fields: Mapped[list[Any]] = mapped_column(
                JSONB, nullable=False, default=_empty_list, server_default=text("'[]'::jsonb")
            )
            year_inferred: Mapped[bool] = mapped_column(
                Boolean, nullable=False, default=False, server_default=text("false")
            )
            field_evidence: Mapped[dict[str, Any]] = mapped_column(
                JSONB, nullable=False, default=_empty_dict, server_default=text("'{}'::jsonb")
            )
            field_sources: Mapped[dict[str, Any]] = mapped_column(
                JSONB, nullable=False, default=_empty_dict, server_default=text("'{}'::jsonb")
            )
            confirmed_by: Mapped[uuid_pkg.UUID | None] = mapped_column(
                UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
            )
            confirmed_at: Mapped[datetime | None] = mapped_column(
                TIMESTAMP(timezone=True), nullable=True
            )
            embedding: Mapped[Any | None] = mapped_column(Vector(768), nullable=True)
            canonical_url: Mapped[str | None] = mapped_column(Text, nullable=True)
            created_by: Mapped[uuid_pkg.UUID | None] = mapped_column(
                UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
            )
            last_retrieved_at: Mapped[datetime | None] = mapped_column(
                TIMESTAMP(timezone=True), nullable=True
            )
            created_at: Mapped[datetime] = mapped_column(
                TIMESTAMP(timezone=True), nullable=False, default=_timestamp_default
            )
            updated_at: Mapped[datetime] = mapped_column(
                TIMESTAMP(timezone=True),
                nullable=False,
                default=_timestamp_default,
                onupdate=_timestamp_default,
            )

            # Child relationships (cascade delete-orphan within M6 catalog domain)
            sessions: Mapped[list[ActivitySession]] = relationship(
                lambda: ActivitySession,
                back_populates="activity",
                cascade="all, delete-orphan",
                order_by=lambda: ActivitySession.position,
            )
            source_links: Mapped[list[ActivitySourceLink]] = relationship(
                lambda: ActivitySourceLink,
                back_populates="activity",
                cascade="all, delete-orphan",
            )
            revisions: Mapped[list[ActivityRevision]] = relationship(
                lambda: ActivityRevision,
                back_populates="activity",
                cascade="all, delete-orphan",
                order_by=lambda: ActivityRevision.created_at,
            )

            __table_args__ = (
                CheckConstraint(
                    f"format IS NULL OR format IN {tuple(e.value for e in ActivityFormat)}",
                    name="ck_activities_format",
                ),
                CheckConstraint(
                    f"attendance_requirement IN {tuple(e.value for e in AttendanceRequirement)}",
                    name="ck_activities_attendance_requirement",
                ),
                CheckConstraint(
                    f"status IN {tuple(e.value for e in ActivityStatus)}",
                    name="ck_activities_status",
                ),
                CheckConstraint(
                    f"reject_reason IS NULL OR reject_reason IN {tuple(e.value for e in RejectReason)}",
                    name="ck_activities_reject_reason",
                ),
                CheckConstraint(
                    f"confidence_level IN {tuple(e.value for e in ConfidenceLevel)}",
                    name="ck_activities_confidence_level",
                ),
                Index("ix_activities_status_start_at", "status", "start_at"),
                Index("ix_activities_created_by_status", "created_by", "status"),
                Index("ix_activities_canonical_url", "canonical_url"),
                Index("ix_activities_tags", "tags", postgresql_using="gin"),
                Index(
                    "ix_activities_embedding_hnsw",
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

        class ActivitySession(base):
            __tablename__ = "activity_sessions"

            id: Mapped[uuid_pkg.UUID] = mapped_column(
                UUID(as_uuid=True), primary_key=True, default=uuid_pkg.uuid4
            )
            activity_id: Mapped[uuid_pkg.UUID] = mapped_column(
                UUID(as_uuid=True),
                ForeignKey("activities.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            )
            label: Mapped[str | None] = mapped_column(Text, nullable=True)
            start_at: Mapped[datetime | None] = mapped_column(
                TIMESTAMP(timezone=True), nullable=True
            )
            start_has_time: Mapped[bool] = mapped_column(
                Boolean, nullable=False, default=False, server_default=text("false")
            )
            end_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
            location_text: Mapped[str | None] = mapped_column(Text, nullable=True)
            campus_code: Mapped[str | None] = mapped_column(Text, nullable=True)
            position: Mapped[int] = mapped_column(Integer, nullable=False)

            activity: Mapped[Activity] = relationship(
                lambda: Activity,
                back_populates="sessions",
            )

        class ActivitySourceLink(base):
            __tablename__ = "activity_source_links"

            id: Mapped[uuid_pkg.UUID] = mapped_column(
                UUID(as_uuid=True), primary_key=True, default=uuid_pkg.uuid4
            )
            activity_id: Mapped[uuid_pkg.UUID] = mapped_column(
                UUID(as_uuid=True),
                ForeignKey("activities.id", ondelete="CASCADE"),
                nullable=False,
            )
            raw_announcement_id: Mapped[uuid_pkg.UUID] = mapped_column(
                UUID(as_uuid=True),
                ForeignKey("raw_announcements.id", ondelete="CASCADE"),
                nullable=False,
            )
            url: Mapped[str | None] = mapped_column(Text, nullable=True)
            first_seen_at: Mapped[datetime] = mapped_column(
                TIMESTAMP(timezone=True), nullable=False, default=_timestamp_default
            )
            last_seen_at: Mapped[datetime] = mapped_column(
                TIMESTAMP(timezone=True), nullable=False, default=_timestamp_default
            )

            activity: Mapped[Activity] = relationship(
                lambda: Activity,
                back_populates="source_links",
            )

            __table_args__ = (
                UniqueConstraint(
                    "activity_id",
                    "raw_announcement_id",
                    name="uq_activity_source_links_activity_raw",
                ),
            )

        class ActivityRevision(base):
            __tablename__ = "activity_revisions"

            id: Mapped[uuid_pkg.UUID] = mapped_column(
                UUID(as_uuid=True), primary_key=True, default=uuid_pkg.uuid4
            )
            activity_id: Mapped[uuid_pkg.UUID] = mapped_column(
                UUID(as_uuid=True),
                ForeignKey("activities.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            )
            changes: Mapped[list[Any]] = mapped_column(
                JSONB, nullable=False, default=_empty_list, server_default=text("'[]'::jsonb")
            )
            value_source: Mapped[str] = mapped_column(Text, nullable=False)
            is_significant: Mapped[bool] = mapped_column(Boolean, nullable=False)
            drl_relevant: Mapped[bool] = mapped_column(Boolean, nullable=False)
            change_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
            source_raw_announcement_id: Mapped[uuid_pkg.UUID | None] = mapped_column(
                UUID(as_uuid=True),
                ForeignKey("raw_announcements.id", ondelete="SET NULL"),
                nullable=True,
            )
            changed_by: Mapped[uuid_pkg.UUID | None] = mapped_column(
                UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
            )
            reason: Mapped[str] = mapped_column(Text, nullable=False)
            created_at: Mapped[datetime] = mapped_column(
                TIMESTAMP(timezone=True), nullable=False, default=_timestamp_default
            )

            activity: Mapped[Activity] = relationship(
                lambda: Activity,
                back_populates="revisions",
            )

            __table_args__ = (
                CheckConstraint(
                    f"value_source IN {tuple(e.value for e in ValueSource)}",
                    name="ck_activity_revisions_value_source",
                ),
                CheckConstraint(
                    f"reason IN {tuple(e.value for e in RevisionReason)}",
                    name="ck_activity_revisions_reason",
                ),
            )

        bundle = _CatalogModelsBundle(
            Activity=Activity,
            ActivitySession=ActivitySession,
            ActivitySourceLink=ActivitySourceLink,
            ActivityRevision=ActivityRevision,
        )
        _registry[base] = (now_fn, bundle)
        return bundle
