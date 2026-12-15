"""Build student-facing plans and suggestions from the current service data."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import UUID

from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO, ActivitySummaryDTO, SessionDTO
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    AttendanceRequirement,
    ConflictStatus,
    EligibilityStatus,
    IntervalKind,
    ParticipationStatus,
)
from app.contracts.notifications import NotificationDTO
from app.contracts.recommendation import RecommendationFilters, RecommendationItem
from app.contracts.tracker import ParticipationDTO
from app.core import timeutil
from app.modules.calendar import service as calendar
from app.modules.catalog import service as catalog
from app.modules.profile import service as profile
from app.modules.recommendation import service

PLAN_STATUSES = [ParticipationStatus.PLANNED, ParticipationStatus.REGISTERED]

_DATES = (ActivityField.REGISTRATION_DEADLINE, ActivityField.START, ActivityField.END)
_DETAILS = (
    ActivityField.SESSIONS,
    ActivityField.LOCATION,
    ActivityField.FORMAT,
    ActivityField.ATTENDANCE,
    ActivityField.ELIGIBILITY,
    ActivityField.REGISTRATION_URL,
    ActivityField.EVIDENCE,
    ActivityField.EXPLICIT_DRL,
)


@dataclass(frozen=True)
class PlanChange:
    title: str
    status: str | None = None
    dates: tuple[tuple[ActivityField, str | None, str], ...] = ()
    details: tuple[ActivityField, ...] = ()


def _change_time(value: object) -> str | None:
    """Format a catalog timestamp, preserving date-only starts and rejecting naive times."""
    has_time = True
    if isinstance(value, dict):
        has_time = value.get("start_has_time") is not False
        value = value.get("start_at")
    if not isinstance(value, str):
        return None
    try:
        local = timeutil.to_local(datetime.fromisoformat(value))
    except (ValueError, OverflowError):
        return None
    return local.strftime("%d/%m/%Y · %H:%M" if has_time else "%d/%m/%Y")


def plan_change(activity: ActivitySummaryDTO, notice: NotificationDTO) -> PlanChange:
    """Summarize the latest delivered revision without echoing free-form change logs."""
    if activity.status == ActivityStatus.CANCELLED:
        return PlanChange(activity.title, "Đã hủy")
    if activity.schedule_postponed:
        return PlanChange(activity.title, "Tạm hoãn, chưa có lịch mới")

    changes = {change.field: change for change in notice.payload.changes}
    if not changes:
        # Older notices may only have a heading and a field identifier.
        title = notice.title_vi.removeprefix("Hoạt động đã thay đổi: ")
        return PlanChange(title, details=(notice.payload.field,) if notice.payload.field else ())

    dates = []
    for field in _DATES:
        if field in changes:
            change = changes[field]
            old, new = _change_time(change.old), _change_time(change.new)
            if old != new:
                dates.append((field, old, new or "Chưa rõ"))
    shown = {field for field, _, _ in dates}
    details = [field for field in (*_DATES, *_DETAILS) if field in changes and field not in shown]
    if not dates and not details:
        details = list(changes)
    return PlanChange(activity.title, dates=tuple(dates), details=tuple(details[:3]))


@dataclass(frozen=True)
class NextPlan:
    activity: ActivitySummaryDTO
    status: ParticipationStatus
    start_at: datetime | None
    start_has_time: bool
    needs_review: bool
    ongoing_until: datetime | None = None


@dataclass(frozen=True)
class SuggestedActivity:
    recommendation: RecommendationItem
    session: SessionDTO | None
    review_reason: str | None = None


@dataclass(frozen=True)
class Suggestions:
    items: list[SuggestedActivity]
    schedule_source: str | None


def next_plan(db: Session, plans: list[ParticipationDTO], now: datetime) -> NextPlan | None:
    """Prefer the next plan, falling back to an ongoing one with a known end."""
    activities = {a.id: a for a in catalog.get_activities(db, [p.activity.id for p in plans])}
    today = timeutil.to_local(now).date()
    upcoming: list[NextPlan] = []
    ongoing: list[NextPlan] = []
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
            if choice.end_at is not None and choice.end_at <= now:
                continue
            if start and (
                start <= now if choice.start_has_time else timeutil.to_local(start).date() < today
            ):
                if choice.end_at:
                    ongoing.append(
                        NextPlan(
                            plan.activity,
                            plan.status,
                            start,
                            choice.start_has_time,
                            False,
                            choice.end_at,
                        )
                    )
                continue
            upcoming.append(
                NextPlan(plan.activity, plan.status, start, choice.start_has_time, start is None)
            )
    if not upcoming and ongoing:
        return min(ongoing, key=lambda plan: (plan.ongoing_until or now, plan.activity.id))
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


def _date_only_in_window(activity: ActivityDTO, since: datetime, until: datetime) -> bool:
    """A date range can overlap the requested days without proving a time is free."""
    if activity.sessions or activity.start_has_time or activity.start_at is None:
        return False
    if activity.end_at is None:
        return since <= activity.start_at < until
    return activity.start_at < until and activity.end_at > since


def suggestions(
    db: Session,
    user_id: UUID,
    now: datetime,
    last_day: date,
    *,
    limit: int,
    first_day: date | None = None,
    prioritize_drl: bool = False,
    show_alternatives: bool = False,
) -> Suggestions:
    """Prefer confirmed fits. Only weekly answers may fall back to clearly labelled options."""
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
        if item.eligibility.status != EligibilityStatus.INELIGIBLE
        and item.conflict.status != ConflictStatus.CONFLICT
        and (
            show_alternatives
            or (
                item.eligibility.status == EligibilityStatus.ELIGIBLE
                and item.conflict.status != ConflictStatus.UNKNOWN
            )
        )
    ]
    if prioritize_drl:
        candidates.sort(key=lambda item: (item.useful_gain.min, item.useful_gain.max), reverse=True)
    activities = {a.id: a for a in catalog.get_activities(db, [r.activity.id for r in candidates])}
    items: list[SuggestedActivity] = []
    review: list[SuggestedActivity] = []
    for item in candidates:
        activity = activities.get(item.activity.id)
        if (
            activity is None
            or activity.status != ActivityStatus.PUBLISHED
            or activity.schedule_postponed
            or (
                activity.registration_deadline is not None and activity.registration_deadline <= now
            )
        ):
            continue
        suitable, session = _suitable_slot(activity, item, now, since, until)
        if suitable and item.eligibility.status == EligibilityStatus.ELIGIBLE:
            items.append(SuggestedActivity(item, session))
            if len(items) == limit:
                break
        elif show_alternatives and suitable:
            review.append(
                SuggestedActivity(
                    item,
                    session,
                    "Giờ này không trùng với lịch đã lưu. Cần kiểm tra điều kiện tham gia.",
                )
            )
        elif show_alternatives and _date_only_in_window(activity, since, until):
            reason = "Chưa rõ giờ nên chưa thể kiểm tra trùng lịch."
            if item.eligibility.status == EligibilityStatus.UNKNOWN:
                reason += " Cần kiểm tra điều kiện tham gia."
            review.append(SuggestedActivity(item, None, reason))
    if not items and review:
        review.sort(
            key=lambda choice: not (choice.session or choice.recommendation.activity).start_has_time
        )
        return Suggestions(review[:limit], source)
    return Suggestions(items, source)
