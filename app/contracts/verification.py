"""Verification tasks, confirmation screen and report DTOs.

Owner: M1 | Layer: L0 | Status: implemented (T1.2; contracts 1.3.1 adds the notice fields)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.5
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_serializer, model_validator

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
    NoticeAction,
    NoticeKind,
    TaskStatus,
    VerificationTaskType,
)


class VerificationPayload(FrozenModel):
    uncertain_fields: list[UncertainField] = []  # UNCERTAIN_FIELDS
    similarity: SimilarityBreakdown | None = None  # POSSIBLE_DUPLICATE
    conflicts: list[FieldConflict] = []  # CONFLICTING_UPDATE
    cancellation: bool = (
        False  # CONFLICTING_UPDATE; kept for old rows, True exactly when notice_kind is set
    )
    report_field: ActivityField | None = None  # REPORT_RESOLUTION
    suggestions: list[Suggestion] = []  # REPORT_RESOLUTION: suggested values with user counts
    # 1.3.1: cancel / postpone notice (CONFLICTING_UPDATE). None = not a notice task.
    notice_kind: NoticeKind | None = None  # cancelled | postponed | unclear (never none)
    # Activities the submitter may pick as the target. Empty = the task's own activity_id is the only one.
    notice_target_ids: list[UUID] = []
    # The new schedule M9 applies through M6.apply_user_changes when the answer is "postpone".
    notice_edit: ActivityEdit | None = None

    @model_validator(mode="before")
    @classmethod
    def _read_legacy_cancellation(cls, data: Any) -> Any:
        """A row written before 1.3.1 (cancellation=True, no notice_kind) reads as kind=unclear."""
        if (
            isinstance(data, dict)
            and data.get("notice_kind") is None
            and data.get("cancellation") is True
        ):
            return {**data, "notice_kind": NoticeKind.UNCLEAR}
        return data

    @model_validator(mode="after")
    def _check_notice(self) -> Self:
        if self.notice_kind == NoticeKind.NONE:
            raise ValueError("notice_kind is None for tasks that are not notices, never 'none'")
        if self.cancellation != (self.notice_kind is not None):
            raise ValueError("cancellation must be True exactly when notice_kind is set")
        if self.notice_kind is None and (self.notice_target_ids or self.notice_edit is not None):
            raise ValueError("notice_target_ids and notice_edit need a notice_kind")
        if len(set(self.notice_target_ids)) != len(self.notice_target_ids):
            raise ValueError("notice_target_ids must not repeat an activity")
        return self

    @field_serializer("notice_edit", when_used="json")
    def _dump_notice_edit(self, value: ActivityEdit | None) -> dict[str, Any] | None:
        """Keep only the fields that were set: unset means "leave alone", None means "clear" (IO-29)."""
        return None if value is None else value.model_dump(mode="json", exclude_unset=True)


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
    # 1.3.1: answer to a cancel/postpone notice task. M9 checks that the target is one of the task's
    # valid choices and that the task belongs to the user before calling M6.
    notice_action: NoticeAction | None = None
    notice_target_activity_id: UUID | None = None

    @model_validator(mode="after")
    def _check_notice_answer(self) -> Self:
        if self.notice_target_activity_id is not None and self.notice_action not in {
            NoticeAction.CANCEL,
            NoticeAction.POSTPONE,
        }:
            raise ValueError("notice_target_activity_id needs notice_action cancel or postpone")
        return self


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
