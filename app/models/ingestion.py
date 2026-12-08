"""ORM models: raw_announcements, raw_media.

Owner: M9 | Layer: data | Status: implemented (T1.3; Plan 4B: Facebook source columns, queue claim, raw_media)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, LargeBinary, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.contracts.enums import FetchStatus, InputType, RawStatus
from app.models.base import EMPTY_JSONB_ARRAY, Base, CreatedAtMixin, UUIDPrimaryKeyMixin, enum_check


class RawAnnouncement(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """A submitted announcement (text, URL or poster), saved before any LLM call (IO-50).

    Append-only except `status`, `outcome` and `extraction_prompt_version` (docs/02 §1, INV-6).
    """

    __tablename__ = "raw_announcements"

    input_type: Mapped[str]
    # SET NULL: deleting a user keeps the public content but removes the link (docs/02 §6).
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    url: Mapped[str | None]  # canonicalized (core.urls.canonicalize_url)
    raw_text: Mapped[str | None]  # normalized text; null if the fetch failed
    content_hash: Mapped[str | None]  # SHA-256 of raw_text
    reference_date: Mapped[date]  # publish date if found, else submission date (local)
    extraction_prompt_version: Mapped[str | None]  # e.g. extraction/v3 (v1.3)
    fetch_status: Mapped[str]
    fetch_error: Mapped[str | None]
    status: Mapped[str]
    outcome: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_ARRAY)
    )  # list of PipelineOutcome
    # Plan 4B (pushed sources, today only the Facebook crawler). Null for text/URL/poster input.
    source: Mapped[str | None]  # "facebook"
    source_post_id: Mapped[str | None]  # idempotency key with `source`
    source_page_id: Mapped[str | None]  # independent-source key for moderation (Plan 4A)
    # Queue claim of `process-ingest-queue`: set when a run takes the row, cleared when it ends.
    claimed_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))

    __table_args__ = (
        enum_check("input_type", InputType),
        enum_check("fetch_status", FetchStatus),
        enum_check("status", RawStatus),
        CheckConstraint("source IN ('facebook')", name="source_valid"),
        CheckConstraint(
            "(source IS NULL) = (source_post_id IS NULL)", name="source_post_id_with_source"
        ),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        Index("ix_raw_announcements_content_hash", "content_hash"),
        Index("ix_raw_announcements_url", "url"),
        # One raw row per pushed post: a resend answers 200 without a new row (Plan 4B §5).
        Index(
            "uq_raw_announcements_source_post",
            "source",
            "source_post_id",
            unique=True,
            postgresql_where=text("source IS NOT NULL"),
        ),
        # The queue reads only pushed rows that wait or are being processed.
        Index(
            "ix_raw_announcements_source_queue",
            "status",
            "created_at",
            postgresql_where=text("source IS NOT NULL AND status IN ('received', 'processing')"),
        ),
    )


# (submitted_by, created_at desc): "my submissions, newest first" (docs/02 §4.2).
Index(
    "ix_raw_announcements_submitted_by_created_at",
    RawAnnouncement.submitted_by,
    RawAnnouncement.created_at.desc(),
)


class RawMedia(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """A pushed post image kept only until its text is transcribed (Plan 4B §6).

    Time-limited exception to IO-57 (CR Plan 4B): the queue deletes every row of a raw
    announcement as soon as that announcement leaves the queue, whatever the result.
    """

    __tablename__ = "raw_media"

    raw_announcement_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("raw_announcements.id", ondelete="CASCADE")
    )
    position: Mapped[int]  # 0..3, order of the parts in the request
    mime: Mapped[str]
    sha256: Mapped[str]
    data: Mapped[bytes] = mapped_column(LargeBinary)

    __table_args__ = (
        CheckConstraint("mime IN ('image/jpeg', 'image/png', 'image/webp')", name="mime_allowed"),
        CheckConstraint("position >= 0 AND position < 4", name="position_range"),
        Index("uq_raw_media_raw_position", "raw_announcement_id", "position", unique=True),
    )
