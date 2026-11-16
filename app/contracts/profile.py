"""Term, profile, busy slot and conflict DTOs.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.7
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import date, datetime, time
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.contracts.common import ConflictSource, FrozenModel
from app.contracts.enums import (
    ActivityFormat,
    ActivityTag,
    BusySlotKind,
    BusySlotSource,
    ConflictStatus,
)


class TermDTO(FrozenModel):
    id: UUID
    code: str
    name: str
    start_date: date
    end_date: date
    is_current: bool


class ProfileDTO(FrozenModel):
    user_id: UUID
    faculty_code: str | None
    cohort: str | None
    preferred_campus_codes: list[str]
    preferred_formats: list[ActivityFormat]
    interest_tags: list[ActivityTag]
    current_term_id: UUID | None
    onboarding_completed: bool


class ProfileUpdate(BaseModel):
    """Profile changes. Not frozen; only fields in ``model_fields_set`` are applied (IO-29)."""

    model_config = ConfigDict(extra="forbid")

    faculty_code: str | None = None
    cohort: str | None = None
    preferred_campus_codes: list[str] | None = None
    preferred_formats: list[ActivityFormat] | None = None
    interest_tags: list[ActivityTag] | None = None
    current_term_id: UUID | None = None


class BusySlotDTO(FrozenModel):
    id: UUID
    term_id: UUID
    kind: BusySlotKind
    weekday: int | None  # 0 = Monday ... 6 = Sunday (IO-35)
    start_time: time | None  # local wall-clock time
    end_time: time | None
    start_at: datetime | None
    end_at: datetime | None
    label: str | None
    source: BusySlotSource


class BusySlotCreate(FrozenModel):
    kind: BusySlotKind
    weekday: int | None = None
    start_time: time | None = None
    end_time: time | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    label: str | None = None


class ConflictResult(FrozenModel):
    status: ConflictStatus
    feasible_session_ids: list[UUID]
    conflicting_session_ids: list[UUID]
    # Shown as "Lịch học: CTDL", "Lịch bận: ...", "Lịch Google", "Hoạt động khác: Ngày hội X"
    conflicts_with: list[ConflictSource]
    message_vi: str
