"""ORM models: raw_announcements.

Owner: M9 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import ForeignKey, Index, text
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

    __table_args__ = (
        enum_check("input_type", InputType),
        enum_check("fetch_status", FetchStatus),
        enum_check("status", RawStatus),
        Index("ix_raw_announcements_content_hash", "content_hash"),
        Index("ix_raw_announcements_url", "url"),
    )


# (submitted_by, created_at desc): "my submissions, newest first" (docs/02 §4.2).
Index(
    "ix_raw_announcements_submitted_by_created_at",
    RawAnnouncement.submitted_by,
    RawAnnouncement.created_at.desc(),
)
