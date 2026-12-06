"""Unit tests for private ORM-to-DTO read projections (M6-012).

Tests deterministic projection helpers in service.py:
- _activity_dto_from_row
- _activity_summary_from_row
- _revision_dto_from_row
- _session_dto_from_row

Verifies:
- ORM mapping roundtrip using isolated testBase + clock and stand-ins (no DB/SQLite).
- Strict UTC awareness and date-only VN local midnight (IO-33) vs unknown start.
- Provided session sequence order and duplicate source URLs preserved.
- Nested non-finite float rejection in eligibility, claims, and revisions.
- Missing required persisted fields fail closed (no fake defaults or clock).
- Container detachment in both directions (no shared mutable state).
- Subset-only summary row working without actor or detail columns.
- Exact public privacy shapes: created_by/confirmed_by UUID retained in ActivityDTO,
  dropped internal embedding/reject_reason/merged_into/raw_id/changed_by.
- Public service pure exports and __all__ unchanged.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import Column, Table
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase

import app.modules.catalog.service as catalog_service
from app.contracts.activity import (
    ActivityDTO,
    ActivitySummaryDTO,
    FieldChange,
    RevisionDTO,
    SessionDTO,
)
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    OverallBasis,
    ParticipantRole,
    RevisionReason,
    ValueSource,
)
from app.modules.catalog.service import (
    _activity_dto_from_row,
    _activity_summary_from_row,
    _revision_dto_from_row,
    _session_dto_from_row,
)
from tests.unit.catalog.legacy_models import _catalog_models_for

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
FIXED_NOW_UTC = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)

# IO-33: 2026-11-25 00:00:00 VN corresponds to 2026-11-24 17:00:00 UTC
VALID_VN_DATE_ONLY_UTC = datetime(2026, 11, 24, 17, 0, 0, tzinfo=UTC)


@pytest.fixture
def orm_bundle() -> Any:
    """Create an isolated DeclarativeBase with external stand-in tables and M6 models bundle."""

    class TestBase(DeclarativeBase):
        pass

    # External parent metadata stand-ins matching documented UUID PKs (no DB/SQLite)
    Table(
        "users",
        TestBase.metadata,
        Column("id", PG_UUID(as_uuid=True), primary_key=True),
    )
    Table(
        "raw_announcements",
        TestBase.metadata,
        Column("id", PG_UUID(as_uuid=True), primary_key=True),
    )

    clock = Mock(return_value=FIXED_NOW_UTC)
    return _catalog_models_for(TestBase, now_fn=clock)


def _make_valid_orm_activity(orm_bundle: Any, **overrides: Any) -> Any:
    """Build a valid unflushed Activity ORM object with explicit persisted defaults."""
    Activity = orm_bundle.Activity

    now = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    start = datetime(2026, 11, 25, 1, 30, 0, tzinfo=UTC)
    end = datetime(2026, 11, 25, 4, 30, 0, tzinfo=UTC)
    deadline = datetime(2026, 11, 24, 10, 0, 0, tzinfo=UTC)

    params: dict[str, Any] = {
        "id": uuid_pkg.uuid4(),
        "title": "Hội thảo Nghiên cứu Khoa học Sinh viên 2026",
        "summary": "Giới thiệu các đề tài nghiên cứu.",
        "organizer": "Đoàn trường ĐH KHTN",
        "format": "offline",
        "location_text": "Giảng đường 1",
        "campus_code": "NVL",
        "online_platform": None,
        "start_at": start,
        "start_has_time": True,
        "end_at": end,
        "attendance_requirement": "all_sessions",
        "registration_url": "https://example.edu.vn/reg",
        "registration_deadline": deadline,
        "eligibility": {
            "open_to_all_students": True,
            "faculty_codes": ["CNTT"],
            "unmapped_faculties": [],
            "cohorts": ["K22", "K23"],
            "other_conditions": None,
        },
        "roles_offered": ["participant"],
        "required_evidence": "Ảnh thẻ sinh viên",
        "tags": ["academic_seminar"],
        "explicit_drl": [
            {
                "category_text": "Học tập",
                "points_text": "+5 ĐRL",
                "points_min": 5.0,
                "points_max": 5.0,
                "applies_to_role": "participant",
                "combination_hint": None,
                "excerpt": "Tham gia được cộng 5 ĐRL",
            }
        ],
        "status": "published",
        "reject_reason": None,
        "merged_into_id": None,
        "confidence_level": "high",
        "missing_fields": [],
        "warnings": [],
        "uncertain_fields": [],
        "year_inferred": False,
        "field_evidence": {"title": "Trích từ tiêu đề"},
        "field_sources": {"title": "ai"},
        "created_by": uuid_pkg.uuid4(),
        "confirmed_by": uuid_pkg.uuid4(),
        "confirmed_at": now,
        "embedding": None,
        "canonical_url": "https://example.edu.vn/activities/1",
        "created_at": now,
        "updated_at": now,
    }
    params.update(overrides)
    return Activity(**params)


def _make_valid_orm_session(orm_bundle: Any, activity_id: uuid_pkg.UUID, **overrides: Any) -> Any:
    """Build a valid unflushed ActivitySession ORM object."""
    ActivitySession = orm_bundle.ActivitySession
    params: dict[str, Any] = {
        "id": uuid_pkg.uuid4(),
        "activity_id": activity_id,
        "label": "Phiên sáng",
        "start_at": datetime(2026, 11, 25, 1, 30, 0, tzinfo=UTC),
        "start_has_time": True,
        "end_at": datetime(2026, 11, 25, 4, 30, 0, tzinfo=UTC),
        "location_text": "Phòng F.102",
        "campus_code": "NVL",
        "position": 1,
    }
    params.update(overrides)
    return ActivitySession(**params)


def _make_valid_orm_revision(orm_bundle: Any, activity_id: uuid_pkg.UUID, **overrides: Any) -> Any:
    """Build a valid unflushed ActivityRevision ORM object."""
    ActivityRevision = orm_bundle.ActivityRevision
    now = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    params: dict[str, Any] = {
        "id": uuid_pkg.uuid4(),
        "activity_id": activity_id,
        "changes": [
            {
                "field": "title",
                "old": "Tiêu đề cũ",
                "new": "Tiêu đề mới",
            }
        ],
        "value_source": "user",
        "is_significant": False,
        "drl_relevant": False,
        "change_summary": "Sửa tiêu đề",
        "source_raw_announcement_id": uuid_pkg.uuid4(),
        "changed_by": uuid_pkg.uuid4(),
        "reason": "submitter_edit",
        "created_at": now,
    }
    params.update(overrides)
    return ActivityRevision(**params)


# --- Public Service Exports Invariant --------------------------------------------------------


def test_public_service_exports_and_all_unchanged() -> None:
    """Preserve the pure API; documented read additions must not export private projections."""
    assert {"decide", "dedup_features", "similarity"} <= set(catalog_service.__all__)
    assert not any(name.startswith("_") for name in catalog_service.__all__)
    # New projection helpers must be private
    assert hasattr(catalog_service, "_activity_dto_from_row")
    assert hasattr(catalog_service, "_activity_summary_from_row")
    assert hasattr(catalog_service, "_revision_dto_from_row")
    assert hasattr(catalog_service, "_session_dto_from_row")


# --- ActivityDTO Projection Tests ------------------------------------------------------------


def test_activity_dto_from_orm_roundtrip(orm_bundle: Any) -> None:
    """Full roundtrip projection from ORM Activity and Sessions to ActivityDTO."""
    act_orm = _make_valid_orm_activity(orm_bundle)
    s1_orm = _make_valid_orm_session(orm_bundle, act_orm.id, position=1, label="Phiên 1")
    s2_orm = _make_valid_orm_session(orm_bundle, act_orm.id, position=2, label="Phiên 2")

    source_urls = ["https://example.edu.vn/post/1", "https://example.edu.vn/post/2"]
    basis = OverallBasis.ESTIMATED

    dto = _activity_dto_from_row(
        act_orm,
        sessions=[s1_orm, s2_orm],
        source_urls=source_urls,
        overall_basis=basis,
    )

    assert isinstance(dto, ActivityDTO)
    assert dto.id == act_orm.id
    assert dto.title == act_orm.title
    assert dto.summary == act_orm.summary
    assert dto.organizer == act_orm.organizer
    assert dto.format == ActivityFormat.OFFLINE
    assert dto.status == ActivityStatus.PUBLISHED
    assert dto.attendance_requirement == AttendanceRequirement.ALL_SESSIONS
    assert dto.confidence_level == ConfidenceLevel.HIGH
    assert dto.overall_basis == OverallBasis.ESTIMATED
    assert dto.tags == [ActivityTag.ACADEMIC_SEMINAR]
    assert dto.roles_offered == [ParticipantRole.PARTICIPANT]

    # Sessions preserved
    assert len(dto.sessions) == 2
    assert isinstance(dto.sessions[0], SessionDTO)
    assert dto.sessions[0].id == s1_orm.id
    assert dto.sessions[0].label == "Phiên 1"
    assert dto.sessions[1].id == s2_orm.id
    assert dto.sessions[1].label == "Phiên 2"

    # Source URLs preserved
    assert dto.source_urls == source_urls

    # Metadata UUIDs retained (typed UUID, never logged/dumped)
    assert dto.created_by == act_orm.created_by
    assert dto.confirmed_by == act_orm.confirmed_by
    assert dto.confirmed_at == act_orm.confirmed_at
    assert dto.created_at == act_orm.created_at
    assert dto.updated_at == act_orm.updated_at

    # Check internal ORM fields are not in ActivityDTO schema
    assert "embedding" not in ActivityDTO.model_fields
    assert "reject_reason" not in ActivityDTO.model_fields
    assert "merged_into_id" not in ActivityDTO.model_fields
    assert "last_retrieved_at" not in ActivityDTO.model_fields


def test_activity_dto_preserves_provided_sequence_order_and_duplicate_urls(
    orm_bundle: Any,
) -> None:
    """Caller provided session sequence order and duplicate URLs are preserved without sorting or deduplication."""
    act_orm = _make_valid_orm_activity(orm_bundle)
    s_early = _make_valid_orm_session(orm_bundle, act_orm.id, position=1, label="Early")
    s_late = _make_valid_orm_session(orm_bundle, act_orm.id, position=2, label="Late")

    # Provided in reversed order
    dto = _activity_dto_from_row(
        act_orm,
        sessions=[s_late, s_early],
        source_urls=["https://a.vn", "https://a.vn", "https://b.vn"],
        overall_basis=None,
    )

    # Must stay in provided order: s_late then s_early
    assert dto.sessions[0].id == s_late.id
    assert dto.sessions[1].id == s_early.id

    # Duplicate URLs preserved characterization
    assert dto.source_urls == ["https://a.vn", "https://a.vn", "https://b.vn"]


def test_activity_dto_date_only_vn_midnight(orm_bundle: Any) -> None:
    """start_has_time=False requires exact IO-33 local VN midnight (00:00 VN)."""
    # Valid date-only start
    act_valid = _make_valid_orm_activity(
        orm_bundle,
        start_at=VALID_VN_DATE_ONLY_UTC,
        start_has_time=False,
    )
    dto = _activity_dto_from_row(
        act_valid,
        sessions=[],
        source_urls=[],
        overall_basis=None,
    )
    assert dto.start_at == VALID_VN_DATE_ONLY_UTC
    assert dto.start_has_time is False

    # Invalid date-only start (00:00 UTC is 07:00 VN, not midnight)
    act_invalid = _make_valid_orm_activity(
        orm_bundle,
        start_at=datetime(2026, 11, 25, 0, 0, 0, tzinfo=UTC),
        start_has_time=False,
    )
    with pytest.raises(ValueError, match="start_has_time=False requires 00:00 Vietnam local time"):
        _activity_dto_from_row(
            act_invalid,
            sessions=[],
            source_urls=[],
            overall_basis=None,
        )


def test_activity_dto_unknown_start_nullable_preserved(orm_bundle: Any) -> None:
    """Unknown start (start_at=None) preserves nullable and bool without invented time."""
    act_orm = _make_valid_orm_activity(
        orm_bundle,
        start_at=None,
        start_has_time=False,
        end_at=None,
    )
    dto = _activity_dto_from_row(
        act_orm,
        sessions=[],
        source_urls=[],
        overall_basis=None,
    )
    assert dto.start_at is None
    assert dto.start_has_time is False
    assert dto.end_at is None


def test_activity_dto_session_date_only_validation(orm_bundle: Any) -> None:
    """Session date-only also strictly validates IO-33 VN local midnight."""
    act_orm = _make_valid_orm_activity(orm_bundle)
    s_invalid = _make_valid_orm_session(
        orm_bundle,
        act_orm.id,
        start_at=datetime(2026, 11, 25, 0, 0, 0, tzinfo=UTC),  # 07:00 VN
        start_has_time=False,
    )
    with pytest.raises(ValueError, match="start_has_time=False requires 00:00 Vietnam local time"):
        _activity_dto_from_row(
            act_orm,
            sessions=[s_invalid],
            source_urls=[],
            overall_basis=None,
        )


def test_activity_dto_rejects_naive_and_normalizes_aware_db_datetimes(orm_bundle: Any) -> None:
    """Naive datetimes fail immediately; aware PostgreSQL TIMESTAMPTZ values normalize to UTC."""
    # 1. Naive start_at -> rejected
    act_naive_start = _make_valid_orm_activity(
        orm_bundle,
        start_at=datetime(2026, 11, 25, 8, 0, 0),  # no tzinfo
    )
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        _activity_dto_from_row(act_naive_start, sessions=[], source_urls=[], overall_basis=None)

    # 2. Aware non-UTC offset start_at (+07:00 from PG session TimeZone) -> normalized to UTC
    vn_start = datetime(2026, 11, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    vn_end = datetime(2026, 11, 25, 17, 0, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    act_offset_start = _make_valid_orm_activity(
        orm_bundle,
        start_at=vn_start,
        end_at=vn_end,
    )
    dto = _activity_dto_from_row(act_offset_start, sessions=[], source_urls=[], overall_basis=None)
    assert dto.start_at == datetime(2026, 11, 25, 8, 0, 0, tzinfo=UTC)
    assert dto.start_at.utcoffset() == timedelta(0)
    assert dto.end_at == datetime(2026, 11, 25, 10, 0, 0, tzinfo=UTC)

    # 3. Naive created_at -> rejected
    act_naive_created = _make_valid_orm_activity(
        orm_bundle,
        created_at=datetime(2026, 11, 20, 10, 0, 0),
    )
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        _activity_dto_from_row(act_naive_created, sessions=[], source_urls=[], overall_basis=None)

    # 4. Naive session start_at -> rejected
    act_orm = _make_valid_orm_activity(orm_bundle)
    s_naive = _make_valid_orm_session(
        orm_bundle,
        act_orm.id,
        start_at=datetime(2026, 11, 25, 8, 0, 0),
    )
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        _activity_dto_from_row(act_orm, sessions=[s_naive], source_urls=[], overall_basis=None)


def test_activity_dto_rejects_nested_non_finite_values(orm_bundle: Any) -> None:
    """Non-finite float values (NaN, Inf) in nested containers are rejected before JSON serialization."""
    # 1. NaN in eligibility
    act_nan_elig = _make_valid_orm_activity(
        orm_bundle,
        eligibility={
            "open_to_all_students": True,
            "faculty_codes": ["CNTT"],
            "cohorts": [],
            "other_conditions": float("nan"),  # NaN
        },
    )
    with pytest.raises(ValueError, match="Non-finite float value"):
        _activity_dto_from_row(act_nan_elig, sessions=[], source_urls=[], overall_basis=None)

    # 2. NaN in explicit_drl
    act_nan_drl = _make_valid_orm_activity(
        orm_bundle,
        explicit_drl=[
            {
                "category_text": "Học tập",
                "points_text": "5",
                "points_min": float("nan"),
                "points_max": 5.0,
                "excerpt": "excerpt",
            }
        ],
    )
    with pytest.raises(ValueError, match="Non-finite float value"):
        _activity_dto_from_row(act_nan_drl, sessions=[], source_urls=[], overall_basis=None)


@pytest.mark.parametrize("field", ["title", "status", "attendance_requirement", "created_at"])
def test_activity_dto_rejects_missing_required_persisted_fields(
    orm_bundle: Any, field: str
) -> None:
    """Missing required persisted fields fail closed without inventing fake defaults."""
    row = _make_valid_orm_activity(orm_bundle, **{field: None})
    with pytest.raises(ValidationError) as caught:
        _activity_dto_from_row(row, sessions=[], source_urls=[], overall_basis=None)
    assert any(error["loc"] == (field,) for error in caught.value.errors())


def test_activity_dto_input_container_invalid_cases(orm_bundle: Any) -> None:
    """Invalid input sequence types (str, bytes, None) are strictly rejected."""
    act_orm = _make_valid_orm_activity(orm_bundle)

    # source_urls is str or bytes
    with pytest.raises(TypeError, match="source_urls must be a sequence of strings"):
        _activity_dto_from_row(
            act_orm,
            sessions=[],
            source_urls="https://example.com",  # type: ignore[arg-type]
            overall_basis=None,
        )
    with pytest.raises(TypeError, match="source_urls must be a sequence of strings"):
        _activity_dto_from_row(
            act_orm,
            sessions=[],
            source_urls=b"https://example.com",  # type: ignore[arg-type]
            overall_basis=None,
        )
    with pytest.raises(TypeError, match="source_urls must be a sequence of strings"):
        _activity_dto_from_row(
            act_orm,
            sessions=[],
            source_urls=None,  # type: ignore[arg-type]
            overall_basis=None,
        )

    # source_urls contains None
    with pytest.raises(ValidationError):
        _activity_dto_from_row(
            act_orm,
            sessions=[],
            source_urls=["https://example.com", None],  # type: ignore[list-item]
            overall_basis=None,
        )

    # sessions is None, str, or bytes
    with pytest.raises(TypeError, match="sessions must be a sequence"):
        _activity_dto_from_row(
            act_orm,
            sessions=None,  # type: ignore[arg-type]
            source_urls=[],
            overall_basis=None,
        )
    with pytest.raises(TypeError, match="sessions must be a sequence"):
        _activity_dto_from_row(
            act_orm,
            sessions="invalid",  # type: ignore[arg-type]
            source_urls=[],
            overall_basis=None,
        )


def test_activity_dto_mutable_container_two_way_detachment(orm_bundle: Any) -> None:
    """Mutations on caller or ORM containers do not affect DTO, and DTO containers are isolated."""
    act_orm = _make_valid_orm_activity(
        orm_bundle,
        tags=["academic_seminar"],
        eligibility={
            "open_to_all_students": True,
            "faculty_codes": ["CNTT"],
            "cohorts": [],
        },
    )
    source_urls = ["https://example.com/1"]

    dto1 = _activity_dto_from_row(
        act_orm,
        sessions=[],
        source_urls=source_urls,
        overall_basis=None,
    )

    # Mutate ORM object and caller sequence
    act_orm.tags.append("volunteer")
    act_orm.eligibility["faculty_codes"].append("KHMT")
    source_urls.append("https://example.com/2")

    # DTO1 must not reflect the mutations
    assert dto1.tags == [ActivityTag.ACADEMIC_SEMINAR]
    assert dto1.eligibility.faculty_codes == ["CNTT"]
    assert dto1.source_urls == ["https://example.com/1"]

    # Second call gets fresh detached state reflecting new state of ORM object
    dto2 = _activity_dto_from_row(
        act_orm,
        sessions=[],
        source_urls=source_urls,
        overall_basis=None,
    )
    assert dto2.tags == [ActivityTag.ACADEMIC_SEMINAR, ActivityTag.VOLUNTEER]
    assert dto2.eligibility.faculty_codes == ["CNTT", "KHMT"]
    assert dto2.source_urls == ["https://example.com/1", "https://example.com/2"]

    # dto1 and dto2 are completely independent
    assert dto1.tags is not dto2.tags
    assert dto1.source_urls is not dto2.source_urls


# --- ActivitySummaryDTO Projection Tests -----------------------------------------------------


def test_activity_summary_from_subset_row() -> None:
    """ActivitySummaryDTO works with only summary projection attributes (no ORM or actor fields)."""
    now = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    summary_data = {
        "id": uuid_pkg.uuid4(),
        "title": "Tọa đàm Hướng nghiệp",
        "summary": "Tóm tắt ngắn gọn",
        "organizer": "CLB Tin học",
        "format": ActivityFormat.ONLINE,
        "campus_code": None,
        "start_at": now,
        "start_has_time": True,
        "end_at": now + timedelta(hours=2),
        "registration_deadline": now - timedelta(days=1),
        "tags": [ActivityTag.CAREER],
        "status": ActivityStatus.PUBLISHED,
    }

    dto = _activity_summary_from_row(summary_data, overall_basis=OverallBasis.EXPLICIT)

    assert isinstance(dto, ActivitySummaryDTO)
    assert dto.id == summary_data["id"]
    assert dto.title == summary_data["title"]
    assert dto.summary == summary_data["summary"]
    assert dto.organizer == summary_data["organizer"]
    assert dto.format == ActivityFormat.ONLINE
    assert dto.tags == [ActivityTag.CAREER]
    assert dto.status == ActivityStatus.PUBLISHED
    assert dto.overall_basis == OverallBasis.EXPLICIT


def test_activity_summary_from_full_orm_row(orm_bundle: Any) -> None:
    """ActivitySummaryDTO projects cleanly from a full ORM Activity instance."""
    act_orm = _make_valid_orm_activity(orm_bundle)
    dto = _activity_summary_from_row(act_orm, overall_basis=None)

    assert isinstance(dto, ActivitySummaryDTO)
    assert dto.id == act_orm.id
    assert dto.title == act_orm.title
    assert dto.status == ActivityStatus.PUBLISHED
    assert dto.overall_basis is None


def test_activity_summary_missing_required_fails(orm_bundle: Any) -> None:
    """Missing required summary attributes (e.g. title) raises error."""
    with pytest.raises(ValidationError) as caught:
        _activity_summary_from_row(
            _make_valid_orm_activity(orm_bundle, title=None), overall_basis=None
        )
    assert any(error["loc"] == ("title",) for error in caught.value.errors())


# --- RevisionDTO Projection Tests ------------------------------------------------------------


def test_revision_dto_from_orm_roundtrip(orm_bundle: Any) -> None:
    """Full roundtrip projection from ORM ActivityRevision to RevisionDTO."""
    act_id = uuid_pkg.uuid4()
    rev_orm = _make_valid_orm_revision(orm_bundle, act_id)

    dto = _revision_dto_from_row(rev_orm)

    assert isinstance(dto, RevisionDTO)
    assert dto.id == rev_orm.id
    assert len(dto.changes) == 1
    assert isinstance(dto.changes[0], FieldChange)
    assert dto.changes[0].field == ActivityField.TITLE
    assert dto.changes[0].old == "Tiêu đề cũ"
    assert dto.changes[0].new == "Tiêu đề mới"
    assert dto.value_source == ValueSource.USER
    assert dto.is_significant is False
    assert dto.drl_relevant is False
    assert dto.change_summary == "Sửa tiêu đề"
    assert dto.reason == RevisionReason.SUBMITTER_EDIT
    assert dto.created_at == rev_orm.created_at

    # Privacy: ORM fields changed_by and source_raw_announcement_id are dropped
    assert "changed_by" not in RevisionDTO.model_fields
    assert "source_raw_announcement_id" not in RevisionDTO.model_fields


def test_revision_dto_rejects_naive_created_at(orm_bundle: Any) -> None:
    """Revision with naive created_at fails UTC awareness check."""
    rev_orm = _make_valid_orm_revision(
        orm_bundle,
        uuid_pkg.uuid4(),
        created_at=datetime(2026, 11, 20, 10, 0, 0),  # naive
    )
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        _revision_dto_from_row(rev_orm)


def test_revision_dto_rejects_non_finite_changes(orm_bundle: Any) -> None:
    """Non-finite float in revision changes raises ValueError."""
    rev_orm = _make_valid_orm_revision(
        orm_bundle,
        uuid_pkg.uuid4(),
        changes=[
            {
                "field": "title",
                "old": 1.0,
                "new": float("nan"),
            }
        ],
    )
    with pytest.raises(ValueError, match="Non-finite float value"):
        _revision_dto_from_row(rev_orm)


def test_revision_dto_mutable_changes_detachment(orm_bundle: Any) -> None:
    """Changes container in RevisionDTO is detached from input."""
    raw_changes = [
        {
            "field": "summary",
            "old": {"points": [1, 2]},
            "new": {"points": [3, 4]},
        }
    ]
    rev_row = {
        "id": uuid_pkg.uuid4(),
        "changes": raw_changes,
        "value_source": "ai",
        "is_significant": False,
        "drl_relevant": False,
        "change_summary": "Tóm tắt thay đổi",
        "reason": "submitter_edit",
        "created_at": datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC),
    }

    dto = _revision_dto_from_row(rev_row)

    # Mutate raw input
    raw_changes[0]["new"]["points"].append(999)  # type: ignore[index]

    # DTO must be unaffected
    assert dto.changes[0].new == {"points": [3, 4]}


# --- Additional Input Container & Direct Session Tests ---------------------------------------


def test_activity_dto_accepts_tuples_for_sessions_and_urls(orm_bundle: Any) -> None:
    """Tuples are valid Sequence inputs for sessions and source_urls."""
    act_orm = _make_valid_orm_activity(orm_bundle)
    s1 = _make_valid_orm_session(orm_bundle, act_orm.id)

    dto = _activity_dto_from_row(
        act_orm,
        sessions=(s1,),
        source_urls=("https://example.com/1", "https://example.com/2"),
        overall_basis=None,
    )
    assert len(dto.sessions) == 1
    assert dto.sessions[0].id == s1.id
    assert dto.source_urls == ["https://example.com/1", "https://example.com/2"]


def test_session_dto_from_row_direct(orm_bundle: Any) -> None:
    """Direct verification of _session_dto_from_row with valid and invalid inputs."""
    act_id = uuid_pkg.uuid4()
    s = _make_valid_orm_session(orm_bundle, act_id, label="Test Session")
    dto = _session_dto_from_row(s)
    assert isinstance(dto, SessionDTO)
    assert dto.id == s.id
    assert dto.label == "Test Session"

    # Missing ID raises AttributeError or ValueError
    with pytest.raises(AttributeError, match="id"):
        _session_dto_from_row({"label": "No ID"})
    invalid = dto.model_dump()
    invalid["id"] = None
    with pytest.raises(ValidationError) as caught:
        _session_dto_from_row(invalid)
    assert any(error["loc"] == ("id",) for error in caught.value.errors())

    # Invalid session object (None or str)
    with pytest.raises(TypeError, match="loaded row or mapping"):
        _session_dto_from_row(None)
    with pytest.raises(TypeError, match="loaded row or mapping"):
        _session_dto_from_row("not_an_object")


@pytest.mark.parametrize("field", ["start_has_time", "year_inferred"])
def test_required_bool_none_is_not_fabricated_as_false(orm_bundle, field):
    row = _make_valid_orm_activity(orm_bundle, start_at=None, **{field: None})
    with pytest.raises(ValidationError) as caught:
        _activity_dto_from_row(row, sessions=[], source_urls=[], overall_basis=None)
    assert any(error["loc"] == (field,) for error in caught.value.errors())


def test_false_string_uses_contract_boolean_validation(orm_bundle):
    row = _make_valid_orm_activity(orm_bundle, start_at=None, start_has_time="false")
    assert _activity_summary_from_row(row, overall_basis=None).start_has_time is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("field_evidence", {"title": None}),
        ("warnings", [{"field": "title", "code": "title_missing", "message_vi": None}]),
    ],
)
def test_invalid_text_is_not_replaced_by_string_none(orm_bundle, field, value):
    row = _make_valid_orm_activity(orm_bundle, **{field: value})
    with pytest.raises(ValidationError) as caught:
        _activity_dto_from_row(row, sessions=[], source_urls=[], overall_basis=None)
    expected = (
        ("field_evidence", "title") if field == "field_evidence" else ("warnings", 0, "message_vi")
    )
    assert any(error["loc"] == expected for error in caught.value.errors())


def test_missing_nullable_summary_attribute_is_not_guessed_none(orm_bundle):
    from app.contracts.activity import ActivitySummaryDTO

    row = _make_valid_orm_activity(orm_bundle)
    payload = {
        name: getattr(row, name)
        for name in ActivitySummaryDTO.model_fields
        if name != "overall_basis"
    }
    del payload["organizer"]
    with pytest.raises(AttributeError, match="organizer"):
        _activity_summary_from_row(payload, overall_basis=None)


@pytest.mark.parametrize("kind", ["summary", "activity", "session", "revision"])
def test_expired_orm_values_fail_without_implicit_sql(orm_bundle, kind):
    from sqlalchemy import event
    from sqlalchemy.orm import Session, make_transient_to_detached

    parent = _make_valid_orm_activity(orm_bundle)
    row = parent
    attribute = "title"
    if kind == "session":
        row = _make_valid_orm_session(orm_bundle, parent.id)
        attribute = "label"
    elif kind == "revision":
        row = _make_valid_orm_revision(orm_bundle, parent.id)
        attribute = "change_summary"
    make_transient_to_detached(row)
    attempts = []

    # Actual SQLAlchemy identity/expiration machinery; no engine, connection or PG.
    with Session() as db:
        db.add(row)
        db.expire(row, [attribute])

        def forbid_sql(state):
            attempts.append(state.is_column_load)
            raise AssertionError("Projection attempted implicit SQL")

        event.listen(db, "do_orm_execute", forbid_sql)
        with pytest.raises(ValueError, match="requires loaded attributes"):
            if kind == "summary":
                _activity_summary_from_row(row, overall_basis=None)
            elif kind == "activity":
                _activity_dto_from_row(row, sessions=[], source_urls=[], overall_basis=None)
            elif kind == "session":
                _activity_dto_from_row(parent, sessions=[row], source_urls=[], overall_basis=None)
            else:
                _revision_dto_from_row(row)
        assert attempts == []


def test_loaded_projection_has_no_file_or_network_io(orm_bundle, monkeypatch):
    import builtins
    import socket
    from pathlib import Path

    row = _make_valid_orm_activity(orm_bundle)

    def forbidden(*args, **kwargs):
        raise AssertionError("Projection attempted file or network IO")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    dto = _activity_dto_from_row(row, sessions=[], source_urls=[], overall_basis=None)
    assert dto.title == row.title
