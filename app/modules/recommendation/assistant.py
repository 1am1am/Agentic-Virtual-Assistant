"""Build student-facing plans and suggestions from the current service data."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import UUID

from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO, ActivitySummaryDTO, SessionDTO
from app.contracts.enums import (
    ActivityStatus,
    AttendanceRequirement,
    ConflictStatus,
    EligibilityStatus,
    IntervalKind,
    ParticipationStatus,
)
from app.contracts.recommendation import RecommendationFilters, RecommendationItem
from app.contracts.tracker import ParticipationDTO
from app.core import timeutil
from app.modules.calendar import service as calendar
from app.modules.catalog import service as catalog
from app.modules.profile import service as profile
from app.modules.recommendation import service

PLAN_STATUSES = [ParticipationStatus.PLANNED, ParticipationStatus.REGISTERED]


@dataclass(frozen=True)
class NextPlan:
    activity: ActivitySummaryDTO
    status: ParticipationStatus
    start_at: datetime | None
    start_has_time: bool
    needs_review: bool


@dataclass(frozen=True)
class SuggestedActivity:
    recommendation: RecommendationItem
    session: SessionDTO | None


@dataclass(frozen=True)
class Suggestions:
    items: list[SuggestedActivity]
    schedule_source: str | None


def next_plan(db: Session, plans: list[ParticipationDTO], now: datetime) -> NextPlan | None:
    """Show the next chosen session, or a plan whose schedule needs review."""
    activities = {a.id: a for a in catalog.get_activities(db, [p.activity.id for p in plans])}
    today = timeutil.to_local(now).date()
    upcoming: list[NextPlan] = []
    for plan in plans:
        activity = activities.get(plan.activity.id)
        if activity is None or activity.status != ActivityStatus.PUBLISHED:
            continue
        if activity.schedule_postponed:
            upcoming.append(NextPlan(plan.activity, plan.status, None, False, True))
            continue
        selected_ids = set(plan.selected_session_ids)
        if activity.sessions:
            if activity.attendance_requirement == AttendanceRequirement.ALL_SESSIONS:
                choices = activity.sessions
            else:
                choices = [item for item in activity.sessions if item.id in selected_ids]
            if not choices or (
                selected_ids
                and activity.attendance_requirement != AttendanceRequirement.ALL_SESSIONS
                and len(choices) != len(selected_ids)
            ):
                upcoming.append(NextPlan(plan.activity, plan.status, None, False, True))
                continue
        else:
            choices = [activity]
        for choice in choices:
            start = choice.start_at
            if start and (
                start <= now if choice.start_has_time else timeutil.to_local(start).date() < today
            ):
                continue
            upcoming.append(
                NextPlan(plan.activity, plan.status, start, choice.start_has_time, start is None)
            )
    return min(
        upcoming,
        key=lambda plan: (plan.start_at is None, plan.start_at or now, plan.activity.id),
        default=None,
    )


def _in_window(
    slot: ActivityDTO | SessionDTO, now: datetime, since: datetime, until: datetime
) -> bool:
    return (
        slot.start_has_time
        and slot.start_at is not None
        and now < slot.start_at < until
        and slot.start_at >= since
        and (slot.end_at is None or slot.end_at <= until)
    )


def _suitable_slot(
    activity: ActivityDTO, item: RecommendationItem, now: datetime, since: datetime, until: datetime
) -> tuple[bool, SessionDTO | None]:
    if (
        activity.status != ActivityStatus.PUBLISHED
        or activity.schedule_postponed
        or (activity.registration_deadline is not None and activity.registration_deadline <= now)
    ):
        return False, None
    if not activity.sessions:
        return item.conflict.status == ConflictStatus.NO_CONFLICT and _in_window(
            activity, now, since, until
        ), None
    requirement = activity.attendance_requirement
    if requirement == AttendanceRequirement.ALL_SESSIONS:
        return item.conflict.status == ConflictStatus.NO_CONFLICT and all(
            _in_window(session, now, since, until) for session in activity.sessions
        ), None
    if requirement != AttendanceRequirement.ANY_ONE_SESSION:
        return False, None
    session = min(
        (
            session
            for session in activity.sessions
            if session.id in item.conflict.feasible_session_ids
            and _in_window(session, now, since, until)
        ),
        key=lambda session: (session.start_at or until, session.id),
        default=None,
    )
    return session is not None, session


def suggestions(
    db: Session,
    user_id: UUID,
    now: datetime,
    last_day: date,
    *,
    limit: int,
    first_day: date | None = None,
    prioritize_drl: bool = False,
) -> Suggestions:
    """Pick ranked, actionable activities within the displayed local date window."""
    first_day = first_day or timeutil.to_local(now).date()
    since = datetime.combine(first_day, time.min, tzinfo=timeutil.LOCAL_TZ)
    until = datetime.combine(last_day + timedelta(days=1), time.min, tzinfo=timeutil.LOCAL_TZ)
    if calendar.busy_snapshot_covers(calendar.get_connection(db, user_id), now, until):
        source = "Theo lịch trên CampusQuest và Google Calendar đã đồng bộ."
    else:
        intervals = profile.get_busy_intervals(db, user_id, now, until)
        source = (
            "Theo lịch đã nhập trên CampusQuest."
            if any(interval.kind != IntervalKind.GOOGLE for interval in intervals)
            else None
        )
    if source is None:
        return Suggestions([], None)

    ranked = service._get_recommendations(
        db,
        user_id,
        RecommendationFilters(date_from=first_day, date_to=last_day, limit=-1),
        use_cache=False,
    )
    candidates = [
        item
        for item in ranked.items
        if item.eligibility.status == EligibilityStatus.ELIGIBLE
        and item.conflict.status in (ConflictStatus.NO_CONFLICT, ConflictStatus.PARTIAL)
        and (not prioritize_drl or item.useful_gain.max > 0)
    ]
    if prioritize_drl:
        candidates.sort(key=lambda item: (item.useful_gain.min, item.useful_gain.max), reverse=True)
    activities = {a.id: a for a in catalog.get_activities(db, [r.activity.id for r in candidates])}
    items: list[SuggestedActivity] = []
    for item in candidates:
        activity = activities.get(item.activity.id)
        if activity is None:
            continue
        suitable, session = _suitable_slot(activity, item, now, since, until)
        if suitable:
            items.append(SuggestedActivity(item, session))
            if len(items) == limit:
                break
    return Suggestions(items, source)
