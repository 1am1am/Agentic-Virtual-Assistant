"""Eligibility and recommendation DTOs.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.9
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import date, datetime

from app.contracts.activity import ActivitySummaryDTO
from app.contracts.common import FrozenModel
from app.contracts.drl import UsefulGain
from app.contracts.enums import ActivityFormat, EligibilityStatus
from app.contracts.profile import ConflictResult


class EligibilityResult(FrozenModel):
    status: EligibilityStatus
    reasons_vi: list[str]


class RecommendationFilters(FrozenModel):
    category_codes: list[str] = []
    date_from: date | None = None
    date_to: date | None = None
    formats: list[ActivityFormat] = []
    limit: int = 20


class RankComponents(FrozenModel):
    """Keys equal the weights in data/config/ranking.yaml (checked by the vocab-sync test)."""

    drl: float
    preference: float
    schedule: float
    location: float
    urgency: float
    certainty: float


class RecommendationItem(FrozenModel):
    activity: ActivitySummaryDTO
    rank_score: float
    components: RankComponents
    useful_gain: UsefulGain
    conflict: ConflictResult
    eligibility: EligibilityResult
    reasons_vi: list[str]
    warnings_vi: list[str]


class RecommendationList(FrozenModel):
    items: list[RecommendationItem]
    target_reached: bool
    calendar_connected: bool
    generated_at: datetime


class ActivityCardExtras(FrozenModel):
    """Input of the ``activity_card`` macro (IO §12.2; placed here, not in activity.py)."""

    conflict: ConflictResult | None = None
    useful_gain: UsefulGain | None = None
    reasons_vi: list[str] = []
    warnings_vi: list[str] = []
