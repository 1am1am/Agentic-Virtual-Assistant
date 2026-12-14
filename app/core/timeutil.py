"""now(), to_local(), LOCAL_TZ = Asia/Ho_Chi_Minh. Never call datetime.now() elsewhere.

Owner: M1 | Layer: L0 | Status: implemented (T1.4)
Shared platform code (owner M1). Any module may import it.
Contract: docs/handoff/Module_IO_Rules.md §5.2 (IO-31, IO-32), §10.1
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

This is the ONLY module allowed to read the system clock; ``tests/unit/core/test_no_datetime_now.py``
scans ``app/`` and fails on any other ``datetime.now()`` / ``utcnow()`` / ``date.today()``.
Tests freeze time with ``frozen_clock(...)`` (or ``set_clock(...)``/``set_clock(None)``).
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

LOCAL_TZ: ZoneInfo = ZoneInfo("Asia/Ho_Chi_Minh")
DEFAULT_EVENT_DURATION: timedelta = timedelta(hours=2)

_clock: Callable[[], datetime] | None = None


def _require_aware(value: datetime, what: str) -> datetime:
    """Return ``value`` unchanged if timezone-aware, else raise ValueError."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware (IO-31)")
    return value


def now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime.

    >>> now().utcoffset().total_seconds()
    0.0
    """
    if _clock is None:
        return datetime.now(UTC)
    return _require_aware(_clock(), "clock override result").astimezone(UTC)


def to_local(dt: datetime) -> datetime:
    """Convert an aware datetime to Asia/Ho_Chi_Minh (display only, IO-31).

    >>> to_local(datetime(2026, 11, 18, 17, 0, tzinfo=UTC)).isoformat()
    '2026-11-19T00:00:00+07:00'
    """
    return _require_aware(dt, "dt").astimezone(LOCAL_TZ)


def set_clock(clock: Callable[[], datetime] | None) -> None:
    """Test hook: make ``now()`` call ``clock`` (must return an aware datetime); ``None`` restores the real clock."""
    global _clock
    _clock = clock


@contextmanager
def frozen_clock(moment: datetime) -> Iterator[None]:
    """Test hook: ``now()`` returns ``moment`` inside the block; the previous clock is restored after.

    >>> with frozen_clock(datetime(2026, 11, 18, 3, 0, tzinfo=UTC)):
    ...     now().isoformat()
    '2026-11-18T03:00:00+00:00'
    """
    _require_aware(moment, "moment")
    previous = _clock
    set_clock(lambda: moment)
    try:
        yield
    finally:
        set_clock(previous)


def as_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC (naive treated as UTC)."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def slot_is_ended(
    start_at: datetime | None,
    end_at: datetime | None,
    start_has_time: bool,
    now_utc: datetime,
) -> bool:
    """Return True when a single activity or session slot has ended for display/UX decisions.

    - Known ``end_at``: ended once ``end_at <= now_utc``.
    - Missing ``end_at`` & date-only (``start_has_time=False``, stored 00:00 VN):
      stays active through the end of that local calendar day.
    - Missing ``end_at`` & timed (``start_has_time=True``):
      ended once ``start_at + 2h <= now_utc``.
    """
    now_u = as_utc(now_utc)
    if end_at is not None:
        return as_utc(end_at) <= now_u
    if start_at is None:
        return False
    start_u = as_utc(start_at)
    if not start_has_time:
        return to_local(start_u).date() < to_local(now_u).date()
    return (start_u + DEFAULT_EVENT_DURATION) <= now_u


def activity_is_ended(
    activity: Any,
    now_utc: datetime,
    selected_session_ids: list[UUID] | None = None,
) -> bool:
    """Return True when an activity (or its selected sessions) has ended.

    Postponed activities are never considered ended. Multi-session activities
    are ended only when every relevant session has ended.
    """
    if getattr(activity, "schedule_postponed", False):
        return False
    sessions = getattr(activity, "sessions", None) or []
    if sessions:
        chosen_ids = set(selected_session_ids or [])
        relevant = [s for s in sessions if s.id in chosen_ids] if chosen_ids else list(sessions)
        relevant = relevant or list(sessions)
        return all(slot_is_ended(s.start_at, s.end_at, s.start_has_time, now_utc) for s in relevant)
    return slot_is_ended(
        getattr(activity, "start_at", None),
        getattr(activity, "end_at", None),
        bool(getattr(activity, "start_has_time", True)),
        now_utc,
    )
