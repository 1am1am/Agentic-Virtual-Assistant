"""LLM extraction schema and normalized extraction DTOs.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.2
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from app.contracts.common import FieldWarning, FrozenModel, UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    ExtractionStatus,
    ParticipantRole,
)

# --- LLM output schema (Gemini response_schema) ------------------------------------------------
# Simple types only. Patterns, ranges and the "max 5 activities" limit are checked by M2 in
# Python after parsing (a violation becomes a warning or an uncertain field, not a parse error).

# "YYYY-MM-DD" | "YYYY-MM-DDTHH:MM" | "XXXX-MM-DD" | "XXXX-MM-DDTHH:MM"; unknown year = XXXX (ADR-08)
LocalDT = str


class LLMSession(FrozenModel):
    label: str | None
    start: LocalDT | None
    end: LocalDT | None
    location_text: str | None


class LLMEligibility(FrozenModel):
    open_to_all_students: bool | None
    faculties: list[str]
    cohorts: list[str]
    other_conditions: str | None


class LLMExplicitDRL(FrozenModel):
    category_text: str | None
    points_text: str
    points_min: float | None
    points_max: float | None
    applies_to_role: str | None
    combination_hint: Literal["and", "or"] | None
    excerpt: str


class LLMFieldEvidence(FrozenModel):
    title: str | None
    overall_start: str | None
    location_text: str | None


class LLMActivity(FrozenModel):
    title: str | None
    summary: str | None
    organizer: str | None
    format: ActivityFormat | None
    location_text: str | None
    campus_hint: str | None
    online_platform: str | None
    overall_start: LocalDT | None
    overall_end: LocalDT | None
    sessions: list[LLMSession]
    attendance_requirement: AttendanceRequirement
    registration_url: str | None
    registration_deadline: LocalDT | None
    eligibility: LLMEligibility
    roles_offered: list[ParticipantRole]
    required_evidence: str | None
    explicit_drl: list[LLMExplicitDRL]
    activity_tags: list[ActivityTag]
    is_past_event: bool
    is_cancellation_notice: bool
    ambiguities: list[str]
    field_evidence: LLMFieldEvidence


class ExtractionOutputLLM(FrozenModel):
    is_activity: bool
    detection_reason: str
    activities: list[LLMActivity]  # max 5 (enforced by M2, not by this model)


# --- Normalized output (Python) ----------------------------------------------------------------


class EligibilityConstraints(FrozenModel):
    open_to_all_students: bool | None = None
    faculty_codes: list[str] = []
    unmapped_faculties: list[str] = []
    cohorts: list[str] = []
    other_conditions: str | None = None


class ExplicitDRLClaim(FrozenModel):
    category_text: str | None
    points_text: str
    points_min: float | None
    points_max: float | None
    applies_to_role: ParticipantRole | None
    combination_hint: Literal["and", "or"] | None
    excerpt: str


class NormalizedSession(FrozenModel):
    label: str | None
    start_at: datetime | None
    start_has_time: bool
    end_at: datetime | None
    location_text: str | None
    campus_code: str | None


class NormalizedActivity(FrozenModel):
    title: str
    summary: str | None
    organizer: str | None
    format: ActivityFormat | None
    location_text: str | None
    campus_code: str | None
    online_platform: str | None
    start_at: datetime | None
    start_has_time: bool
    end_at: datetime | None
    sessions: list[NormalizedSession]
    attendance_requirement: AttendanceRequirement
    registration_url: str | None
    registration_deadline: datetime | None
    eligibility: EligibilityConstraints
    roles_offered: list[ParticipantRole]
    required_evidence: str | None
    tags: list[ActivityTag]
    explicit_drl: list[ExplicitDRLClaim]
    is_past_event: bool
    is_cancellation_notice: bool
    year_inferred: bool
    confidence_level: ConfidenceLevel
    missing_fields: list[ActivityField]
    warnings: list[FieldWarning]
    uncertain_fields: list[UncertainField]
    needs_user_confirmation: bool  # spec §6.6.3 (duplicate part added later by catalog)
    field_evidence: dict[ActivityField, str]  # verified excerpts only


class ExtractionResult(FrozenModel):
    raw_announcement_id: UUID
    extraction_run_id: UUID | None
    prompt_version: str  # e.g. "extraction/v3"
    status: ExtractionStatus
    is_activity: bool
    detection_reason: str | None
    activities: list[NormalizedActivity]
    error_message_vi: str | None = None
