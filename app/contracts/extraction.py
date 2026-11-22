"""LLM extraction schema and normalized extraction DTOs.

Owner: M1 | Layer: L0 | Status: implemented (T1.2; contracts 1.3.1 adds the cancel/postpone notice)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.2
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import model_validator

from app.contracts.common import FieldWarning, FrozenModel, UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    ExtractionStatus,
    NoticeKind,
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


class LLMNotice(FrozenModel):
    """What the announcement says about an EXISTING activity (1.3.1).

    ``kind`` is none for an ordinary announcement. ``original_*`` is the OLD schedule the notice
    refers to ("dời từ 21/11 sang 28/11" -> original_start 21/11); the new schedule stays in the
    activity's own ``overall_start`` / ``overall_end`` / ``sessions``.
    """

    kind: NoticeKind
    original_start: LocalDT | None
    original_end: LocalDT | None
    evidence: str | None  # excerpt of the notice sentence


# Default for output of prompt versions before extraction/v4 (no ``notice`` key). to_gemini_schema()
# drops ``default`` and keeps every property required, so Gemini must still return the key.
_NO_NOTICE = LLMNotice(kind=NoticeKind.NONE, original_start=None, original_end=None, evidence=None)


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
    is_cancellation_notice: bool  # kept for cross-checking; M2 reconciles it with ``notice.kind``
    notice: LLMNotice = _NO_NOTICE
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


class ActivityNotice(FrozenModel):
    """Cancel/postpone information of one normalized activity (1.3.1).

    ``original_*`` is the schedule the notice refers to (M6 uses it to find the stored activity);
    the new schedule is in ``NormalizedActivity.start_at`` / ``end_at`` / ``sessions`` (``None`` =
    postponed with no new date yet: M6 keeps the current schedule).

    >>> ActivityNotice().kind
    <NoticeKind.NONE: 'none'>
    """

    kind: NoticeKind = NoticeKind.NONE
    original_start_at: datetime | None = None
    original_start_has_time: bool = False
    original_end_at: datetime | None = None
    evidence: str | None = None

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        if self.original_start_has_time and self.original_start_at is None:
            raise ValueError("original_start_has_time needs original_start_at")
        if self.kind == NoticeKind.NONE and (
            self.original_start_at is not None
            or self.original_start_has_time
            or self.original_end_at is not None
            or self.evidence is not None
        ):
            raise ValueError("kind=none carries no original schedule or evidence")
        return self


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
    is_cancellation_notice: bool  # invariant: True exactly when notice.kind != none
    notice: ActivityNotice = ActivityNotice()  # 1.3.1; the kind is the source of truth
    year_inferred: bool
    confidence_level: ConfidenceLevel
    missing_fields: list[ActivityField]
    warnings: list[FieldWarning]
    uncertain_fields: list[UncertainField]
    needs_user_confirmation: bool  # spec §6.6.3 (duplicate part added later by catalog)
    field_evidence: dict[ActivityField, str]  # verified excerpts only

    @model_validator(mode="before")
    @classmethod
    def _read_legacy_flag(cls, data: Any) -> Any:
        """Data written before 1.3.1 has no ``notice``: flag false -> none, true -> unclear."""
        if isinstance(data, dict) and "notice" not in data:
            kind = (
                NoticeKind.UNCLEAR
                if data.get("is_cancellation_notice") is True
                else NoticeKind.NONE
            )
            return {**data, "notice": {"kind": kind}}
        return data

    @model_validator(mode="after")
    def _flag_matches_notice(self) -> Self:
        if self.is_cancellation_notice != (self.notice.kind != NoticeKind.NONE):
            raise ValueError("is_cancellation_notice must be True exactly when notice.kind != none")
        return self


class ExtractionResult(FrozenModel):
    raw_announcement_id: UUID
    extraction_run_id: UUID | None
    prompt_version: str  # e.g. "extraction/v3"
    status: ExtractionStatus
    is_activity: bool
    detection_reason: str | None
    activities: list[NormalizedActivity]
    error_message_vi: str | None = None
