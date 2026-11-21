"""Scheduled ĐRL jobs (hourly sweep_unevaluated).

Owner: M5 | Layer: L4 | Status: implemented (T5.4)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

import logging
from datetime import datetime

import app.modules.catalog.service as catalog_service
from app.db import get_session_factory
from app.modules.drl.evaluation import evaluate_activity, get_current_evaluations

logger = logging.getLogger(__name__)


def sweep_unevaluated(now: datetime) -> int:
    """[job] Evaluate published recommendable activities that lack a current evaluation."""
    evaluated_count = 0
    with get_session_factory()() as db:
        activities = catalog_service.list_recommendable_activities(db, now)
        if not activities:
            return 0
        existing = get_current_evaluations(db, [act.id for act in activities])
        for act in activities:
            if act.id in existing:
                continue
            try:
                result = evaluate_activity(db, act.id)
                if result is not None:
                    evaluated_count += 1
            except Exception:
                logger.exception("sweep_unevaluated failed for activity %s", act.id)
        db.commit()
    return evaluated_count
