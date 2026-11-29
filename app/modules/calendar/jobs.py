"""sync_stale_connections at start-up.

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
