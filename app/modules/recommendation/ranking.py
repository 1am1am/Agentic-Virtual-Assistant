"""Pure recommendation hard filters, component scoring, weights and sorting (spec §6.6.7).

Owner: M7 | Layer: L6 | Status: implemented (T7.3)
Private to this module: other modules must not import it.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from app.contracts.activity import ActivityDTO
from app.contracts.drl import EvaluationDTO, ScoreSummary, UsefulGain
from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    ConfidenceLevel,
    DRLBasis,
    EligibilityStatus,
)
from app.contracts.profile import ConflictResult, ProfileDTO
from app.contracts.recommendation import (
    EligibilityResult,
    RankComponents,
    RecommendationFilters,
    RecommendationItem,
)
from app.core.timeutil import to_local
from app.modules.recommendation.config import RankingConfig, load_ranking_config

_SECONDS_PER_DAY = 86400.0


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def is_target_reached(summary: ScoreSummary) -> bool:
    """[pure] True when the student's expected score already meets or exceeds their ĐRL target."""
    return summary.gap <= 0.0 or summary.total_expected_min >= summary.target_total


def is_hard_filtered(
    activity: ActivityDTO,
    *,
    now: datetime,
    eligibility: EligibilityResult,
    tracked_ids: set[UUID],
    hidden_ids: set[UUID],
) -> bool:
    """[pure] Return True if the activity must be excluded before ranking (spec §6.6.7)."""
    if activity.status != ActivityStatus.PUBLISHED or activity.schedule_postponed:
        return True
    if activity.id in tracked_ids or activity.id in hidden_ids:
        return True
    if eligibility.status == EligibilityStatus.INELIGIBLE:
        return True

    now_utc = _as_utc(now)
    if activity.end_at is not None:
        if _as_utc(activity.end_at) <= now_utc:
            return True
    elif (
        activity.start_at is not None
        and to_local(activity.start_at).date() < to_local(now_utc).date()
    ):
        return True

    return (
        activity.registration_deadline is not None
        and _as_utc(activity.registration_deadline) < now_utc
    )


def matches_filters(
    activity: ActivityDTO,
    evaluation: EvaluationDTO | None,
    filters: RecommendationFilters | None,
) -> bool:
    """[pure] Apply optional UI filters (formats, date range in VN time, ĐRL categories)."""
    if filters is None:
        return True

    if filters.formats and (activity.format is None or activity.format not in filters.formats):
        return False

    if filters.date_from is not None or filters.date_to is not None:
        if activity.start_at is None:
            return False
        act_start = to_local(activity.start_at).date()
        act_end = to_local(activity.end_at).date() if activity.end_at is not None else act_start
        if filters.date_from is not None and act_end < filters.date_from:
            return False
        if filters.date_to is not None and act_start > filters.date_to:
            return False

    if filters.category_codes:
        if evaluation is None:
            return False
        wanted = set(filters.category_codes)
        available = {
            opt.category_code
            for opt in evaluation.options
            if opt.category_code is not None and opt.basis != DRLBasis.UNKNOWN
        }
        if not (wanted & available):
            return False

    return True


def _drl_component(summary: ScoreSummary, useful_gain: UsefulGain, cfg: RankingConfig) -> float:
    if useful_gain.min <= 0.0:
        return 0.0
    cat_map = {cat.code: cat for cat in summary.categories}
    raw_sum = sum(pr.min for pr in useful_gain.by_category.values())
    weighted_sum = 0.0
    for code, point_range in useful_gain.by_category.items():
        cat = cat_map.get(code)
        need_weight = (
            1.0 if (cat is None or cat.target is None or cat.potential_min < cat.target) else 0.5
        )
        weighted_sum += point_range.min * need_weight
    if raw_sum > 0 and useful_gain.min < raw_sum:
        # Preserve total-cap scaling when multiple additive categories exceed 100 - potential_total.
        weighted_sum *= useful_gain.min / raw_sum
    elif raw_sum == 0:
        weighted_sum = useful_gain.min
    return min(1.0, round(weighted_sum / cfg.drl_points_for_full_score, 6))


def _preference_component(activity: ActivityDTO, profile: ProfileDTO, cfg: RankingConfig) -> float:
    interests = set(profile.interest_tags)
    act_tags = set(activity.tags)
    if not interests:
        base = cfg.preference.no_interests_default
    elif not act_tags:
        base = 0.0
    else:
        overlap = len(interests & act_tags)
        base = overlap / min(len(interests), len(act_tags))

    bonus = (
        cfg.preference.format_bonus
        if (activity.format is not None and activity.format in profile.preferred_formats)
        else 0.0
    )
    return min(1.0, round(base + bonus, 6))


def _location_component(activity: ActivityDTO, profile: ProfileDTO, cfg: RankingConfig) -> float:
    if (
        activity.format in (ActivityFormat.ONLINE, ActivityFormat.HYBRID)
        or activity.campus_code == "online"
    ):
        return float(cfg.location_fit["preferred_or_online"])
    if activity.campus_code is None or activity.campus_code == "other":
        return float(cfg.location_fit["unknown"])
    if not profile.preferred_campus_codes:
        return float(cfg.location_fit["unknown"])
    if activity.campus_code in profile.preferred_campus_codes:
        return float(cfg.location_fit["preferred_or_online"])
    return float(cfg.location_fit["other"])


def _urgency_component(activity: ActivityDTO, now: datetime, cfg: RankingConfig) -> float:
    if activity.registration_deadline is None:
        return float(cfg.urgency.no_deadline)
    days_left = (
        _as_utc(activity.registration_deadline) - _as_utc(now)
    ).total_seconds() / _SECONDS_PER_DAY
    full_days = cfg.urgency.full_within_days
    zero_days = cfg.urgency.zero_after_days
    if days_left <= full_days:
        return 1.0
    if days_left >= zero_days or zero_days <= full_days:
        return 0.0
    return round((zero_days - days_left) / (zero_days - full_days), 6)


def _certainty_component(evaluation: EvaluationDTO | None, cfg: RankingConfig) -> float:
    if evaluation is None or not evaluation.options:
        return float(cfg.certainty.unknown)
    known = [opt for opt in evaluation.options if opt.basis != DRLBasis.UNKNOWN]
    if not known:
        return float(cfg.certainty.unknown)
    if any(opt.basis == DRLBasis.EXPLICIT for opt in known):
        return float(cfg.certainty.explicit)
    if any(opt.confidence in (ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM) for opt in known):
        return float(cfg.certainty.estimated_medium)
    return float(cfg.certainty.estimated_low)


def components_for(
    activity: ActivityDTO,
    profile: ProfileDTO,
    summary: ScoreSummary,
    evaluation: EvaluationDTO | None,
    useful_gain: UsefulGain,
    conflict: ConflictResult,
    now: datetime,
    *,
    config: RankingConfig | None = None,
) -> RankComponents:
    """[pure] Compute all 6 normalized [0, 1] ranking components for one candidate activity."""
    cfg = config or load_ranking_config()
    return RankComponents(
        drl=_drl_component(summary, useful_gain, cfg),
        preference=_preference_component(activity, profile, cfg),
        schedule=float(cfg.schedule_fit.get(conflict.status.value, cfg.schedule_fit["unknown"])),
        location=_location_component(activity, profile, cfg),
        urgency=_urgency_component(activity, now, cfg),
        certainty=_certainty_component(evaluation, cfg),
    )


def effective_weights(
    *, target_reached: bool = False, config: RankingConfig | None = None
) -> dict[str, float]:
    """[pure] Shift ĐRL weight to preference once the student's semester target is reached."""
    cfg = config or load_ranking_config()
    weights = dict(cfg.weights)
    if target_reached:
        weights["preference"] = round(weights["preference"] + weights["drl"], 6)
        weights["drl"] = 0.0
    return weights


def rank_score(
    components: RankComponents,
    *,
    target_reached: bool = False,
    config: RankingConfig | None = None,
) -> float:
    """[pure] Deterministic weighted sum score in [0, 1]."""
    weights = effective_weights(target_reached=target_reached, config=config)
    total = (
        weights["drl"] * components.drl
        + weights["preference"] * components.preference
        + weights["schedule"] * components.schedule
        + weights["location"] * components.location
        + weights["urgency"] * components.urgency
        + weights["certainty"] * components.certainty
    )
    return round(total, 6)


def sort_key(item: RecommendationItem) -> tuple[float, bool, datetime, str]:
    """[pure] Deterministic ordering: higher score, earlier start time, known start first, UUID."""
    start = (
        _as_utc(item.activity.start_at)
        if item.activity.start_at is not None
        else datetime.max.replace(tzinfo=UTC)
    )
    return (
        -item.rank_score,
        item.activity.start_at is None,
        start,
        str(item.activity.id),
    )
