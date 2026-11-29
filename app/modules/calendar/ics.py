""".ics builder (pure).

Owner: M7 | Layer: L2 | Status: implemented (T7.7)
Private to this module: other modules must not import it.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

from icalendar import Calendar, Event

from app.contracts.activity import ActivityDTO, SessionDTO
from app.modules.calendar.links import (
    as_utc,
    event_details,
    event_location,
    event_title,
    resolve_event_times,
)


def _add_vevent(
    cal: Calendar,
    *,
    uid: str,
    summary: str,
    location: str,
    description: str,
    start_at,
    end_at,
    dtstamp,
    activity_url: str,
) -> None:
    entry = Event()
    entry.add("uid", uid)
    entry.add("dtstamp", as_utc(dtstamp))
    entry.add("dtstart", start_at)
    entry.add("dtend", end_at)
    entry.add("summary", summary)
    if location:
        entry.add("location", location)
    if description:
        entry.add("description", description)
    if activity_url.strip():
        entry.add("url", activity_url.strip())
    cal.add_component(entry)


def build_ics(activity: ActivityDTO, sessions: list[SessionDTO], activity_url: str) -> str:
    """Build an iCalendar (.ics) document for timed sessions (or the activity if no sessions)."""
    cal = Calendar()
    cal.add("prodid", "-//CampusQuest//HCMUS Assistant//VI")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")

    dtstamp = activity.updated_at or activity.created_at
    if sessions:
        for session in sessions:
            resolved = resolve_event_times(session.start_at, session.start_has_time, session.end_at)
            if resolved is None:
                continue
            start_utc, end_utc, end_assumed = resolved
            _add_vevent(
                cal,
                uid=f"{session.id}@campusquest.local",
                summary=event_title(activity, session),
                location=event_location(activity, session),
                description=event_details(activity, activity_url, end_assumed=end_assumed),
                start_at=start_utc,
                end_at=end_utc,
                dtstamp=dtstamp,
                activity_url=activity_url,
            )
    else:
        resolved = resolve_event_times(activity.start_at, activity.start_has_time, activity.end_at)
        if resolved is not None:
            start_utc, end_utc, end_assumed = resolved
            _add_vevent(
                cal,
                uid=f"{activity.id}@campusquest.local",
                summary=event_title(activity, None),
                location=event_location(activity, None),
                description=event_details(activity, activity_url, end_assumed=end_assumed),
                start_at=start_utc,
                end_at=end_utc,
                dtstamp=dtstamp,
                activity_url=activity_url,
            )

    return cal.to_ical().decode("utf-8")
