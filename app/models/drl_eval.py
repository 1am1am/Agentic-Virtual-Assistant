"""ORM models: drl_evaluations, drl_award_options, score_entries, term_targets; view activity_drl_filter.

Owner: M5 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.contracts.enums import (
    ConfidenceLevel,
    DRLBasis,
    OrganizerLevel,
    OverallBasis,
    ParticipantRole,
    ScoreSource,
    ScoreStage,
)
from app.models.base import (
    EMPTY_TEXT_ARRAY,
    POINTS,
    Base,
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_check,
)

# The view of docs/02 §4.6 (owned by M5). It is created by the initial migration and, in the
# database tests, right after `create_all`. It is NOT in Base.metadata (see catalog.ACTIVITY_DRL_FILTER
# for the read-only description M6 queries). Its four columns are a contract.
ACTIVITY_DRL_FILTER_VIEW_SQL = """\
CREATE VIEW activity_drl_filter AS
SELECT e.activity_id, e.overall_basis, c.code AS category_code, o.basis
FROM drl_evaluations e
JOIN drl_award_options o ON o.evaluation_id = e.id
LEFT JOIN drl_categories c ON c.id = o.category_id
WHERE e.is_current"""


class DrlEvaluation(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """One evaluation of an activity against a regulation version (docs/02 §4.6).

    Append-only except `is_current` (INV-6). INV-2: one current evaluation per activity.
    """

    __tablename__ = "drl_evaluations"

    activity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), index=True
    )
    regulation_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("regulation_versions.id", ondelete="RESTRICT")
    )
    evaluator_version: Mapped[str]  # e.g. rules-1.2.0+drl_tagger/v2
    drl_features: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )
    organizer_level: Mapped[str]
    overall_basis: Mapped[str]
    is_current: Mapped[bool]

    __table_args__ = (
        enum_check("organizer_level", OrganizerLevel),
        enum_check("overall_basis", OverallBasis),
        Index(
            "uq_drl_evaluations_one_current",
            "activity_id",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )


class DrlAwardOption(UUIDPrimaryKeyMixin, Base):
    """One way an activity can give points: explicit, estimated or unknown (append-only)."""

    __tablename__ = "drl_award_options"

    evaluation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("drl_evaluations.id", ondelete="CASCADE"), index=True
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drl_categories.id", ondelete="RESTRICT")
    )  # null for unknown
    basis: Mapped[str]
    points_min: Mapped[float | None] = mapped_column(POINTS)
    points_max: Mapped[float | None] = mapped_column(POINTS)
    role_condition: Mapped[str | None]
    combination_group: Mapped[int]  # same group = alternatives; different groups = additive
    confidence: Mapped[str]
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drl_rules.id", ondelete="RESTRICT")
    )
    explanation: Mapped[str]  # Vietnamese
    evidence_excerpt: Mapped[str | None]

    __table_args__ = (
        enum_check("basis", DRLBasis),
        enum_check("role_condition", ParticipantRole),
        enum_check("confidence", ConfidenceLevel),
        # INV-3: no estimated award without a rule (the LLM never invents points).
        CheckConstraint(
            f"basis <> '{DRLBasis.ESTIMATED.value}' OR rule_id IS NOT NULL",
            name="estimated_requires_rule",
        ),
        CheckConstraint("points_min >= 0", name="points_min_nonnegative"),
        CheckConstraint("points_max >= 0", name="points_max_nonnegative"),
        CheckConstraint("points_max >= points_min", name="points_range"),
    )


class ScoreEntry(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A conduct-score entry of a student: self-reported, system-estimated or official."""

    __tablename__ = "score_entries"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    term_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("terms.id", ondelete="RESTRICT"))
    category_code: Mapped[str]
    regulation_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("regulation_versions.id", ondelete="RESTRICT")
    )
    source_type: Mapped[str]
    points: Mapped[float] = mapped_column(POINTS)  # estimated: the minimum
    points_max: Mapped[float | None] = mapped_column(POINTS)  # estimated ranges only
    participation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("participations.id", ondelete="CASCADE")
    )
    award_option_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drl_award_options.id", ondelete="SET NULL")
    )
    superseded: Mapped[bool] = mapped_column(server_default=text("false"))
    stage: Mapped[str | None]  # set only for system_estimated (v1.3)
    note: Mapped[str | None]

    __table_args__ = (
        enum_check("source_type", ScoreSource),
        enum_check("stage", ScoreStage),
        # INV-5 (the part a CHECK can do): points are never negative. "<= category max" needs the
        # regulation, so the M5 service enforces it.
        CheckConstraint("points >= 0", name="points_nonnegative"),
        CheckConstraint("points_max >= points", name="points_range"),
        CheckConstraint(
            f"stage IS NULL OR source_type = '{ScoreSource.SYSTEM_ESTIMATED.value}'",
            name="stage_only_system_estimated",
        ),
        Index(
            "ix_score_entries_user_id_term_id_category_code", "user_id", "term_id", "category_code"
        ),
        # Idempotent sync_participation_scores: one system_estimated entry per (participation, option).
        Index(
            "uq_score_entries_system_estimated",
            "participation_id",
            "award_option_id",
            unique=True,
            postgresql_where=text(f"source_type = '{ScoreSource.SYSTEM_ESTIMATED.value}'"),
        ),
    )


class TermTarget(Base):
    """The student's target total (and optional per-category targets) for a term."""

    __tablename__ = "term_targets"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    term_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("terms.id", ondelete="CASCADE"), primary_key=True
    )
    target_total: Mapped[float] = mapped_column(POINTS, server_default=text("80"))
    per_category: Mapped[Any | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (CheckConstraint("target_total BETWEEN 0 AND 100", name="target_total_range"),)
