"""ORM models: calendar_connections, calendar_busy_intervals, calendar_event_links.

Owner: M7 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeEngine

from app.contracts.enums import CalendarStatus
from app.models.base import EMPTY_TEXT_ARRAY, Base, UUIDPrimaryKeyMixin, enum_check, values_check

# docs/02 §4.7: `provider` is checked against ('google'); there is no enum for it (E1).
CALENDAR_PROVIDERS: tuple[str, ...] = ("google",)


def _text_array() -> TypeEngine[list[str]]:
    """`text[]` on PostgreSQL (unchanged schema); JSON on SQLite for unit tests only."""
    return ARRAY(Text).with_variant(JSON(), "sqlite")


class CalendarConnection(Base):
    """A student's Google Calendar connection, at most one per user (docs/02 §4.7).

    The refresh token is stored encrypted (Fernet, key `CALENDAR_TOKEN_KEY`); it is never logged.
    Disconnecting deletes the row, and the busy intervals go with it (CASCADE).
    """

    __tablename__ = "calendar_connections"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    provider: Mapped[str]
    encrypted_refresh_token: Mapped[bytes] = mapped_column(LargeBinary)  # Fernet ciphertext
    scopes: Mapped[list[str]] = mapped_column(
        _text_array(), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )  # granted scopes
    # Selected calendars; the primary calendar is stored as the literal `primary`.
    calendar_ids: Mapped[list[str]] = mapped_column(
        _text_array(), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )
    status: Mapped[str]
    last_synced_at: Mapped[datetime | None]
    last_error: Mapped[str | None]  # a short code only, never a message from Google
    connected_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
    # Plan 6: automatic sync of tracked activities into a CampusQuest calendar the app created.
    event_sync_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    app_calendar_id: Mapped[str | None] = mapped_column(String(255))
    event_sync_error: Mapped[str | None] = mapped_column(String(64))  # short code only
    event_sync_pushed_at: Mapped[datetime | None]
    # Plan 7: the student's own reminder rules; NULL = the default set (reminder_rules.DEFAULT_RULES).
    reminder_rules: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )

    __table_args__ = (
        values_check("provider", CALENDAR_PROVIDERS),
        enum_check("status", CalendarStatus),
    )


class CalendarBusyInterval(UUIDPrimaryKeyMixin, Base):
    """One free/busy interval imported from Google Calendar (docs/02 §4.7).

    INV-13: busy time only. There is deliberately no column for a title, description, attendee
    or location, so such data cannot be stored. Each sync deletes and re-inserts the user's
    intervals in one transaction (M7).
    """

    __tablename__ = "calendar_busy_intervals"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("calendar_connections.user_id", ondelete="CASCADE")
    )
    calendar_id: Mapped[str]
    start_at: Mapped[datetime]
    end_at: Mapped[datetime]
    imported_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (
        # INV-8: a valid, non-empty range (IO-34: intervals are half-open).
        CheckConstraint("start_at < end_at", name="range_valid"),
        Index("ix_calendar_busy_intervals_user_id", "user_id"),
    )


class CalendarEventLink(UUIDPrimaryKeyMixin, Base):
    """The wanted state of one event the app writes to the student's CampusQuest calendar.

    One row = one event (user x activity x session). Handlers only write this desired state; a
    push job calls Google later (Plan 6). INV-13: only ids and the event body the app itself
    built are stored, never anything read from the student's own events.

    ``state``: ``pending_upsert`` / ``pending_delete`` / ``synced`` / ``user_deleted``
    (constants live in ``app/modules/calendar/event_sync.py``).
    ``activity_id`` has no foreign key on purpose (it is another module's table).
    """

    __tablename__ = "calendar_event_links"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("calendar_connections.user_id", ondelete="CASCADE")
    )
    activity_id: Mapped[uuid.UUID]
    session_key: Mapped[str] = mapped_column(String(36))  # str(session_id) or "-"
    google_event_id: Mapped[str] = mapped_column(String(64))
    body: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )  # NULL when pending_delete
    content_hash: Mapped[str | None] = mapped_column(String(64))
    pushed_hash: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16))
    restore: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    next_attempt_at: Mapped[datetime | None]  # NULL = push now
    last_error: Mapped[str | None] = mapped_column(String(32))
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "activity_id", "session_key", name="uq_calendar_event_link"),
        Index("ix_calendar_event_links_user_id", "user_id"),
        Index("ix_calendar_event_links_activity_id", "activity_id"),
        Index("ix_calendar_event_links_pending", "state", "next_attempt_at"),
    )
