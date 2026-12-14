"""Google Calendar 'create event' link builder (pure).

Owner: M7 | Layer: L2 | Status: implemented (T7.7)
Private to this module: other modules must not import it.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.enums import ActivityStatus
from app.core.timeutil import to_local

DEFAULT_DURATION = timedelta(hours=2)
MISSING_END_NOTE_VI = "Chưa rõ giờ kết thúc; tạm tính 2 giờ."
DATE_ONLY_NOTE_VI = "Thông báo chưa công bố giờ. Hãy cập nhật giờ khi có lịch chính thức."
GOOGLE_RENDER_BASE = "https://calendar.google.com/calendar/render"


def as_utc(value: datetime) -> datetime:
    """Normalize a datetime to aware UTC (naive inputs are assumed UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def format_google_utc(value: datetime) -> str:
    """Format an aware datetime as Google Calendar's ``YYYYMMDDTHHMMSSZ`` string."""
    return as_utc(value).strftime("%Y%m%dT%H%M%SZ")


def resolve_event_times(
    start_at: datetime | None,
    start_has_time: bool,
    end_at: datetime | None,
) -> tuple[datetime, datetime, bool] | None:
    """Return ``(start_utc, end_utc, end_assumed)`` or ``None`` if start time is unknown."""
    if start_at is None or not start_has_time:
        return None
    start_utc = as_utc(start_at)
    if end_at is not None:
        end_utc = as_utc(end_at)
        if end_utc > start_utc:
            return start_utc, end_utc, False
    return start_utc, start_utc + DEFAULT_DURATION, True


def event_title(activity: ActivityDTO, session: SessionDTO | None) -> str:
    """Build the calendar event title for an activity or one of its sessions."""
    if session is not None and session.label and session.label.strip():
        return f"{activity.title} — {session.label.strip()}"
    return activity.title


def event_location(activity: ActivityDTO, session: SessionDTO | None) -> str:
    """Pick the most specific non-empty location string without user personal data."""
    candidates = [
        session.location_text if session is not None else None,
        activity.location_text,
        activity.online_platform,
    ]
    for item in candidates:
        if item and item.strip():
            return item.strip()
    return ""


def event_details(activity: ActivityDTO, activity_url: str, *, end_assumed: bool) -> str:
    """Build the event description containing summary, activity link and any end fallback note."""
    lines: list[str] = []
    if activity.summary and activity.summary.strip():
        lines.append(activity.summary.strip())
    if activity_url.strip():
        lines.append(f"Xem chi tiết tại CampusQuest: {activity_url.strip()}")
    if end_assumed:
        lines.append(MISSING_END_NOTE_VI)
    return "\n".join(lines)


def can_export_to_calendar(activity: ActivityDTO) -> bool:
    """True only for published activities whose schedule is not postponed (#45, #52, #61)."""
    return activity.status == ActivityStatus.PUBLISHED and not activity.schedule_postponed


def google_calendar_link(
    activity: ActivityDTO, session: SessionDTO | None, activity_url: str
) -> str | None:
    """Build a pre-filled Google Calendar event creation URL, or ``None`` if start time is unknown."""
    if not can_export_to_calendar(activity):
        return None
    if session is not None:
        resolved = resolve_event_times(session.start_at, session.start_has_time, session.end_at)
    else:
        resolved = resolve_event_times(activity.start_at, activity.start_has_time, activity.end_at)
    if resolved is None:
        return None
    start_utc, end_utc, end_assumed = resolved
    return _google_event_url(
        activity,
        session,
        dates=f"{format_google_utc(start_utc)}/{format_google_utc(end_utc)}",
        details=event_details(activity, activity_url, end_assumed=end_assumed),
    )


def google_calendar_day_link(
    activity: ActivityDTO, session: SessionDTO | None, activity_url: str
) -> str | None:
    """Offer an all-day draft for a known local date with no announced start time."""
    if not can_export_to_calendar(activity):
        return None
    schedule = session if session is not None else activity
    if schedule.start_at is None or schedule.start_has_time:
        return None

    first_day = to_local(as_utc(schedule.start_at)).date()
    last_day = to_local(as_utc(schedule.end_at)).date() if schedule.end_at else first_day
    exclusive_end = max(first_day, last_day) + timedelta(days=1)
    details = event_details(activity, activity_url, end_assumed=False)
    return _google_event_url(
        activity,
        session,
        dates=f"{first_day:%Y%m%d}/{exclusive_end:%Y%m%d}",
        details="\n".join(filter(None, (details, DATE_ONLY_NOTE_VI))),
    )


def _google_event_url(
    activity: ActivityDTO, session: SessionDTO | None, *, dates: str, details: str
) -> str:
    params = {
        "action": "TEMPLATE",
        "text": event_title(activity, session),
        "dates": dates,
        "location": event_location(activity, session),
        "details": details,
    }
    return f"{GOOGLE_RENDER_BASE}?{urlencode(params)}"
