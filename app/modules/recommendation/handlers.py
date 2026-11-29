"""UserContextChanged (clear the user's cache) and ActivityMerged (move hidden rows) handlers.

Owner: M7 | Layer: L6 | Status: implemented (T7.3, T7.4)
Event subscribers. Registered from app/main.py via register(); never imported by other modules.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import logging

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.contracts.events import ActivityMerged, UserContextChanged
from app.core import events
from app.db import get_session_factory
from app.models.recommendation import HiddenActivity
from app.modules.recommendation import service

logger = logging.getLogger(__name__)


def handle_user_context_changed(event: UserContextChanged) -> None:
    """Clear the cached recommendations for ``event.user_id``."""
    service._invalidate_user_cache(event.user_id)


def handle_activity_merged(db: Session, event: ActivityMerged) -> int:
    """Move ``hidden_activities`` rows from merged source into target idempotently."""
    old_rows = list(
        db.scalars(
            select(HiddenActivity).where(HiddenActivity.activity_id == event.from_activity_id)
        ).all()
    )
    if not old_rows:
        service._clear_cache()
        return 0

    affected_users = [row.user_id for row in old_rows]
    existing_target_users = set(
        db.scalars(
            select(HiddenActivity.user_id).where(
                HiddenActivity.activity_id == event.into_activity_id,
                HiddenActivity.user_id.in_(affected_users),
            )
        ).all()
    )

    moved = 0
    for user_id in affected_users:
        if user_id not in existing_target_users:
            db.add(HiddenActivity(user_id=user_id, activity_id=event.into_activity_id))
            moved += 1

    db.execute(delete(HiddenActivity).where(HiddenActivity.activity_id == event.from_activity_id))
    db.flush()
    service._clear_cache()
    return moved


def on_user_context_changed(event: UserContextChanged) -> None:
    """Subscriber for ``UserContextChanged`` (IO-51: never raises)."""
    try:
        handle_user_context_changed(event)
    except Exception:
        logger.exception("Failed to clear recommendation cache on UserContextChanged")


def on_activity_merged(event: ActivityMerged) -> None:
    """Subscriber for ``ActivityMerged`` (IO-51: own session, commit, idempotent, never raises)."""
    try:
        with get_session_factory()() as db:
            handle_activity_merged(db, event)
            db.commit()
    except Exception:
        logger.exception("Failed to move hidden_activities on ActivityMerged")


def register() -> None:
    """Subscribe recommendation handlers at app start-up (IO-51)."""
    events.subscribe(UserContextChanged, on_user_context_changed)
    events.subscribe(ActivityMerged, on_activity_merged)
