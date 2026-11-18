"""ORM models: extraction_runs.

Owner: M2 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M02_AI_Extraction.md
"""

import uuid
from typing import Any

from sqlalchemy import ForeignKey, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.contracts.enums import ExtractionStatus
from app.models.base import EMPTY_JSONB_ARRAY, Base, CreatedAtMixin, UUIDPrimaryKeyMixin, enum_check


class ExtractionRun(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """One extraction attempt on one raw announcement; append-only (docs/02 §4.3)."""

    __tablename__ = "extraction_runs"

    raw_announcement_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("raw_announcements.id", ondelete="CASCADE"), index=True
    )
    model_id: Mapped[str]
    prompt_version: Mapped[str]  # e.g. extraction/v3
    status: Mapped[str]
    # Null when the model produced no valid output (status invalid / failed).
    output_json: Mapped[Any | None] = mapped_column(JSONB)  # validated ExtractionOutputLLM
    normalized_json: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_ARRAY)
    )  # list of NormalizedActivity
    warnings: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_ARRAY)
    )  # list of FieldWarning
    latency_ms: Mapped[int | None]

    __table_args__ = (enum_check("status", ExtractionStatus),)
