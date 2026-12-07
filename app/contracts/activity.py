"""Catalog DTOs: activities, sessions, edits, search, upsert outcome, revisions; FIELD_COLUMNS.

Owner: M1 | Layer: L0 | Status: implemented (T1.2; 1.3.1: LLM_FIELD_KEYS[STATUS] adds "notice", UpsertOutcome.notice_target_ids)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.4
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from collections.abc import Mapping
from datetime import date, datetime
from types import MappingProxyType
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue, model_validator

from app.contracts.common import FieldWarning, FrozenModel, UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    DRLBasis,
    DuplicateDecision,
    OverallBasis,
    ParticipantRole,
    RevisionReason,
    ValueSource,
)
from app.contracts.extraction import EligibilityConstraints, ExplicitDRLClaim

# --- Field maps (IO rules §4) ------------------------------------------------------------------
# One row per ActivityField. Initial version built from the IO §4 table; M6 owns the mapping later.
# These are module constants, not values that cross a module boundary (IO-03 does not apply).
# LLM keys are for M2 only and DB columns for M6 only (IO-25).

# ActivityField -> DB columns. "activity_sessions" is a TABLE, not a column of "activities".
FIELD_COLUMNS: Mapping[ActivityField, tuple[str, ...]] = MappingProxyType(
    {
        ActivityField.TITLE: ("title",),
        ActivityField.SUMMARY: ("summary",),
        ActivityField.ORGANIZER: ("organizer",),
        ActivityField.FORMAT: ("format",),
        ActivityField.LOCATION: ("location_text", "campus_code", "online_platform"),
        ActivityField.START: ("start_at", "start_has_time"),
        ActivityField.END: ("end_at",),
        ActivityField.SESSIONS: ("activity_sessions",),
        ActivityField.ATTENDANCE: ("attendance_requirement",),
        ActivityField.REGISTRATION_DEADLINE: ("registration_deadline",),
        ActivityField.REGISTRATION_URL: ("registration_url",),
        ActivityField.ELIGIBILITY: ("eligibility",),
        ActivityField.ROLES: ("roles_offered",),
        ActivityField.EVIDENCE: ("required_evidence",),
        ActivityField.TAGS: ("tags",),
        ActivityField.EXPLICIT_DRL: ("explicit_drl",),
        ActivityField.STATUS: ("status",),
    }
)

# ActivityField -> keys of the LLM output schema (LLMActivity in extraction.py).
LLM_FIELD_KEYS: Mapping[ActivityField, tuple[str, ...]] = MappingProxyType(
    {
        ActivityField.TITLE: ("title",),
        ActivityField.SUMMARY: ("summary",),
        ActivityField.ORGANIZER: ("organizer",),
        ActivityField.FORMAT: ("format",),
        ActivityField.LOCATION: ("location_text", "campus_hint", "online_platform"),
        ActivityField.START: ("overall_start",),
        ActivityField.END: ("overall_end",),
        ActivityField.SESSIONS: ("sessions",),
        ActivityField.ATTENDANCE: ("attendance_requirement",),
        ActivityField.REGISTRATION_DEADLINE: ("registration_deadline",),
        ActivityField.REGISTRATION_URL: ("registration_url",),
        ActivityField.ELIGIBILITY: ("eligibility",),
        ActivityField.ROLES: ("roles_offered",),
        ActivityField.EVIDENCE: ("required_evidence",),
        ActivityField.TAGS: ("activity_tags",),
        ActivityField.EXPLICIT_DRL: ("explicit_drl",),
        ActivityField.STATUS: ("is_cancellation_notice", "notice"),
    }
)

# Changes to these fields notify trackers (docs/03 §3.4).
# STATUS counts only when the new value is "cancelled": a frozenset cannot say that, so M6 must
# also check the new value. A cancellation is published as ActivityCancelled (IO-26), not as
# ActivityChanged.
SIGNIFICANT_FIELDS: frozenset[ActivityField] = frozenset(
    {
        ActivityField.START,
        ActivityField.END,
        ActivityField.SESSIONS,
        ActivityField.LOCATION,
        ActivityField.FORMAT,
        ActivityField.REGISTRATION_DEADLINE,
        ActivityField.REGISTRATION_URL,
        ActivityField.STATUS,
        ActivityField.EXPLICIT_DRL,
    }
)

# Changes to these fields trigger re-evaluation of the ĐRL estimate (docs/03 §3.4).
DRL_RELEVANT_FIELDS: frozenset[ActivityField] = frozenset(
    {
        ActivityField.EXPLICIT_DRL,
        ActivityField.TAGS,
        ActivityField.ROLES,
        ActivityField.ORGANIZER,
        ActivityField.FORMAT,
        ActivityField.SUMMARY,
        ActivityField.TITLE,
    }
)


# --- Activity DTOs -----------------------------------------------------------------------------


class SessionDTO(FrozenModel):
    id: UUID
    label: str | None
    start_at: datetime | None
    start_has_time: bool
    end_at: datetime | None
    location_text: str | None
    campus_code: str | None


class ActivitySummaryDTO(FrozenModel):
    id: UUID
    title: str
    summary: str | None
    organizer: str | None
    format: ActivityFormat | None
    campus_code: str | None
    start_at: datetime | None
    start_has_time: bool
    end_at: datetime | None
    registration_deadline: datetime | None
    tags: list[ActivityTag]
    status: ActivityStatus
    schedule_postponed: bool = False
    # Read from the view activity_drl_filter (owned by M5); None if not evaluated.
    overall_basis: OverallBasis | None


class ActivityDTO(ActivitySummaryDTO):
    location_text: str | None
    online_platform: str | None
    sessions: list[SessionDTO]
    attendance_requirement: AttendanceRequirement
    registration_url: str | None
    eligibility: EligibilityConstraints
    roles_offered: list[ParticipantRole]
    required_evidence: str | None
    explicit_drl: list[ExplicitDRLClaim]
    confidence_level: ConfidenceLevel
    missing_fields: list[ActivityField]
    warnings: list[FieldWarning]
    uncertain_fields: list[UncertainField]
    year_inferred: bool
    field_evidence: dict[ActivityField, str]
    field_sources: dict[ActivityField, ValueSource]
    created_by: UUID | None
    confirmed_by: UUID | None
    confirmed_at: datetime | None
    canonical_url: str | None
    source_urls: list[str]
    created_at: datetime
    updated_at: datetime


class SessionEdit(FrozenModel):
    id: UUID | None = None
    label: str | None = None
    start_at: datetime | None = None
    start_has_time: bool = False
    end_at: datetime | None = None
    location_text: str | None = None


class ActivityEdit(BaseModel):
    """Corrected values. Not frozen; only fields in ``model_fields_set`` are applied (IO-29).

    Setting a field explicitly to None clears it; leaving it out keeps it.
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    summary: str | None = None
    organizer: str | None = None
    format: ActivityFormat | None = None
    location_text: str | None = None
    campus_code: str | None = None
    online_platform: str | None = None
    start_at: datetime | None = None
    start_has_time: bool | None = None
    end_at: datetime | None = None
    sessions: list[SessionEdit] | None = None
    attendance_requirement: AttendanceRequirement | None = None
    registration_url: str | None = None
    registration_deadline: datetime | None = None
    eligibility: EligibilityConstraints | None = None
    roles_offered: list[ParticipantRole] | None = None
    required_evidence: str | None = None
    tags: list[ActivityTag] | None = None
    explicit_drl: list[ExplicitDRLClaim] | None = None


class ActivitySearchQuery(FrozenModel):
    text: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    formats: list[ActivityFormat] = []
    campus_codes: list[str] = []
    tags: list[ActivityTag] = []
    category_codes: list[str] = []
    bases: list[DRLBasis] = []
    registration_open_only: bool = False
    include_past: bool = False
    include_cancelled: bool = False
    page: int = 1  # starts at 1 (IO-24)
    page_size: int = 20


# --- Dedup and upsert --------------------------------------------------------------------------


class SimilarityBreakdown(FrozenModel):
    semantic: float
    fuzzy_title: float
    date: float
    organizer: float
    location: float
    url: float
    total: float


class DedupFeatures(FrozenModel):
    """Input of the pure dedup functions (M6; M3 uses it in evaluation)."""

    activity_id: UUID | None
    title: str
    summary: str | None
    organizer: str | None
    start_at: datetime | None
    end_at: datetime | None
    session_starts: list[datetime]
    location_text: str | None
    campus_code: str | None
    online_platform: str | None
    canonical_url: str | None
    embedding: list[float] | None


class FieldChange(FrozenModel):
    field: ActivityField
    old: JsonValue
    new: JsonValue


class FieldConflict(FrozenModel):
    field: ActivityField
    existing: JsonValue
    new: JsonValue
    existing_source: ValueSource
    existing_display_vi: str  # formatted by M6; consumers only display them
    new_display_vi: str


class UpsertOutcome(FrozenModel):
    decision: DuplicateDecision
    activity_id: UUID  # created activity, or the existing one merged into
    created: bool
    status: ActivityStatus  # status of activity_id after the call
    candidate_activity_id: UUID | None  # POSSIBLE: the existing activity it may duplicate
    similarity: SimilarityBreakdown | None
    changed_fields: list[ActivityField]  # SAME: fields applied
    conflicts: list[FieldConflict]  # SAME from a different source: NOT applied, ask submitter
    cancellation_conflict: bool  # notice NOT applied (other source, several targets): ask
    needs_user_confirmation: bool  # created pending, or conflicts/cancellation_conflict present
    # 1.3.1: several possible targets of a notice, best first (activity_id is the first). Empty otherwise.
    notice_target_ids: list[UUID] = []

    @model_validator(mode="after")
    def _check_notice_targets(self) -> Self:
        ids = self.notice_target_ids
        if not ids:
            return self
        if len(ids) < 2 or len(set(ids)) != len(ids):
            raise ValueError(
                "notice_target_ids is empty or lists at least two different activities"
            )
        if ids[0] != self.activity_id:
            raise ValueError("activity_id must be the first of notice_target_ids")
        if self.created or not self.cancellation_conflict:
            raise ValueError("notice_target_ids needs created=False and cancellation_conflict=True")
        return self


class RevisionDTO(FrozenModel):
    id: UUID
    changes: list[FieldChange]
    value_source: ValueSource
    is_significant: bool
    drl_relevant: bool
    change_summary: str | None
    reason: RevisionReason
    created_at: datetime
