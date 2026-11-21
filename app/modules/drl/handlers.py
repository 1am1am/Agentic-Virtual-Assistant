"""Domain event subscribers for ĐRL re-evaluation.

Owner: M5 | Layer: L4 | Status: skeleton (ready; waiting for M1 app/main.py handler wiring)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

import logging

import app.modules.catalog.service as catalog_service
from app.contracts.events import ActivityChanged, ActivityPublished, RegulationActivated
from app.core import events
from app.core.timeutil import now
from app.db import get_session_factory
from app.modules.drl.evaluation import evaluate_activity

logger = logging.getLogger(__name__)


def on_activity_published(event: ActivityPublished) -> None:
    """Evaluate a newly published activity."""
    with get_session_factory()() as db:
        evaluate_activity(db, event.activity_id)
        db.commit()


def on_activity_changed(event: ActivityChanged) -> None:
    """Re-evaluate an activity when ĐRL-relevant fields changed."""
    if not event.drl_relevant:
        return
    with get_session_factory()() as db:
        evaluate_activity(db, event.activity_id, force=True)
        db.commit()


def on_regulation_activated(event: RegulationActivated) -> None:
    """Re-evaluate all active recommendable activities under the new regulation."""
    with get_session_factory()() as db:
        activities = catalog_service.list_recommendable_activities(db, now())
        for act in activities:
            try:
                evaluate_activity(db, act.id, force=True)
            except Exception:
                logger.exception(
                    "Failed to re-evaluate activity %s for regulation %s",
                    act.id,
                    event.regulation_version_id,
                )
        db.commit()


def register() -> None:
    """Register M5 event subscribers at app start-up (IO-51)."""
    events.subscribe(ActivityPublished, on_activity_published)
    events.subscribe(ActivityChanged, on_activity_changed)
    events.subscribe(RegulationActivated, on_regulation_activated)
