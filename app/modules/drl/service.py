"""Public service API of the ĐRL evaluation & scores module.

Owner: M5 | Layer: L4 | Status: partial (T5.1-T5.4 implemented; score ledger/sync pending)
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
from app.modules.drl.scores import compute_score_summary

__all__ = [
    "compute_score_summary",
    "compute_useful_gain",
    "evaluate_activity",
    "evaluate_with_rules",
    "get_current_evaluation",
    "get_current_evaluations",
    "get_evaluation",
]
