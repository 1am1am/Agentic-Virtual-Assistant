"""Regulation, evaluation, score and useful-gain DTOs.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.6
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from uuid import UUID

from app.contracts.common import FrozenModel, PointRange
from app.contracts.enums import (
    ActivityFormat,
    ConfidenceLevel,
    DRLBasis,
    OrganizerLevel,
    OverallBasis,
    ParticipantRole,
    ParticipationStatus,
    ScoreSource,
    ScoreStage,
    TermScope,
)

# --- Regulation (M4) ---------------------------------------------------------------------------
# ĐRL features and category codes are plain strings declared in the active regulation YAML
# (ADR-09, IO-40); they are validated against RegulationDTO, not against an enum.


class CategoryDTO(FrozenModel):
    code: str
    name: str
    max_points: float
    position: int


class RuleConditions(FrozenModel):
    features_all: list[str] = []
    features_any: list[str] = []
    roles_any: list[ParticipantRole] = []
    formats_any: list[ActivityFormat] = []
    organizer_levels_any: list[OrganizerLevel] = []


class RuleDTO(FrozenModel):
    id: UUID
    code: str
    category_code: str
    description: str
    conditions: RuleConditions
    points_min: float | None
    points_max: float | None
    per_term_cap: float | None
    citation: str
    source_text: str
    specificity: int


class RegulationDTO(FrozenModel):
    id: UUID
    code: str
    name: str
    is_test_fixture: bool
    term_scope: TermScope
    categories: list[CategoryDTO]
    rules: list[RuleDTO]
    features: list[str]
    total_max: float = 100.0


class RulePassage(FrozenModel):  # P1
    id: UUID
    heading: str
    text: str
    rule_code: str | None
    score: float


# --- Evaluation (M5) ---------------------------------------------------------------------------


class AwardOptionDTO(FrozenModel):
    category_code: str | None
    category_name: str | None
    basis: DRLBasis
    points_min: float | None
    points_max: float | None
    role_condition: ParticipantRole | None
    combination_group: int
    confidence: ConfidenceLevel
    rule_code: str | None
    citation: str | None
    explanation: str
    evidence_excerpt: str | None


class EvaluationDTO(FrozenModel):
    id: UUID
    activity_id: UUID
    regulation_version_id: UUID
    regulation_code: str
    is_test_regulation: bool
    evaluator_version: str  # "rules-<semver>+drl_tagger/v<N>" (IO §12.3)
    overall_basis: OverallBasis
    drl_features: list[str]
    organizer_level: OrganizerLevel
    options: list[AwardOptionDTO]
    created_at: datetime


class TaggerOutputLLM(FrozenModel):
    """LLM output schema of the drl_tagger purpose. The LLM never outputs points."""

    features: list[str]
    organizer_level: OrganizerLevel
    evidence: list[str]


# --- Scores (M5) -------------------------------------------------------------------------------


class CategoryScoreSummary(FrozenModel):
    code: str
    name: str
    max_points: float
    confirmed: float
    current: float
    expected_min: float
    expected_max: float
    potential_min: float
    potential_max: float
    target: float | None


class ScoreSummary(FrozenModel):
    user_id: UUID
    term_id: UUID
    regulation_code: str
    categories: list[CategoryScoreSummary]
    total_confirmed: float
    total_current: float
    total_expected_min: float
    total_expected_max: float
    total_potential_min: float
    total_potential_max: float
    target_total: float
    gap: float


class UsefulGain(FrozenModel):
    min: float
    max: float
    by_category: dict[str, PointRange]
    full_categories: list[str]
    uncertain: bool


class ScoreEntryDTO(FrozenModel):
    id: UUID
    term_id: UUID
    category_code: str
    source_type: ScoreSource
    points: float
    points_max: float | None
    participation_id: UUID | None
    superseded: bool
    note: str | None
    stage: ScoreStage | None  # system_estimated only: planned or attended; None otherwise


class OfficialPoints(FrozenModel):
    category_code: str
    points: float


class ParticipationSnapshot(FrozenModel):
    """Current state of one participation, sent by M8 after every transition (IO-16)."""

    participation_id: UUID
    user_id: UUID
    term_id: UUID
    activity_id: UUID
    status: ParticipationStatus
    role: ParticipantRole
    evaluation_id: UUID | None  # evaluation at planning
    # Required when status=confirmed. Enforced by M5 sync_participation_scores, not by this model.
    official_points: list[OfficialPoints] | None = None
