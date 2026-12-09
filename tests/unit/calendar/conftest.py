"""Shared fixtures for M7 Calendar unit tests (SQLite in-memory + Fernet key + frozen clock)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import Column, Engine, MetaData, Table, Uuid, create_engine, insert
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings
from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.extraction import EligibilityConstraints
from app.core import timeutil
from app.models.calendar import CalendarBusyInterval, CalendarConnection, CalendarEventLink
from app.models.profile import BusySlot, StudentProfile, Term
from app.models.tracker import Evidence, Participation
from app.modules.calendar import google_client

VN = ZoneInfo("Asia/Ho_Chi_Minh")
_TABLES = (
    CalendarConnection,
    CalendarBusyInterval,
    CalendarEventLink,
    Term,
    StudentProfile,
    BusySlot,
    Participation,
    Evidence,
)


def vn(y: int, mo: int, d: int, h: int = 0, mi: int = 0) -> datetime:
    """Aware datetime in Vietnam time."""
    return datetime(y, mo, d, h, mi, tzinfo=VN)


def make_engine() -> tuple[Engine, Table]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    md = MetaData()
    users = Table("users", md, Column("id", Uuid(), primary_key=True))
    Table("activities", md, Column("id", Uuid(), primary_key=True))
    Table("drl_evaluations", md, Column("id", Uuid(), primary_key=True))
    for model in _TABLES:
        copy = model.__table__.to_metadata(md)
        for column in copy.columns:
            default = column.server_default
            if default is not None and "::" in str(getattr(default, "arg", "")):
                column.server_default = None
        for index in list(copy.indexes):
            if index.dialect_options["postgresql"].get("where") is not None:
                copy.indexes.discard(index)
    md.create_all(engine)
    return engine, users


class CalEnv:
    """In-memory SQLite database + helper factory for calendar tests."""

    def __init__(self) -> None:
        self.engine, self._users = make_engine()
        self.factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def user(self) -> uuid.UUID:
        user_id = uuid.uuid4()
        with self.engine.begin() as connection:
            connection.execute(insert(self._users).values(id=user_id))
        return user_id

    def session(self) -> Session:
        return self.factory()


class Clock:
    """Mutable frozen clock for timeutil."""

    def __init__(self, at: datetime) -> None:
        self.at = at.astimezone(UTC)

    def __call__(self) -> datetime:
        return self.at

    def set(self, at: datetime) -> None:
        self.at = at.astimezone(UTC)


@pytest.fixture
def cal_clock() -> Iterator[Clock]:
    clock = Clock(vn(2026, 11, 12, 9, 0))
    timeutil.set_clock(clock)
    try:
        yield clock
    finally:
        timeutil.set_clock(None)


@pytest.fixture
def cal_env(monkeypatch: pytest.MonkeyPatch, cal_clock: Clock) -> Iterator[CalEnv]:
    del cal_clock
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("CALENDAR_TOKEN_KEY", key)
    monkeypatch.setenv("GOOGLE_CALENDAR_MODE", "fake")
    get_settings.cache_clear()
    google_client.set_client(None)
    env = CalEnv()
    try:
        yield env
    finally:
        google_client.set_client(None)
        get_settings.cache_clear()


@pytest.fixture
def db(cal_env: CalEnv) -> Iterator[Session]:
    session = cal_env.session()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def make_session(
    start: datetime | None,
    end: datetime | None = None,
    *,
    has_time: bool = True,
    label: str | None = None,
    location_text: str | None = None,
) -> SessionDTO:
    return SessionDTO(
        id=uuid.uuid4(),
        label=label,
        start_at=start,
        start_has_time=has_time and start is not None,
        end_at=end,
        location_text=location_text,
        campus_code=None,
    )


def make_activity(**over: Any) -> ActivityDTO:
    created = datetime(2026, 11, 1, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "title": "Hội thảo AI HCMUS",
        "summary": "Chia sẻ hướng dẫn nghiên cứu khoa học sinh viên.",
        "organizer": "Đoàn khoa CNTT",
        "format": "offline",
        "campus_code": "nvc",
        "start_at": None,
        "start_has_time": False,
        "end_at": None,
        "registration_deadline": None,
        "tags": [],
        "status": "published",
        "overall_basis": None,
        "location_text": "Hội trường I, 227 Nguyễn Văn Cừ",
        "online_platform": None,
        "sessions": [],
        "attendance_requirement": "unknown",
        "registration_url": None,
        "eligibility": EligibilityConstraints(),
        "roles_offered": [],
        "required_evidence": None,
        "explicit_drl": [],
        "confidence_level": "high",
        "missing_fields": [],
        "warnings": [],
        "uncertain_fields": [],
        "year_inferred": False,
        "field_evidence": {},
        "field_sources": {},
        "created_by": None,
        "confirmed_by": None,
        "confirmed_at": None,
        "canonical_url": None,
        "source_urls": [],
        "created_at": created,
        "updated_at": created,
    }
    data.update(over)
    return ActivityDTO.model_validate(data)
