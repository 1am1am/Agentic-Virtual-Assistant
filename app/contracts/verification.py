"""Verification tasks, confirmation screen and report DTOs.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.5
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.contracts.activity import (
    ActivityDTO,
    ActivityEdit,
    FieldConflict,
    SimilarityBreakdown,
)
from app.contracts.common import FrozenModel, Suggestion, UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    TaskStatus,
    VerificationTaskType,
)


class VerificationPayload(FrozenModel):
    uncertain_fields: list[UncertainField] = []  # UNCERTAIN_FIELDS
    similarity: SimilarityBreakdown | None = None  # POSSIBLE_DUPLICATE
    conflicts: list[FieldConflict] = []  # CONFLICTING_UPDATE
    cancellation: bool = False  # CONFLICTING_UPDATE (cancellation notice)
    report_field: ActivityField | None = None  # REPORT_RESOLUTION
    suggestions: list[Suggestion] = []  # REPORT_RESOLUTION: suggested values with user counts


class VerificationTaskDTO(FrozenModel):
    id: UUID
    type: VerificationTaskType
    user_id: UUID
    activity_id: UUID
    candidate_activity_id: UUID | None
    raw_announcement_id: UUID | None
    payload: VerificationPayload
    status: TaskStatus
    created_at: datetime
    expires_at: datetime


class ConfirmationView(FrozenModel):
    """Data for the confirmation screen."""

    activity: ActivityDTO
    source_text: str | None
    source_url: str | None
    tasks: list[VerificationTaskDTO]
    candidate: ActivityDTO | None


class ConfirmationAnswer(BaseModel):
    """The submitter's answers on the confirmation screen. Not frozen."""

    model_config = ConfigDict(extra="forbid")

    is_activity: bool = True  # False = "Không phải hoạt động"
    duplicate_choice: Literal["same", "different"] | None = (
        None  # required if POSSIBLE_DUPLICATE open
    )
    edit: ActivityEdit | None = None  # corrected values
    confirmed_fields: list[ActivityField] = []  # highlighted fields the user accepted as-is
    field_choices: dict[
        ActivityField, Literal["existing", "new"]
    ] = {}  # merge / conflicting update


class ConfirmationResult(FrozenModel):
    activity_id: UUID | None
    status: ActivityStatus | None
    message_vi: str


class ReportDecision(FrozenModel):
    decision: Literal["accept", "keep"]
    edit: ActivityEdit | None = None  # accept: the corrected value


class FieldReportSummary(FrozenModel):
    field: ActivityField
    users: int
    suggestions: list[Suggestion]
    status: Literal["open", "kept"]


class FeedbackSummary(FrozenModel):
    activity_id: UUID
    correct_count: int
    reports: list[FieldReportSummary]
    show_banner: bool  # any field with >= 2 distinct users and not applied
    viewer_reported_fields: list[ActivityField]
    viewer_said_correct: bool
    viewer_is_submitter: bool
