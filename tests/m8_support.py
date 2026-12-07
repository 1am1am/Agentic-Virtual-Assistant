"""Shared test helpers of M8 (profile + tracker): SQLite DB, frozen clock, activity factory, fakes.

Owner: M8 | Layer: edge (tests)

Why SQLite: the M8 unit tests must run without Docker/PostgreSQL. Only the five M8 tables are
created (plus id-only stand-ins for `users`, `activities`, `drl_evaluations` so foreign keys
resolve). PostgreSQL-only server defaults (`'{}'::text[]`) and the partial unique index on
`terms.is_current` are dropped from the COPY used here; the ORM models map ARRAY/JSONB to JSON on
SQLite through `with_variant` (app/models/profile.py, tracker.py). PostgreSQL schema unchanged.
"""

import uuid
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Column, Engine, MetaData, Table, Uuid, create_engine, insert
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.events import DomainEvent
from app.contracts.extraction import EligibilityConstraints
from app.core import timeutil
from app.models.profile import BusySlot, StudentProfile, Term
from app.models.tracker import Evidence, Participation
from app.modules.notifications.service import TRACKER_REMINDER_TYPES, ReminderSpec
from app.modules.profile import integrations as profile_integrations
from app.modules.tracker import integrations as tracker_integrations

VN = ZoneInfo("Asia/Ho_Chi_Minh")
M8_TABLES = (Term, StudentProfile, BusySlot, Participation, Evidence)


def vn(y: int, mo: int, d: int, h: int = 0, mi: int = 0) -> datetime:
    """Aware datetime in Vietnam time (converted to UTC by the code under test)."""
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
    for model in M8_TABLES:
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


class M8Env:
    """Database + helpers for one test."""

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


def make_session(
    start: datetime | None,
    end: datetime | None = None,
    *,
    has_time: bool = True,
    label: str | None = None,
) -> SessionDTO:
    return SessionDTO(
        id=uuid.uuid4(),
        label=label,
        start_at=start,
        start_has_time=has_time and start is not None,
        end_at=end,
        location_text=None,
        campus_code=None,
    )


def make_activity(**over: Any) -> ActivityDTO:
    created = datetime(2026, 11, 1, tzinfo=UTC)
    data: dict[str, Any] = dict(
        id=uuid.uuid4(),
        title="Hoạt động thử",
        summary=None,
        organizer=None,
        format="offline",
        campus_code=None,
        start_at=None,
        start_has_time=False,
        end_at=None,
        registration_deadline=None,
        tags=[],
        status="published",
        overall_basis=None,
        location_text=None,
        online_platform=None,
        sessions=[],
        attendance_requirement="unknown",
        registration_url=None,
        eligibility=EligibilityConstraints(),
        roles_offered=[],
        required_evidence=None,
        explicit_drl=[],
        confidence_level="high",
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        year_inferred=False,
        field_evidence={},
        field_sources={},
        created_by=None,
        confirmed_by=None,
        confirmed_at=None,
        canonical_url=None,
        source_urls=[],
        created_at=created,
        updated_at=created,
    )
    data.update(over)
    return ActivityDTO.model_validate(data)


def register(activity: ActivityDTO) -> ActivityDTO:
    """Make the catalog stubs of both M8 packages return this activity."""
    profile_integrations.register_fake_activity(activity)
    tracker_integrations.register_fake_activity(activity)
    return activity


class Clock:
    """Frozen, movable clock plugged into M1's ``timeutil.set_clock`` hook."""

    def __init__(self, at: datetime) -> None:
        self.at = at.astimezone(UTC)

    def __call__(self) -> datetime:
        return self.at

    def set(self, at: datetime) -> None:
        self.at = at.astimezone(UTC)


@pytest.fixture
def clock() -> Iterator[Clock]:
    frozen = Clock(vn(2026, 11, 18, 9, 0))
    timeutil.set_clock(frozen)
    try:
        yield frozen
    finally:
        timeutil.set_clock(None)


def queued_events(db: Session) -> list[DomainEvent]:
    """Events published on ``db`` and not yet dispatched (reads M1's queue in ``db.info``)."""
    return [getattr(item, "event", item) for item in db.info.get("events", [])]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[M8Env]:
    """SQLite DB + M8 stubs. The real M6 catalog (now implemented) needs PostgreSQL, so the
    unit tests hide the other modules from the integration adapters to exercise the stub path."""
    for module in (profile_integrations, tracker_integrations):
        for name in ("catalog_service", "calendar_service", "drl_service", "notifications_service"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, SimpleNamespace())

    def reconcile_stub(
        db: Session, user_id: uuid.UUID, activity_id: uuid.UUID, desired: Sequence[ReminderSpec]
    ) -> None:
        # Unit tests observe the final pending set. Row identity and catch-up are tested on PG.
        tracker_integrations.cancel_pending(db, user_id, activity_id, list(TRACKER_REMINDER_TYPES))
        for item in desired:
            if item.due_at > timeutil.now():
                tracker_integrations.notify(
                    db,
                    user_id,
                    item.type,
                    activity_id,
                    item.title_vi,
                    item.message_vi,
                    payload=item.payload,
                    due_at=item.due_at,
                )

    monkeypatch.setattr(tracker_integrations, "reconcile_reminders", reconcile_stub)
    profile_integrations.reset_fakes()
    tracker_integrations.reset_fakes()
    yield M8Env()
    profile_integrations.reset_fakes()
    tracker_integrations.reset_fakes()


@pytest.fixture
def db(env: M8Env) -> Iterator[Session]:
    session = env.session()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
