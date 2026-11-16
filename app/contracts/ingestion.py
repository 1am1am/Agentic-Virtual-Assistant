"""RawAnnouncementDTO, PipelineOutcome, SubmissionDTO.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.3
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import date
from uuid import UUID

from app.contracts.common import FrozenModel
from app.contracts.enums import FetchStatus, InputType, PipelineOutcomeKind, RawStatus


class RawAnnouncementDTO(FrozenModel):
    id: UUID
    input_type: InputType
    submitted_by: UUID | None
    url: str | None
    raw_text: str | None
    content_hash: str | None
    reference_date: date
    fetch_status: FetchStatus
    status: RawStatus


class PipelineOutcome(FrozenModel):
    kind: PipelineOutcomeKind
    activity_id: UUID | None = None
    message_vi: str


class SubmissionDTO(FrozenModel):
    raw_announcement_id: UUID
    status: RawStatus
    fetch_status: FetchStatus
    fetch_error_vi: str | None
    outcomes: list[PipelineOutcome]


class FetchResult(FrozenModel):
    status: FetchStatus
    text: str | None
    final_url: str | None
    published_date: date | None
    error_code: str | None  # one of UNSUPPORTED_SOURCE, FETCH_FAILED, BLOCKED_URL
    error_vi: str | None
