"""ORM models: calendar_connections, calendar_busy_intervals.

Owner: M7 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

import uuid
from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, LargeBinary, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY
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
