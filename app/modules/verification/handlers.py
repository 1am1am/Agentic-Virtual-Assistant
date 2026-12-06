"""ActivityMerged handler: close tasks of the merged-away activity (T9.5, T9.8).

Owner: M9 | Layer: L5 | Status: implemented (T9.5, T9.8)
Event subscribers. Registered from app/main.py via register(); never imported by other modules.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §8
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

import app.core.events as _core_events
from app.contracts.enums import PipelineOutcomeKind, TaskStatus
from app.contracts.events import ActivityMerged
from app.db import get_session_factory
from app.models.verification import VerificationTask
from app.modules.verification.tasks import (
    current_utc_now,
    dismiss_notifications_for_tasks,
    sync_submission_outcomes_for_activity,
)

logger = logging.getLogger(__name__)

_handler_session_factory_override: Callable[[], Session] | None = None


def _bind_verification_handler_session_factory(
    factory: Callable[[], Session] | None,
) -> None:
    """Bind a custom session factory for testing `handle_activity_merged`."""
    global _handler_session_factory_override
    _handler_session_factory_override = factory


def _open_handler_session() -> Session:
    if _handler_session_factory_override is not None:
        return _handler_session_factory_override()
    return get_session_factory()()


def close_merged_activity_tasks_in_session(
    db: Session,
    event: ActivityMerged,
) -> int:
    """Close open tasks belonging to `event.from_activity_id` (or pointing to it as candidate)."""
    now_dt = event.occurred_at or current_utc_now()
    stmt = select(VerificationTask).where(
        VerificationTask.status == TaskStatus.OPEN.value,
        VerificationTask.activity_id == event.from_activity_id,
    )
    rows = list(db.scalars(stmt).all())
    for row in rows:
        row.status = TaskStatus.ANSWERED.value
        row.answered_at = now_dt
        row.answer = {
            "merged_into_id": str(event.into_activity_id),
            "actor_user_id": str(event.actor_user_id),
        }
    db.flush()
    if rows:
        dismiss_notifications_for_tasks(db, rows)
        sync_submission_outcomes_for_activity(
            db,
            raw_ids=[r.raw_announcement_id for r in rows],
            source_activity_id=event.from_activity_id,
            new_kind=PipelineOutcomeKind.MERGED,
            result_activity_id=event.into_activity_id,
            message_vi="Đã gộp thông báo vào hoạt động đã có trong danh mục.",
        )
    return len(rows)


def handle_activity_merged(event: ActivityMerged) -> None:
    """Close open verification tasks of `event.from_activity_id` (IO-51: own session, commits, never raises)."""
    try:
        with _open_handler_session() as db:
            close_merged_activity_tasks_in_session(db, event)
            db.commit()
    except Exception:
        logger.exception(
            "handle_activity_merged failed for from_activity_id=%s",
            event.from_activity_id,
        )


def register() -> None:
    """Subscribe M9 handlers on the platform event bus (`app.core.events.subscribe`)."""
    subscribe_fn = getattr(_core_events, "subscribe", None)
    if callable(subscribe_fn):
        subscribe_fn(ActivityMerged, handle_activity_merged)
