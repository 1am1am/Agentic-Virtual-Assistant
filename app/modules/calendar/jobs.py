"""sync_stale_connections at start-up and the 5-minute push of queued calendar events.

Owner: M7 | Layer: L2 | Status: implemented (T7.6)
Scheduled / background work. Registered from app/jobs.py; never imported by other modules.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

from datetime import datetime

from app.modules.calendar import service


def sync_stale_connections(now: datetime) -> int:
    """Sync active Google Calendar connections whose ``last_synced_at`` is older than 24 h."""
    return service.sync_stale_connections(now)


def push_pending_events(now: datetime) -> int:
    """Send queued activity events to the students' CampusQuest calendars (Plan 6)."""
    return service.push_pending_events(now)
