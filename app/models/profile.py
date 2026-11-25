"""ORM models: terms, student_profiles, busy_slots.

Owner: M8 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md
"""

import uuid
from datetime import date, datetime, time

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, SmallInteger, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeEngine

from app.contracts.enums import BusySlotKind, BusySlotSource
from app.models.base import EMPTY_TEXT_ARRAY, Base, UUIDPrimaryKeyMixin, enum_check


def _text_array() -> TypeEngine[list[str]]:
    """`text[]` on PostgreSQL (unchanged schema); JSON on SQLite for the M8 unit tests only."""
    return ARRAY(Text).with_variant(JSON(), "sqlite")


class Term(UUIDPrimaryKeyMixin, Base):
    """A semester or school year, the period a conduct score belongs to (docs/02 §4.8)."""

    __tablename__ = "terms"

    code: Mapped[str] = mapped_column(unique=True)  # e.g. 2026-2027-HK1
    name: Mapped[str]
    start_date: Mapped[date]
    end_date: Mapped[date]
    is_current: Mapped[bool]

    __table_args__ = (
        CheckConstraint("start_date <= end_date", name="date_range"),
        # At most one current term: the partial unique index allows one row with is_current.
        Index(
            "uq_terms_one_current",
            "is_current",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )


class StudentProfile(Base):
    """The private profile of a student, one row per user (docs/02 §4.8).

    Vocabulary arrays (campuses, formats, tags) have no CHECK on their elements: the services
    validate them against the enums and `data/vocab` (E4, IO-41).
    """

    __tablename__ = "student_profiles"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    faculty_code: Mapped[str | None]
    cohort: Mapped[str | None]
    preferred_campus_codes: Mapped[list[str]] = mapped_column(
        _text_array(), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )
    preferred_formats: Mapped[list[str]] = mapped_column(
        _text_array(), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )
    interest_tags: Mapped[list[str]] = mapped_column(
        _text_array(), nullable=False, server_default=text(EMPTY_TEXT_ARRAY)
    )
    current_term_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("terms.id", ondelete="SET NULL")
    )
    onboarding_completed: Mapped[bool] = mapped_column(server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class BusySlot(UUIDPrimaryKeyMixin, Base):
    """A time the student is busy: a weekly slot or a one-off interval (docs/02 §4.8).

    A weekly slot uses `weekday` + `start_time`/`end_time` (local wall-clock times, IO-35);
    a one-off slot uses `start_at`/`end_at` (UTC, IO-31). The two shapes never mix.
    """

    __tablename__ = "busy_slots"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    term_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("terms.id", ondelete="CASCADE"))
    kind: Mapped[str]
    weekday: Mapped[int | None] = mapped_column(SmallInteger)  # 0 = Monday ... 6 = Sunday
    start_time: Mapped[time | None]
    end_time: Mapped[time | None]
    start_at: Mapped[datetime | None]
    end_at: Mapped[datetime | None]
    label: Mapped[str | None]
    source: Mapped[str]

    __table_args__ = (
        enum_check("kind", BusySlotKind),
        enum_check("source", BusySlotSource),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="weekday_range"),
        # INV-8: valid busy ranges. A weekly slot may not run past midnight (M08 §8).
        CheckConstraint("start_time < end_time", name="time_range"),
        CheckConstraint("start_at < end_at", name="at_range"),
        # The shape follows `kind`, so a slot without times cannot exist (C1).
        CheckConstraint(
            f"(kind = '{BusySlotKind.WEEKLY.value}' AND weekday IS NOT NULL"
            " AND start_time IS NOT NULL AND end_time IS NOT NULL"
            " AND start_at IS NULL AND end_at IS NULL)"
            f" OR (kind = '{BusySlotKind.ONE_OFF.value}' AND weekday IS NULL"
            " AND start_time IS NULL AND end_time IS NULL"
            " AND start_at IS NOT NULL AND end_at IS NOT NULL)",
            name="kind_fields",
        ),
        Index("ix_busy_slots_user_id", "user_id"),
    )
