"""Participation and transition DTOs.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.10
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.contracts.activity import ActivitySummaryDTO
from app.contracts.common import FrozenModel
from app.contracts.drl import OfficialPoints
from app.contracts.enums import ParticipantRole, ParticipationStatus
from app.contracts.profile import ConflictResult


class StatusHistoryEntry(FrozenModel):
    status: ParticipationStatus
    at: datetime


class ParticipationDTO(FrozenModel):
    id: UUID
    activity: ActivitySummaryDTO
    status: ParticipationStatus
    role: ParticipantRole
    selected_session_ids: list[UUID]
    has_evidence: bool
    status_history: list[StatusHistoryEntry]
    note: str | None
    allowed_transitions: list[ParticipationStatus]
    conflict: ConflictResult | None
    created_at: datetime
    updated_at: datetime


class TransitionRequest(BaseModel):
    """Request to move a participation to a new status. Not frozen."""

    model_config = ConfigDict(extra="forbid")

    to_status: ParticipationStatus
    selected_session_ids: list[UUID] | None = None
    role: ParticipantRole | None = None
    official_points: list[OfficialPoints] | None = None
    note: str | None = None
