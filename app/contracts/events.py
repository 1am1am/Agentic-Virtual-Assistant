"""Domain events published after commit.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §5
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from app.contracts.activity import FieldChange
from app.contracts.common import FrozenModel
from app.contracts.enums import ActivityField


class DomainEvent(FrozenModel):
    """Base of every event.

    ``occurred_at`` is None when a publisher builds the event. ``app.core.events.publish()``
    fills it from ``timeutil.now()`` with ``event.model_copy(update={"occurred_at": now()})``,
    so subscribers always see a timezone-aware UTC value (IO §7.1).
    """

    occurred_at: datetime | None = None


class ActivityPublished(DomainEvent):
    activity_id: UUID
    actor_user_id: UUID | None


class ActivityChanged(DomainEvent):
    activity_id: UUID
    revision_id: UUID
    changed_fields: list[ActivityField]
    changes: list[FieldChange]
    significant: bool
    drl_relevant: bool
    summary_vi: str | None
    actor_user_id: UUID | None  # None = system (AI merge / re-fetch)


class ActivityCancelled(DomainEvent):
    activity_id: UUID
    revision_id: UUID
    actor_user_id: UUID | None


class ActivityMerged(DomainEvent):
    from_activity_id: UUID
    into_activity_id: UUID
    actor_user_id: UUID


class RegulationActivated(DomainEvent):
    regulation_version_id: UUID


class UserContextChanged(DomainEvent):
    """Replaces v1.2 ``CalendarSynced`` and the public ``invalidate_user_cache``."""

    user_id: UUID
    reason: Literal["profile", "busy_slots", "calendar", "scores", "target", "participation"]
