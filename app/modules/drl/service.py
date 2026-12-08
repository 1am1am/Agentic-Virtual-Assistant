"""Public service API of the ĐRL evaluation & scores module.

Owner: M5 | Layer: L4 | Status: implemented (T5.1-T5.8)
Public entry file: other modules may import ONLY this file (and regulation.py for M4) of the package.
Contract: docs/03 §4.7
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

from app.modules.drl.evaluation import (
    evaluate_activity,
    get_current_evaluation,
    get_current_evaluations,
    get_evaluation,
)
from app.modules.drl.gain import compute_useful_gain
from app.modules.drl.rules_engine import evaluate_with_rules
from app.modules.drl.scores import (
    add_score_entry,
    compute_score_summary,
    delete_score_entry,
    get_admin_drl_confirmation_stats,
    get_score_summary,
    list_score_entries,
    set_target,
    sync_participation_scores,
    update_score_entry,
)

__all__ = [
    "add_score_entry",
    "compute_score_summary",
    "compute_useful_gain",
    "delete_score_entry",
    "evaluate_activity",
    "evaluate_with_rules",
    "get_admin_drl_confirmation_stats",
    "get_current_evaluation",
    "get_current_evaluations",
    "get_evaluation",
    "get_score_summary",
    "list_score_entries",
    "set_target",
    "sync_participation_scores",
    "update_score_entry",
]
