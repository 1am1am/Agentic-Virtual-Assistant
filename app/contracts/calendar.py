"""Google Calendar connection and sync DTOs.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.8
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from uuid import UUID

from app.contracts.common import FrozenModel
from app.contracts.enums import CalendarStatus


class CalendarConnectionDTO(FrozenModel):
    user_id: UUID
    status: CalendarStatus
    calendar_ids: list[str]
    last_synced_at: datetime | None
    busy_interval_count: int
    can_select_calendars: bool  # True only if the calendar-list scope was granted


class CalendarInfo(FrozenModel):
    id: str
    name: str  # shown in the UI only, never stored
    primary: bool


class CalendarSyncResult(FrozenModel):
    ok: bool
    interval_count: int
    window_start: datetime
    window_end: datetime
    error_code: str | None
