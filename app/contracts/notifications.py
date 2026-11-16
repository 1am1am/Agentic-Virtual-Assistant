"""NotificationDTO.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.10
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from uuid import UUID

from app.contracts.activity import FieldChange
from app.contracts.common import FrozenModel
from app.contracts.enums import ActivityField, NotificationType


class NotificationPayload(FrozenModel):
    """Every id the notifications service needs to build the dedupe key and the link."""

    link: str | None = None
    task_id: UUID | None = None
    session_id: UUID | None = None
    revision_id: UUID | None = None
    field: ActivityField | None = None
    activity_end_at: datetime | None = None
    changes: list[FieldChange] = []


class NotificationDTO(FrozenModel):
    id: UUID
    type: NotificationType
    activity_id: UUID | None
    title_vi: str
    message_vi: str
    payload: NotificationPayload
    due_at: datetime
    read: bool
