"""ORM models: regulation_versions, drl_categories, drl_rules (regulation_passages is P1).

Owner: M4 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

import uuid
from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import CheckConstraint, ForeignKey, Index, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.contracts.enums import RegulationStatus, TermScope
from app.models.base import (
    EMPTY_JSONB_OBJECT,
    EMPTY_TEXT_ARRAY,
    POINTS,
    Base,
    CreatedAtMixin,
    UUIDPrimaryKeyMixin,
    enum_check,
)

# Same dimension as activities.embedding (docs/02 §1).
PASSAGE_EMBEDDING_DIMENSIONS = 768
PASSAGE_MAX_CHARACTERS = 1200


class RegulationVersion(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """One version of the official ĐRL regulation, loaded from a YAML file (docs/02 §4.5)."""

    __tablename__ = "regulation_versions"

    code: Mapped[str] = mapped_column(unique=True)  # e.g. HCMUS-DRL-2025, TEST-FIXTURE-0
    name: Mapped[str]
    is_test_fixture: Mapped[bool]
    document_reference: Mapped[str | None]  # decision number / date / file name
    term_scope: Mapped[str]
    effective_from: Mapped[date | None]
    effective_to: Mapped[date | None]
    status: Mapped[str]
    approved_by: Mapped[str | None]  # the two reviewers
    file_sha256: Mapped[str | None]
    activated_at: Mapped[datetime | None]

    __table_args__ = (
        enum_check("term_scope", TermScope),
        enum_check("status", RegulationStatus),
        # INV-1: at most one active version (the partial unique index allows one row with
        # status = 'active', whatever its other columns).
        Index(
            "uq_regulation_versions_one_active",
            "status",
            unique=True,
            postgresql_where=text(f"status = '{RegulationStatus.ACTIVE.value}'"),
        ),
    )


class DrlCategory(UUIDPrimaryKeyMixin, Base):
    """A conduct-score category with its maximum (docs/02 §4.5); Σ max = 100 is a loader check."""

    __tablename__ = "drl_categories"

    regulation_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("regulation_versions.id", ondelete="CASCADE")
    )
    code: Mapped[str]
    name: Mapped[str]
    max_points: Mapped[float] = mapped_column(POINTS)
    aliases: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )
    position: Mapped[int]

    __table_args__ = (UniqueConstraint("regulation_version_id", "code"),)


class DrlRule(UUIDPrimaryKeyMixin, Base):
    """One rule of a regulation version: conditions, points and the citation (docs/02 §4.5)."""

    __tablename__ = "drl_rules"

    regulation_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("regulation_versions.id", ondelete="CASCADE")
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("drl_categories.id", ondelete="CASCADE")
    )
    code: Mapped[str]
    description: Mapped[str]
    conditions: Mapped[Any] = mapped_column(
        JSONB, nullable=False, server_default=text(EMPTY_JSONB_OBJECT)
    )  # RuleConditions
    points_min: Mapped[float | None] = mapped_column(POINTS)
    points_max: Mapped[float | None] = mapped_column(POINTS)  # null = qualitative
    per_term_cap: Mapped[float | None] = mapped_column(POINTS)
    citation: Mapped[str]
    source_text: Mapped[str]  # verbatim
    specificity: Mapped[int] = mapped_column(server_default=text("0"))

    __table_args__ = (
        UniqueConstraint("regulation_version_id", "code"),
        CheckConstraint("points_min >= 0", name="points_min_nonnegative"),
        CheckConstraint("points_max >= 0", name="points_max_nonnegative"),
        CheckConstraint("points_max >= points_min", name="points_range"),
    )


class RegulationPassage(UUIDPrimaryKeyMixin, Base):
    """P1 (DRL-04): a chunk of the regulation text with its embedding, for "Vì sao?"."""

    __tablename__ = "regulation_passages"

    regulation_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("regulation_versions.id", ondelete="CASCADE")
    )
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drl_rules.id", ondelete="SET NULL")
    )
    heading: Mapped[str]
    text: Mapped[str]
    embedding: Mapped[list[float] | None] = mapped_column(Vector(PASSAGE_EMBEDDING_DIMENSIONS))

    __table_args__ = (
        CheckConstraint(f"char_length(text) <= {PASSAGE_MAX_CHARACTERS}", name="text_max_1200"),
        Index(
            "ix_regulation_passages_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )
