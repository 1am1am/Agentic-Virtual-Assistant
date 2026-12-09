"""Shared fixtures and DTO builders for M7 Recommendation tests (SQLite in-memory + frozen clock)."""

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
from app.contracts.common import PointRange
from app.contracts.drl import (
    AwardOptionDTO,
    CategoryDTO,
    CategoryScoreSummary,
    EvaluationDTO,
    RegulationDTO,
    ScoreSummary,
    UsefulGain,
)
from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    DRLBasis,
    OrganizerLevel,
    OverallBasis,
    ParticipantRole,
    TermScope,
)
from app.contracts.extraction import EligibilityConstraints
from app.contracts.profile import ProfileDTO
from app.core import timeutil
from app.models.calendar import CalendarBusyInterval, CalendarConnection, CalendarEventLink
from app.models.profile import BusySlot, StudentProfile, Term
from app.models.recommendation import HiddenActivity
from app.models.tracker import Evidence, Participation
from app.modules.calendar import google_client
from app.modules.recommendation import service as recommendation_service

VN = ZoneInfo("Asia/Ho_Chi_Minh")
_TABLES = (
    HiddenActivity,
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
    """Aware datetime in Vietnam time (converted cleanly when needed)."""
    return datetime(y, mo, d, h, mi, tzinfo=VN)


def make_engine() -> tuple[Engine, Table, Table]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    md = MetaData()
    users = Table("users", md, Column("id", Uuid(), primary_key=True))
    activities = Table("activities", md, Column("id", Uuid(), primary_key=True))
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
    return engine, users, activities


class RecEnv:
    """In-memory SQLite database + seed helpers for recommendation tests."""

    def __init__(self) -> None:
        self.engine, self._users, self._activities = make_engine()
        self.factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def user(self) -> uuid.UUID:
        uid = uuid.uuid4()
        with self.engine.begin() as conn:
            conn.execute(insert(self._users).values(id=uid))
        return uid

    def seed_activity_id(self, activity_id: uuid.UUID | None = None) -> uuid.UUID:
        aid = activity_id or uuid.uuid4()
        with self.engine.begin() as conn:
            conn.execute(insert(self._activities).values(id=aid))
        return aid

    def session(self) -> Session:
        return self.factory()


class Clock:
    """Mutable frozen clock for ``timeutil``."""

    def __init__(self, at: datetime) -> None:
        self.at = at.astimezone(UTC)

    def __call__(self) -> datetime:
        return self.at

    def set(self, at: datetime) -> None:
        self.at = at.astimezone(UTC)


@pytest.fixture
def rec_clock() -> Iterator[Clock]:
    clock = Clock(vn(2026, 11, 20, 9, 0))
    timeutil.set_clock(clock)
    recommendation_service._clear_cache()
    try:
        yield clock
    finally:
        recommendation_service._clear_cache()
        timeutil.set_clock(None)


@pytest.fixture
def rec_env(monkeypatch: pytest.MonkeyPatch, rec_clock: Clock) -> Iterator[RecEnv]:
    del rec_clock
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("CALENDAR_TOKEN_KEY", key)
    monkeypatch.setenv("GOOGLE_CALENDAR_MODE", "fake")
    get_settings.cache_clear()
    google_client.set_client(None)
    env = RecEnv()
    try:
        yield env
    finally:
        recommendation_service._clear_cache()
        google_client.set_client(None)
        get_settings.cache_clear()


def make_profile(user_id: uuid.UUID | None = None, **over: Any) -> ProfileDTO:
    data: dict[str, Any] = dict(
        user_id=user_id or uuid.uuid4(),
        faculty_code="cntt",
        cohort="K2023",
        preferred_campus_codes=["nvc"],
        preferred_formats=[ActivityFormat.OFFLINE],
        interest_tags=[ActivityTag.CAREER],
        current_term_id=None,
        onboarding_completed=True,
    )
    data.update(over)
    return ProfileDTO(**data)


def make_session(
    start: datetime | None,
    end: datetime | None = None,
    *,
    has_time: bool = True,
    label: str | None = None,
    campus_code: str | None = None,
) -> SessionDTO:
    return SessionDTO(
        id=uuid.uuid4(),
        label=label,
        start_at=start.astimezone(UTC) if start is not None else None,
        start_has_time=has_time and start is not None,
        end_at=end.astimezone(UTC) if end is not None else None,
        location_text=None,
        campus_code=campus_code,
    )


def make_activity(**over: Any) -> ActivityDTO:
    now_utc = datetime(2026, 11, 1, tzinfo=UTC)
    start_at = over.pop("start_at", vn(2026, 11, 24, 8, 0).astimezone(UTC))
    end_at = over.pop("end_at", vn(2026, 11, 24, 11, 0).astimezone(UTC))
    reg_deadline = over.pop("registration_deadline", None)
    data: dict[str, Any] = dict(
        id=over.pop("id", uuid.uuid4()),
        title="Hoạt động mẫu",
        summary="Tóm tắt hoạt động mẫu",
        organizer="Đoàn khoa CNTT",
        format=ActivityFormat.OFFLINE,
        campus_code="nvc",
        start_at=start_at.astimezone(UTC) if start_at is not None else None,
        start_has_time=over.pop("start_has_time", start_at is not None),
        end_at=end_at.astimezone(UTC) if end_at is not None else None,
        registration_deadline=(reg_deadline.astimezone(UTC) if reg_deadline is not None else None),
        tags=[ActivityTag.CAREER],
        status=ActivityStatus.PUBLISHED,
        overall_basis=OverallBasis.EXPLICIT,
        location_text="Hội trường I, NVC",
        online_platform=None,
        sessions=[],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url=None,
        eligibility=EligibilityConstraints(open_to_all_students=True),
        roles_offered=[ParticipantRole.PARTICIPANT],
        required_evidence=None,
        explicit_drl=[],
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        year_inferred=False,
        field_evidence={},
        field_sources={},
        created_by=None,
        confirmed_by=None,
        confirmed_at=now_utc,
        canonical_url=None,
        source_urls=[],
        created_at=now_utc,
        updated_at=now_utc,
    )
    data.update(over)
    return ActivityDTO(**data)


def make_evaluation(
    activity_id: uuid.UUID,
    *,
    category_code: str | None = "C2",
    category_name: str | None = "Ý thức chấp hành nội quy",
    basis: DRLBasis = DRLBasis.EXPLICIT,
    points_min: float | None = 4.0,
    points_max: float | None = 4.0,
    confidence: ConfidenceLevel = ConfidenceLevel.HIGH,
    extra_options: list[AwardOptionDTO] | None = None,
) -> EvaluationDTO:
    options = [
        AwardOptionDTO(
            category_code=category_code,
            category_name=category_name,
            basis=basis,
            points_min=points_min,
            points_max=points_max,
            role_condition=ParticipantRole.PARTICIPANT,
            combination_group=0,
            confidence=confidence,
            rule_code="C2.TEST" if category_code else None,
            citation="Quy chế ĐRL",
            explanation="Cộng điểm tham gia hoạt động.",
            evidence_excerpt="Cộng 4 điểm ĐRL" if basis == DRLBasis.EXPLICIT else None,
        )
    ]
    if extra_options:
        options.extend(extra_options)
    overall = (
        OverallBasis.EXPLICIT
        if basis == DRLBasis.EXPLICIT
        else OverallBasis.ESTIMATED
        if basis == DRLBasis.ESTIMATED
        else OverallBasis.UNKNOWN
    )
    return EvaluationDTO(
        id=uuid.uuid4(),
        activity_id=activity_id,
        regulation_version_id=uuid.uuid4(),
        regulation_code="TEST-2026",
        is_test_regulation=True,
        evaluator_version="rules-1.0.0+drl_tagger/v2",
        overall_basis=overall,
        drl_features=[],
        organizer_level=OrganizerLevel.FACULTY,
        options=options,
        created_at=datetime(2026, 11, 20, 0, 0, tzinfo=UTC),
    )


def make_summary(
    user_id: uuid.UUID,
    term_id: uuid.UUID | None = None,
    *,
    potential_by_cat: dict[str, float] | None = None,
    target_by_cat: dict[str, float] | None = None,
    target_total: float = 80.0,
    total_expected_min: float = 30.0,
) -> ScoreSummary:
    pot = potential_by_cat or {}
    t_cat = target_by_cat or {}
    cats = [
        CategoryScoreSummary(
            code=code,
            name=name,
            max_points=20.0,
            confirmed=pot.get(code, 0.0),
            current=pot.get(code, 0.0),
            expected_min=pot.get(code, 0.0),
            expected_max=pot.get(code, 0.0),
            potential_min=pot.get(code, 0.0),
            potential_max=pot.get(code, 0.0),
            target=t_cat.get(code),
        )
        for code, name in (
            ("C1", "Học tập"),
            ("C2", "Ý thức kỷ luật"),
            ("C3", "Hoạt động chính trị - xã hội"),
            ("C4", "Phẩm chất công dân"),
            ("C5", "Phụ trách lớp - đoàn thể"),
        )
    ]
    total_pot = sum(c.potential_min for c in cats)
    return ScoreSummary(
        user_id=user_id,
        term_id=term_id or uuid.uuid4(),
        regulation_code="TEST-2026",
        categories=cats,
        total_confirmed=total_expected_min,
        total_current=total_expected_min,
        total_expected_min=total_expected_min,
        total_expected_max=total_expected_min,
        total_potential_min=total_pot,
        total_potential_max=total_pot,
        target_total=target_total,
        gap=max(0.0, target_total - total_expected_min),
    )


def make_regulation() -> RegulationDTO:
    return RegulationDTO(
        id=uuid.uuid4(),
        code="TEST-2026",
        name="Quy định thử",
        is_test_fixture=True,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code="C1", name="Học tập", max_points=20.0, position=1),
            CategoryDTO(code="C2", name="Ý thức kỷ luật", max_points=20.0, position=2),
            CategoryDTO(
                code="C3", name="Hoạt động chính trị - xã hội", max_points=20.0, position=3
            ),
            CategoryDTO(code="C4", name="Phẩm chất công dân", max_points=20.0, position=4),
            CategoryDTO(code="C5", name="Phụ trách lớp - đoàn thể", max_points=20.0, position=5),
        ],
        rules=[],
        features=[],
        total_max=100.0,
    )


def simple_useful_gain(
    *,
    category: str | None = "C2",
    points_min: float = 4.0,
    points_max: float | None = None,
    full_categories: list[str] | None = None,
    uncertain: bool = False,
) -> UsefulGain:
    p_max = points_min if points_max is None else points_max
    by_cat = (
        {category: PointRange(min=points_min, max=p_max)}
        if category is not None and p_max > 0
        else {}
    )
    return UsefulGain(
        min=points_min,
        max=p_max,
        by_category=by_cat,
        full_categories=full_categories or [],
        uncertain=uncertain,
    )
