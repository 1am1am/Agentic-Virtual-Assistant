"""Unit tests for the pure dedup_features adapter (M6).

Verifies DTO-to-DedupFeatures conversion from NormalizedActivity and ActivityDTO,
id handling, session_starts extraction, argument precedence, embedding preservation,
and mutation independence.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.contracts.activity import ActivityDTO, DedupFeatures, SessionDTO
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    OverallBasis,
    ParticipantRole,
    ValueSource,
)
from app.contracts.extraction import (
    EligibilityConstraints,
    NormalizedActivity,
    NormalizedSession,
)
from app.modules.catalog.dedup import dedup_features

# --- Helpers and factories ---------------------------------------------------------------------


def _dt(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    """Convenience helper for UTC timezone-aware datetimes."""
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def make_normalized_activity(**overrides) -> NormalizedActivity:
    """Build a valid NormalizedActivity with synthetic data for testing."""
    base = {
        "title": "Hội thảo Nghiên cứu Khoa học Sinh viên",
        "summary": "Báo cáo đề tài NCKH cấp trường",
        "organizer": "Phòng Khoa học Công nghệ",
        "format": ActivityFormat.OFFLINE,
        "location_text": "Giảng đường 1, Cơ sở Nguyễn Văn Cừ",
        "campus_code": "NVC",
        "online_platform": None,
        "start_at": _dt(2026, 11, 20, 8, 0),
        "start_has_time": True,
        "end_at": _dt(2026, 11, 20, 11, 30),
        "sessions": [],
        "attendance_requirement": AttendanceRequirement.ALL_SESSIONS,
        "registration_url": "https://example.org/nckh-dang-ky",
        "registration_deadline": _dt(2026, 11, 19, 23, 59),
        "eligibility": EligibilityConstraints(),
        "roles_offered": [ParticipantRole.PARTICIPANT],
        "required_evidence": None,
        "tags": [ActivityTag.ACADEMIC_SEMINAR],
        "explicit_drl": [],
        "is_past_event": False,
        "is_cancellation_notice": False,
        "year_inferred": False,
        "confidence_level": ConfidenceLevel.HIGH,
        "missing_fields": [],
        "warnings": [],
        "uncertain_fields": [],
        "needs_user_confirmation": False,
        "field_evidence": {},
    }
    base.update(overrides)
    return NormalizedActivity(**base)


def make_activity_dto(**overrides) -> ActivityDTO:
    """Build a valid ActivityDTO with synthetic data for testing."""
    base = {
        "id": uuid4(),
        "title": "Ngày hội Việc làm Công nghệ Thông tin",
        "summary": "Phỏng vấn tuyển dụng trực tiếp",
        "organizer": "Khoa CNTT",
        "format": ActivityFormat.HYBRID,
        "campus_code": "LINHTRUNG",
        "start_at": _dt(2026, 11, 25, 9, 0),
        "start_has_time": True,
        "end_at": _dt(2026, 11, 25, 16, 0),
        "registration_deadline": None,
        "tags": [ActivityTag.CAREER],
        "status": ActivityStatus.PUBLISHED,
        "overall_basis": OverallBasis.ESTIMATED,
        "location_text": "Nhà điều hành, Cơ sở Linh Trung",
        "online_platform": "MS Teams",
        "sessions": [],
        "attendance_requirement": AttendanceRequirement.ANY_ONE_SESSION,
        "registration_url": None,
        "eligibility": EligibilityConstraints(),
        "roles_offered": [ParticipantRole.PARTICIPANT],
        "required_evidence": None,
        "explicit_drl": [],
        "confidence_level": ConfidenceLevel.HIGH,
        "missing_fields": [],
        "warnings": [],
        "uncertain_fields": [],
        "year_inferred": False,
        "field_evidence": {},
        "field_sources": {ActivityField.TITLE: ValueSource.USER},
        "created_by": uuid4(),
        "confirmed_by": uuid4(),
        "confirmed_at": _dt(2026, 11, 16, 10, 0),
        "canonical_url": "https://example.org/original-canonical",
        "source_urls": ["https://example.org/source1", "https://example.org/source2"],
        "created_at": _dt(2026, 11, 16, 8, 0),
        "updated_at": _dt(2026, 11, 16, 9, 0),
    }
    base.update(overrides)
    return ActivityDTO(**base)


def make_normalized_session(
    start_at: datetime | None,
    label: str | None = None,
    end_at: datetime | None = None,
    location_text: str | None = None,
    campus_code: str | None = None,
) -> NormalizedSession:
    """Build a NormalizedSession helper."""
    return NormalizedSession(
        label=label,
        start_at=start_at,
        start_has_time=start_at is not None,
        end_at=end_at,
        location_text=location_text,
        campus_code=campus_code,
    )


def make_session_dto(
    start_at: datetime | None,
    session_id: UUID | None = None,
    label: str | None = None,
    end_at: datetime | None = None,
    location_text: str | None = None,
    campus_code: str | None = None,
) -> SessionDTO:
    """Build a SessionDTO helper."""
    return SessionDTO(
        id=session_id or uuid4(),
        label=label,
        start_at=start_at,
        start_has_time=start_at is not None,
        end_at=end_at,
        location_text=location_text,
        campus_code=campus_code,
    )


# --- Tests for NormalizedActivity --------------------------------------------------------------


def test_dedup_features_from_normalized_activity_basic():
    """NormalizedActivity copies all fields and sets activity_id to None."""
    t_start = _dt(2026, 11, 20, 8, 0)
    t_end = _dt(2026, 11, 20, 11, 30)
    na = make_normalized_activity(
        title="Hiến máu nhân đạo",
        summary="Đợt 1 năm học 2026-2027",
        organizer="Hội Chữ thập đỏ",
        start_at=t_start,
        end_at=t_end,
        location_text="Sảnh C",
        campus_code="NVC",
        online_platform="Zoom",
    )

    vec = [0.1, 0.2, 0.3]
    result = dedup_features(na, embedding=vec, canonical_url="https://example.org/hien-mau")

    assert isinstance(result, DedupFeatures)
    assert result.activity_id is None
    assert result.title == "Hiến máu nhân đạo"
    assert result.summary == "Đợt 1 năm học 2026-2027"
    assert result.organizer == "Hội Chữ thập đỏ"
    assert result.start_at == t_start
    assert result.end_at == t_end
    assert result.location_text == "Sảnh C"
    assert result.campus_code == "NVC"
    assert result.online_platform == "Zoom"
    assert result.canonical_url == "https://example.org/hien-mau"
    assert result.embedding == [0.1, 0.2, 0.3]
    assert result.session_starts == []


def test_dedup_features_from_normalized_activity_with_none_fields():
    """Optional fields that are None must remain None without fallback/guesses."""
    na = make_normalized_activity(
        title="Thông báo ngắn",
        summary=None,
        organizer=None,
        start_at=None,
        end_at=None,
        location_text=None,
        campus_code=None,
        online_platform=None,
    )

    result = dedup_features(na, embedding=None, canonical_url=None)

    assert result.activity_id is None
    assert result.title == "Thông báo ngắn"
    assert result.summary is None
    assert result.organizer is None
    assert result.start_at is None
    assert result.end_at is None
    assert result.location_text is None
    assert result.campus_code is None
    assert result.online_platform is None
    assert result.canonical_url is None
    assert result.embedding is None
    assert result.session_starts == []


# --- Tests for ActivityDTO ---------------------------------------------------------------------


def test_dedup_features_from_activity_dto_basic():
    """ActivityDTO copies its id to activity_id and copies all standard fields."""
    act_id = uuid4()
    t_start = _dt(2026, 11, 25, 9, 0)
    t_end = _dt(2026, 11, 25, 16, 0)
    dto = make_activity_dto(
        id=act_id,
        title="Seminar Trí tuệ Nhân tạo",
        summary="Mô hình ngôn ngữ lớn và ứng dụng",
        organizer="Khoa CNTT",
        start_at=t_start,
        end_at=t_end,
        location_text="Phòng F.102",
        campus_code="LINHTRUNG",
        online_platform="Google Meet",
    )

    vec = [0.5, -0.5]
    result = dedup_features(dto, embedding=vec, canonical_url="https://example.org/seminar")

    assert isinstance(result, DedupFeatures)
    assert result.activity_id == act_id
    assert result.title == "Seminar Trí tuệ Nhân tạo"
    assert result.summary == "Mô hình ngôn ngữ lớn và ứng dụng"
    assert result.organizer == "Khoa CNTT"
    assert result.start_at == t_start
    assert result.end_at == t_end
    assert result.location_text == "Phòng F.102"
    assert result.campus_code == "LINHTRUNG"
    assert result.online_platform == "Google Meet"
    assert result.canonical_url == "https://example.org/seminar"
    assert result.embedding == [0.5, -0.5]
    assert result.session_starts == []


def test_dedup_features_from_activity_dto_with_none_fields():
    """ActivityDTO with None optional fields preserves None."""
    act_id = uuid4()
    dto = make_activity_dto(
        id=act_id,
        title="Sinh hoạt định kỳ",
        summary=None,
        organizer=None,
        start_at=None,
        end_at=None,
        location_text=None,
        campus_code=None,
        online_platform=None,
    )

    result = dedup_features(dto, embedding=None, canonical_url=None)

    assert result.activity_id == act_id
    assert result.title == "Sinh hoạt định kỳ"
    assert result.summary is None
    assert result.organizer is None
    assert result.start_at is None
    assert result.end_at is None
    assert result.location_text is None
    assert result.campus_code is None
    assert result.online_platform is None
    assert result.canonical_url is None
    assert result.embedding is None
    assert result.session_starts == []


# --- Tests for canonical_url & embedding argument precedence ------------------------------------


def test_canonical_url_explicit_argument_precedence_over_dto_urls():
    """Explicit canonical_url argument is authoritative, never reads ActivityDTO URL fields."""
    dto = make_activity_dto(
        canonical_url="https://internal.example.org/dto-url",
        source_urls=["https://source.example.org/item1", "https://source.example.org/item2"],
    )

    # When explicit canonical_url is None, result must be None even though DTO has URLs.
    result_none = dedup_features(dto, embedding=None, canonical_url=None)
    assert result_none.canonical_url is None

    # When explicit canonical_url is given, it is used regardless of DTO contents.
    result_explicit = dedup_features(
        dto, embedding=None, canonical_url="https://override.example.org/clean"
    )
    assert result_explicit.canonical_url == "https://override.example.org/clean"


def test_embedding_none_vs_empty_list_distinction():
    """Preserves None vs empty list [] distinctly for embedding."""
    na = make_normalized_activity()

    result_none = dedup_features(na, embedding=None, canonical_url=None)
    assert result_none.embedding is None

    result_empty = dedup_features(na, embedding=[], canonical_url=None)
    assert result_empty.embedding == []
    assert result_empty.embedding is not None

    result_vec = dedup_features(na, embedding=[0.0, 1.0], canonical_url=None)
    assert result_vec.embedding == [0.0, 1.0]


# --- Tests for session_starts extraction --------------------------------------------------------


def test_session_starts_from_normalized_sessions_order_and_duplicates():
    """session_starts extracts non-None start_at in source order, retaining duplicates."""
    t1 = _dt(2026, 11, 20, 14, 0)
    t2 = _dt(2026, 11, 20, 9, 0)  # Earlier in time, but 2nd in source
    t3 = _dt(2026, 11, 20, 9, 0)  # Duplicate of t2

    sessions = [
        make_normalized_session(start_at=t1, label="Ca chiều"),
        make_normalized_session(start_at=t2, label="Ca sáng 1"),
        make_normalized_session(start_at=t3, label="Ca sáng 2"),
    ]
    na = make_normalized_activity(sessions=sessions)

    result = dedup_features(na, embedding=None, canonical_url=None)

    # Verify source order is kept (t1 before t2), no sorting, duplicates retained
    assert result.session_starts == [t1, t2, t3]


def test_session_starts_skips_none_starts():
    """Sessions with start_at=None are skipped from session_starts."""
    t1 = _dt(2026, 11, 21, 8, 0)
    t2 = _dt(2026, 11, 21, 13, 0)

    sessions = [
        make_normalized_session(start_at=None, label="Chưa rõ giờ"),
        make_normalized_session(start_at=t1, label="Buổi 1"),
        make_normalized_session(start_at=None, label="Buổi 2 chưa rõ"),
        make_normalized_session(start_at=t2, label="Buổi 3"),
    ]
    na = make_normalized_activity(sessions=sessions)

    result = dedup_features(na, embedding=None, canonical_url=None)
    assert result.session_starts == [t1, t2]


def test_session_starts_all_none_yields_empty_list():
    """If all sessions have start_at=None, session_starts is empty list."""
    sessions = [
        make_normalized_session(start_at=None, label="S1"),
        make_normalized_session(start_at=None, label="S2"),
    ]
    na = make_normalized_activity(sessions=sessions)

    result = dedup_features(na, embedding=None, canonical_url=None)
    assert result.session_starts == []


def test_session_starts_from_dto_sessions():
    """session_starts works equivalently for ActivityDTO sessions."""
    t1 = _dt(2026, 11, 22, 10, 0)
    t2 = _dt(2026, 11, 22, 15, 0)

    sessions = [
        make_session_dto(start_at=t1, label="Session 1"),
        make_session_dto(start_at=None, label="Session 2"),
        make_session_dto(start_at=t2, label="Session 3"),
    ]
    dto = make_activity_dto(sessions=sessions)

    result = dedup_features(dto, embedding=None, canonical_url=None)
    assert result.session_starts == [t1, t2]


# --- Tests for mutation independence & frozen DTO -----------------------------------------------


def test_embedding_mutation_independence():
    """Caller mutating input embedding list after the call does not affect DedupFeatures."""
    input_vec = [0.1, 0.2, 0.3]
    na = make_normalized_activity()

    result = dedup_features(na, embedding=input_vec, canonical_url=None)
    assert result.embedding == [0.1, 0.2, 0.3]

    # Mutate caller's list
    input_vec.append(99.9)
    input_vec[0] = -1.0

    # Result embedding remains untouched
    assert result.embedding == [0.1, 0.2, 0.3]


def test_session_starts_mutation_independence():
    """Mutating result's session_starts list does not affect source sessions or other calls."""
    t1 = _dt(2026, 11, 23, 8, 0)
    sessions = [make_normalized_session(start_at=t1)]
    na = make_normalized_activity(sessions=sessions)

    result1 = dedup_features(na, embedding=None, canonical_url=None)
    assert result1.session_starts == [t1]

    # Mutate the list returned on result1
    t_extra = _dt(2026, 11, 23, 10, 0)
    result1.session_starts.append(t_extra)

    # Calling again yields an independent list with only [t1]
    result2 = dedup_features(na, embedding=None, canonical_url=None)
    assert result2.session_starts == [t1]
    assert len(result2.session_starts) == 1


def test_dedup_features_is_frozen_model():
    """DedupFeatures is a FrozenModel and rejects attribute mutation and extra fields."""
    na = make_normalized_activity()
    result = dedup_features(na, embedding=None, canonical_url=None)

    with pytest.raises(ValidationError):
        result.title = "Trực tiếp sửa tiêu đề"  # type: ignore[misc]

    with pytest.raises(ValidationError):
        DedupFeatures(
            activity_id=None,
            title="Extra field test",
            summary=None,
            organizer=None,
            start_at=None,
            end_at=None,
            session_starts=[],
            location_text=None,
            campus_code=None,
            online_platform=None,
            canonical_url=None,
            embedding=None,
            unexpected_extra_field=123,  # type: ignore[call-arg]
        )


def test_dedup_features_pure_docstring():
    """Function has [pure] docstring tag and clear documentation."""
    assert dedup_features.__doc__ is not None
    assert "[pure]" in dedup_features.__doc__
