"""Recommendation service (Doc 03 §4.10): eligibility, ranked recommendations, explanations, hide, not interested.

Owner: M7 | Layer: L6 | Status: implemented (T7.3, T7.4, T7.5)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.10
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.modules.calendar.service as calendar_service
import app.modules.catalog.service as catalog_service
import app.modules.drl.service as drl_service
import app.modules.profile.service as profile_service
import app.modules.tracker.service as tracker_service
import app.modules.verification.service as verification_service
from app.contracts.activity import ActivityDTO, ActivitySummaryDTO
from app.contracts.drl import EvaluationDTO, ScoreSummary, UsefulGain
from app.contracts.enums import ActivityTag, CalendarStatus, ParticipantRole
from app.contracts.extraction import EligibilityConstraints
from app.contracts.profile import ConflictResult, ProfileDTO, ProfileUpdate
from app.contracts.recommendation import (
    EligibilityResult,
    RecommendationFilters,
    RecommendationItem,
    RecommendationList,
)
from app.core import timeutil
from app.core.errors import NotFoundError, ValidationError
from app.models.recommendation import HiddenActivity
from app.modules.recommendation import config as ranking_config
from app.modules.recommendation import eligibility as eligibility_mod
from app.modules.recommendation import explain, ranking

_CALENDAR_HORIZON = timedelta(days=60)
_CACHE_TTL = timedelta(seconds=60)


@dataclass(frozen=True)
class _CacheEntry:
    cached_at: datetime
    expires_at: datetime
    value: RecommendationList


_USER_CACHE: dict[tuple[UUID, str], _CacheEntry] = {}


def _invalidate_user_cache(user_id: UUID) -> None:
    """Clear all cached recommendation lists for ``user_id``."""
    stale_keys = [key for key in _USER_CACHE if key[0] == user_id]
    for key in stale_keys:
        _USER_CACHE.pop(key, None)


def _clear_cache() -> None:
    """Clear the entire recommendation cache (handlers / tests)."""
    _USER_CACHE.clear()


def _safe_score_summary(db: Session, user_id: UUID, term_id: UUID) -> ScoreSummary:
    try:
        return drl_service.get_score_summary(db, user_id, term_id)
    except ValidationError:
        return ScoreSummary(
            user_id=user_id,
            term_id=term_id,
            regulation_code="",
            categories=[],
            total_confirmed=0.0,
            total_current=0.0,
            total_expected_min=0.0,
            total_expected_max=0.0,
            total_potential_min=0.0,
            total_potential_max=0.0,
            target_total=80.0,
            gap=80.0,
        )


def _is_calendar_connected(db: Session, user_id: UUID) -> bool:
    conn = calendar_service.get_connection(db, user_id)
    return conn is not None and conn.status == CalendarStatus.ACTIVE


class _CardSummary(ActivitySummaryDTO):
    """Keep the public venue already loaded by M6 on the in-memory recommendation card."""

    venue: str | None


def _to_summary(activity: ActivityDTO) -> _CardSummary:
    return _CardSummary(
        id=activity.id,
        title=activity.title,
        summary=activity.summary,
        organizer=activity.organizer,
        format=activity.format,
        campus_code=activity.campus_code,
        venue=(activity.location_text or "").strip()
        or (activity.online_platform or "").strip()
        or None,
        start_at=activity.start_at,
        start_has_time=activity.start_has_time,
        end_at=activity.end_at,
        registration_deadline=activity.registration_deadline,
        tags=list(activity.tags),
        status=activity.status,
        overall_basis=activity.overall_basis,
        schedule_postponed=activity.schedule_postponed,
    )


def _build_item(
    *,
    activity: ActivityDTO,
    profile: ProfileDTO,
    summary: ScoreSummary,
    evaluation: EvaluationDTO | None,
    useful_gain: UsefulGain,
    conflict: ConflictResult,
    eligibility_result: EligibilityResult,
    target_reached: bool,
    now: datetime,
    is_reported: bool,
    cfg: ranking_config.RankingConfig,
) -> RecommendationItem:
    components = ranking.components_for(
        activity,
        profile,
        summary,
        evaluation,
        useful_gain,
        conflict,
        now,
        config=cfg,
    )
    score = ranking.rank_score(components, target_reached=target_reached, config=cfg)
    reasons_vi, warnings_vi = explain.reasons(
        activity,
        profile,
        summary,
        evaluation,
        useful_gain,
        conflict,
        eligibility_result,
        components,
        target_reached=target_reached,
        now=now,
        is_reported=is_reported,
        config=cfg,
    )
    return RecommendationItem(
        activity=_to_summary(activity),
        rank_score=score,
        components=components,
        useful_gain=useful_gain,
        conflict=conflict,
        eligibility=eligibility_result,
        reasons_vi=reasons_vi,
        warnings_vi=warnings_vi,
    )


def check_eligibility(
    profile: ProfileDTO, constraints: EligibilityConstraints
) -> EligibilityResult:
    """[pure] Compare profile against extracted constraints (REC-01)."""
    return eligibility_mod.check_eligibility(profile, constraints)


def get_recommendations(
    db: Session, user_id: UUID, filters: RecommendationFilters | None = None
) -> RecommendationList:
    """[service][read] Rank and explain recommendable activities for ``user_id`` (spec §6.6.7)."""
    return _get_recommendations(db, user_id, filters, use_cache=True)


def _get_recommendations(
    db: Session,
    user_id: UUID,
    filters: RecommendationFilters | None = None,
    *,
    use_cache: bool,
) -> RecommendationList:
    """Assistant pages request fresh catalog and schedule data before offering an action."""
    now = timeutil.now()
    eff_filters = filters or RecommendationFilters()
    cache_key = (user_id, eff_filters.model_dump_json())
    cached = _USER_CACHE.get(cache_key)
    if use_cache and cached is not None and cached.cached_at <= now < cached.expires_at:
        return cached.value

    cfg = ranking_config.load_ranking_config()
    profile = profile_service.get_profile(db, user_id)
    term = profile_service.resolve_term(db, user_id)
    summary = _safe_score_summary(db, user_id, term.id)
    target_reached = ranking.is_target_reached(summary)
    calendar_connected = _is_calendar_connected(db, user_id)
    busy_intervals = profile_service.get_busy_intervals(db, user_id, now, now + _CALENDAR_HORIZON)

    tracked_ids = {
        p.activity.id
        for p in tracker_service.list_participations(db, user_id)
        if not tracker_service.is_removed_bookmark(p)
    }
    hidden_ids = set(
        db.scalars(
            select(HiddenActivity.activity_id).where(HiddenActivity.user_id == user_id)
        ).all()
    )

    candidates = catalog_service.list_recommendable_activities(db, now)
    surviving: list[tuple[ActivityDTO, EligibilityResult]] = []
    for activity in candidates:
        elig = eligibility_mod.check_eligibility(profile, activity.eligibility)
        if ranking.is_hard_filtered(
            activity,
            now=now,
            eligibility=elig,
            tracked_ids=tracked_ids,
            hidden_ids=hidden_ids,
        ):
            continue
        surviving.append((activity, elig))

    evaluations = drl_service.get_current_evaluations(db, [act.id for act, _ in surviving])
    filtered = [
        (act, elig)
        for act, elig in surviving
        if ranking.matches_filters(act, evaluations.get(act.id), eff_filters)
    ]

    reported_ids = set(
        verification_service.list_reported_activity_ids(db, [act.id for act, _ in filtered])
    )

    items: list[RecommendationItem] = []
    for activity, elig in filtered:
        evaluation = evaluations.get(activity.id)
        useful_gain = drl_service.compute_useful_gain(
            evaluation, summary, role=ParticipantRole.PARTICIPANT
        )
        conflict = profile_service.detect_conflict(busy_intervals, activity)
        items.append(
            _build_item(
                activity=activity,
                profile=profile,
                summary=summary,
                evaluation=evaluation,
                useful_gain=useful_gain,
                conflict=conflict,
                eligibility_result=elig,
                target_reached=target_reached,
                now=now,
                is_reported=activity.id in reported_ids,
                cfg=cfg,
            )
        )

    items.sort(key=ranking.sort_key)
    if eff_filters.limit >= 0:
        items = items[: eff_filters.limit]

    result = RecommendationList(
        items=items,
        target_reached=target_reached,
        calendar_connected=calendar_connected,
        generated_at=now,
    )
    if use_cache:
        _USER_CACHE[cache_key] = _CacheEntry(
            cached_at=now,
            expires_at=now + _CACHE_TTL,
            value=result,
        )
    return result


def explain_for_user(db: Session, user_id: UUID, activity_id: UUID) -> RecommendationItem | None:
    """[service][read] Compute personalized ĐRL gain, conflict, eligibility and reasons for one activity."""
    try:
        activity = catalog_service.get_activity(db, activity_id, viewer_user_id=user_id)
    except NotFoundError:
        return None

    now = timeutil.now()
    cfg = ranking_config.load_ranking_config()
    profile = profile_service.get_profile(db, user_id)
    term = profile_service.resolve_term(db, user_id)
    summary = _safe_score_summary(db, user_id, term.id)
    target_reached = ranking.is_target_reached(summary)

    participation = tracker_service.get_participation_for_activity(db, user_id, activity_id)
    selected_sessions = participation.selected_session_ids if participation else None
    role = participation.role if participation else ParticipantRole.PARTICIPANT

    conflict = profile_service.check_conflict(
        db, user_id, activity, selected_session_ids=selected_sessions
    )
    evaluation = drl_service.get_current_evaluations(db, [activity_id]).get(activity_id)
    useful_gain = drl_service.compute_useful_gain(evaluation, summary, role=role)
    elig = eligibility_mod.check_eligibility(profile, activity.eligibility)
    reported_ids = set(verification_service.list_reported_activity_ids(db, [activity_id]))

    return _build_item(
        activity=activity,
        profile=profile,
        summary=summary,
        evaluation=evaluation,
        useful_gain=useful_gain,
        conflict=conflict,
        eligibility_result=elig,
        target_reached=target_reached,
        now=now,
        is_reported=activity_id in reported_ids,
        cfg=cfg,
    )


def hide_activity(db: Session, user_id: UUID, activity_id: UUID) -> None:
    """[service][write] Hide ``activity_id`` from ``user_id``'s recommendations (idempotent)."""
    existing = db.get(HiddenActivity, (user_id, activity_id))
    if existing is None:
        catalog_service.get_activity(db, activity_id, viewer_user_id=user_id)
        try:
            with db.begin_nested():
                db.add(HiddenActivity(user_id=user_id, activity_id=activity_id))
                db.flush()
        except IntegrityError:
            pass
    _invalidate_user_cache(user_id)


def mark_not_interested(db: Session, user_id: UUID, tag: ActivityTag) -> ProfileDTO:
    """[service][write] Remove ``tag`` from the student's interests via M8 and invalidate cache."""
    profile = profile_service.get_profile(db, user_id)
    updated_tags = [existing for existing in profile.interest_tags if existing != tag]
    updated = profile_service.update_profile(db, user_id, ProfileUpdate(interest_tags=updated_tags))
    _invalidate_user_cache(user_id)
    return updated
