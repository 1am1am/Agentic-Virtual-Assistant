"""Decide when a Google free/busy snapshot covers a requested period."""

from datetime import datetime, timedelta

from app.contracts.calendar import CalendarConnectionDTO
from app.contracts.enums import CalendarStatus

SYNC_WINDOW = timedelta(days=60)
STALE_CONNECTION_AGE = timedelta(hours=24)


def busy_snapshot_covers(
    connection: CalendarConnectionDTO | None, now: datetime, until: datetime
) -> bool:
    """Check freshness and coverage of the snapshot used in an assistant answer."""
    if connection is None or connection.status != CalendarStatus.ACTIVE:
        return False
    synced = connection.last_synced_at
    return bool(
        synced and synced <= now < synced + STALE_CONNECTION_AGE and until <= synced + SYNC_WINDOW
    )
