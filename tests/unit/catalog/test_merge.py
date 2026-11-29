"""Unit tests for private merge planner sandbox (M6-008).

Tests the 16 content groups under null, fill, equal, same-URL overwrite,
and different-source conflict rules. Validates atomic LOCATION coupling,
atomic START coupling with IO-33 midnight checks, strict SESSIONS comparison,
deterministic ID preservation, B08 ActivityEdit roundtrip & SessionEdit gap,
cancellation notice handling, fail-closed provenance, and Vietnamese display strings.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
import yaml
from pydantic import ValidationError

from app.contracts.activity import ActivityDTO, ActivityEdit, SessionDTO
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    ParticipantRole,
    ValueSource,
)
from app.contracts.extraction import (
    EligibilityConstraints,
    ExplicitDRLClaim,
    NormalizedActivity,
    NormalizedSession,
)
from app.modules.catalog.merge import (
    MissingFieldProvenanceError,
    _format_conflict_display,
    _merge_plan_sandbox,
)
from app.modules.catalog.summary import (
    BlankFieldLabelError,
    MissingFieldLabelError,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
VOCAB_PATH = REPO_ROOT / "data" / "vocab" / "activity_fields.yaml"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


@pytest.mark.parametrize(
    ("start_at", "has_time", "expected"),
    [
        ("2026-12-11T17:00:00+00:00", False, "12/12/2026 (cả ngày)"),
        ("2026-12-11T18:30:00+00:00", True, "01:30 12/12/2026"),
        (None, False, "Chưa có"),
    ],
    ids=["date-only", "timed-next-day-in-vietnam", "missing"],
)
def test_start_conflict_display_with_ascii_strftime(
    monkeypatch: pytest.MonkeyPatch, start_at: str | None, has_time: bool, expected: str
) -> None:
    class AsciiOnlyDateTime(datetime):
        def strftime(self, format: str) -> str:
            # Reproduce the encoding restriction reported for the Windows locale.
            format.encode("ascii")
            return super().strftime(format)

    monkeypatch.setattr("app.modules.catalog.merge.datetime", AsciiOnlyDateTime)
    payload = {"start_at": start_at, "start_has_time": has_time}

    assert (
        _format_conflict_display(ActivityField.START, payload, {ActivityField.START: "Bắt đầu"})
        == expected
    )


@pytest.fixture(scope="module")
def authoritative_field_labels() -> dict[ActivityField, str]:
    """Load authoritative ActivityField Vietnamese labels directly from data/vocab/activity_fields.yaml."""
    assert VOCAB_PATH.exists(), f"activity_fields.yaml not found at {VOCAB_PATH}"
    with open(VOCAB_PATH, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    assert isinstance(raw, dict)
    labels = {ActivityField(k): str(v) for k, v in raw.items()}
    assert len(labels) == 17
    return labels


# --- DTO Factory Helpers ----------------------------------------------------------------------


def _create_existing_dto(
    *,
    activity_id: UUID | None = None,
    title: str = "Hoạt động tình nguyện Tiếp sức mùa thi",
    summary: str | None = "Hỗ trợ thí sinh tại các điểm thi tốt nghiệp",
    organizer: str | None = "Đoàn trường ĐH KHTN",
    format: ActivityFormat | None = ActivityFormat.OFFLINE,
    location_text: str | None = "Hội trường B",
    campus_code: str | None = "NVC",
    online_platform: str | None = None,
    start_at: datetime | None = datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
    start_has_time: bool = True,
    end_at: datetime | None = datetime(2026, 11, 20, 11, 30, tzinfo=UTC),
    sessions: list[SessionDTO] | None = None,
    attendance_requirement: AttendanceRequirement = AttendanceRequirement.ALL_SESSIONS,
    registration_url: str | None = "https://example.com/register",
    registration_deadline: datetime | None = datetime(2026, 11, 19, 17, 0, tzinfo=UTC),
    eligibility: EligibilityConstraints | None = None,
    roles_offered: list[ParticipantRole] | None = None,
    required_evidence: str | None = "Giấy chứng nhận tham gia",
    tags: list[ActivityTag] | None = None,
    explicit_drl: list[ExplicitDRLClaim] | None = None,
    field_sources: dict[ActivityField, ValueSource] | None = None,
    is_cancellation_notice: bool = False,
) -> ActivityDTO:
    now_utc = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
    if field_sources is None:
        field_sources = {field: ValueSource.USER for field in ActivityField}

    return ActivityDTO(
        id=activity_id or uuid4(),
        title=title,
        summary=summary,
        organizer=organizer,
        format=format,
        location_text=location_text,
        campus_code=campus_code,
        online_platform=online_platform,
        start_at=start_at,
        start_has_time=start_has_time,
        end_at=end_at,
        sessions=sessions if sessions is not None else [],
        attendance_requirement=attendance_requirement,
        registration_url=registration_url,
        registration_deadline=registration_deadline,
        eligibility=eligibility or EligibilityConstraints(open_to_all_students=True),
        roles_offered=roles_offered if roles_offered is not None else [ParticipantRole.VOLUNTEER],
        required_evidence=required_evidence,
        tags=tags if tags is not None else [ActivityTag.COMMUNITY_SERVICE],
        explicit_drl=explicit_drl or [],
        status=ActivityStatus.PUBLISHED,
        overall_basis=None,
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        year_inferred=False,
        field_evidence={},
        field_sources=field_sources,
        created_by=uuid4(),
        confirmed_by=uuid4(),
        confirmed_at=now_utc,
        canonical_url="https://example.com/act/1",
        source_urls=["https://example.com/act/1"],
        created_at=now_utc,
        updated_at=now_utc,
    )


def _create_normalized_activity(
    *,
    title: str = "Hoạt động tình nguyện Tiếp sức mùa thi",
    summary: str | None = "Hỗ trợ thí sinh tại các điểm thi tốt nghiệp",
    organizer: str | None = "Đoàn trường ĐH KHTN",
    format: ActivityFormat | None = ActivityFormat.OFFLINE,
    location_text: str | None = "Hội trường B",
    campus_code: str | None = "NVC",
    online_platform: str | None = None,
    start_at: datetime | None = datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
    start_has_time: bool = True,
    end_at: datetime | None = datetime(2026, 11, 20, 11, 30, tzinfo=UTC),
    sessions: list[NormalizedSession] | None = None,
    attendance_requirement: AttendanceRequirement = AttendanceRequirement.ALL_SESSIONS,
    registration_url: str | None = "https://example.com/register",
    registration_deadline: datetime | None = datetime(2026, 11, 19, 17, 0, tzinfo=UTC),
    eligibility: EligibilityConstraints | None = None,
    roles_offered: list[ParticipantRole] | None = None,
    required_evidence: str | None = "Giấy chứng nhận tham gia",
    tags: list[ActivityTag] | None = None,
    explicit_drl: list[ExplicitDRLClaim] | None = None,
    is_cancellation_notice: bool = False,
) -> NormalizedActivity:
    return NormalizedActivity(
        title=title,
        summary=summary,
        organizer=organizer,
        format=format,
        location_text=location_text,
        campus_code=campus_code,
        online_platform=online_platform,
        start_at=start_at,
        start_has_time=start_has_time,
        end_at=end_at,
        sessions=sessions if sessions is not None else [],
        attendance_requirement=attendance_requirement,
        registration_url=registration_url,
        registration_deadline=registration_deadline,
        eligibility=eligibility or EligibilityConstraints(open_to_all_students=True),
        roles_offered=roles_offered if roles_offered is not None else [ParticipantRole.VOLUNTEER],
        required_evidence=required_evidence,
        tags=tags if tags is not None else [ActivityTag.COMMUNITY_SERVICE],
        explicit_drl=explicit_drl or [],
        is_past_event=False,
        is_cancellation_notice=is_cancellation_notice,
        year_inferred=False,
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        needs_user_confirmation=False,
        field_evidence={},
    )


# --- Tests for Truth Table & Baseline Rules ----------------------------------------------------


def test_exact_equal_noop(authoritative_field_labels: dict[ActivityField, str]) -> None:
    """When new and existing have identical values across all 16 groups, plan is a no-op."""
    existing = _create_existing_dto()
    new = _create_normalized_activity()

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert plan.apply == {}
    assert plan.conflicts == []
    assert not plan.cancellation_conflict
    assert plan.consumer_gaps == ()


def test_new_null_keeps_existing_no_apply(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """When new has None for nullable fields, existing values are preserved with no apply and no conflict."""
    existing = _create_existing_dto(
        summary="Existing summary",
        organizer="Existing organizer",
        online_platform="Zoom",
    )
    new = _create_normalized_activity(
        summary=None,
        organizer=None,
        online_platform=None,
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert plan.apply == {}
    assert plan.conflicts == []


def test_existing_null_new_value_fills_without_conflict(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """When existing has None and new has a non-null value, it fills into apply without conflict."""
    existing = _create_existing_dto(
        summary=None,
        organizer=None,
        required_evidence=None,
    )
    new = _create_normalized_activity(
        summary="Newly discovered summary",
        organizer="Ban cán sự lớp",
        required_evidence="Ảnh chụp check-in",
    )

    # Under different source, fills should still apply cleanly!
    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert plan.conflicts == []
    assert plan.apply["summary"] == "Newly discovered summary"
    assert plan.apply["organizer"] == "Ban cán sự lớp"
    assert plan.apply["required_evidence"] == "Ảnh chụp check-in"


def test_same_url_overwrites_even_user_sourced(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Under same_url=True, differing values overwrite existing even if existing was user-sourced."""
    field_sources = {field: ValueSource.USER for field in ActivityField}
    existing = _create_existing_dto(
        title="Tiêu đề cũ do người dùng nhập",
        organizer="Đơn vị A",
        format=ActivityFormat.OFFLINE,
        field_sources=field_sources,
    )
    new = _create_normalized_activity(
        title="Tiêu đề mới cập nhật từ cùng URL",
        organizer="Đơn vị B",
        format=ActivityFormat.HYBRID,
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=True, field_labels=authoritative_field_labels
    )
    assert plan.conflicts == []
    assert plan.apply["title"] == "Tiêu đề mới cập nhật từ cùng URL"
    assert plan.apply["organizer"] == "Đơn vị B"
    assert plan.apply["format"] == "hybrid"


def test_different_source_creates_conflict_and_preserves_provenance(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Under same_url=False, differing non-null values conflict and keep existing with provenance."""
    field_sources = {
        ActivityField.TITLE: ValueSource.USER,
        ActivityField.ORGANIZER: ValueSource.AI,
    }
    existing = _create_existing_dto(
        title="Tiêu đề chính thức",
        organizer="Đoàn trường",
        field_sources=field_sources,
    )
    new = _create_normalized_activity(
        title="Tiêu đề trích xuất khác",
        organizer="Hội sinh viên",
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert plan.apply == {}
    assert len(plan.conflicts) == 2

    title_conflict = next(c for c in plan.conflicts if c.field == ActivityField.TITLE)
    assert title_conflict.existing == {"title": "Tiêu đề chính thức"}
    assert title_conflict.new == {"title": "Tiêu đề trích xuất khác"}
    assert title_conflict.existing_source == ValueSource.USER
    assert title_conflict.existing_display_vi == "Tiêu đề chính thức"
    assert title_conflict.new_display_vi == "Tiêu đề trích xuất khác"

    org_conflict = next(c for c in plan.conflicts if c.field == ActivityField.ORGANIZER)
    assert org_conflict.existing == {"organizer": "Đoàn trường"}
    assert org_conflict.new == {"organizer": "Hội sinh viên"}
    assert org_conflict.existing_source == ValueSource.AI


# --- Tests for Literal Baseline / Empty Collections (B09 Not Adopted) -------------------------


def test_empty_list_is_not_null_or_fill_empty(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Empty list [] is a concrete value, not treated as null or fill_empty."""
    existing = _create_existing_dto(tags=[ActivityTag.ACADEMIC_SEMINAR])
    new_empty = _create_normalized_activity(tags=[])

    # same_url overwrites to []
    plan_same = _merge_plan_sandbox(
        existing, new_empty, same_url=True, field_labels=authoritative_field_labels
    )
    assert plan_same.apply["tags"] == []

    # different source conflicts because [] != [ACADEMIC_SEMINAR] and [] is not None!
    plan_diff = _merge_plan_sandbox(
        existing, new_empty, same_url=False, field_labels=authoritative_field_labels
    )
    assert len(plan_diff.conflicts) == 1
    assert plan_diff.conflicts[0].field == ActivityField.TAGS
    assert plan_diff.conflicts[0].existing == {"tags": ["academic_seminar"]}
    assert plan_diff.conflicts[0].new == {"tags": []}


def test_empty_string_is_not_null(authoritative_field_labels: dict[ActivityField, str]) -> None:
    """Empty string '' is not None: differing from non-empty string under different source conflicts."""
    existing = _create_existing_dto(summary="")
    new = _create_normalized_activity(summary="Mô tả mới")

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert len(plan.conflicts) == 1
    assert plan.conflicts[0].field == ActivityField.SUMMARY
    assert plan.conflicts[0].existing == {"summary": ""}
    assert plan.conflicts[0].new == {"summary": "Mô tả mới"}


# --- Tests for LOCATION Atomic Coupling (Claude Risk Case 1) ----------------------------------


def test_location_claude_case_1_same_url_applies_campus_only(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Claude Case 1: old(Room A, NVC, None), new(None, LT, None).

    Under same_url, keeps Room A and applies campus_code='LT' only.
    """
    existing = _create_existing_dto(
        location_text="Room A",
        campus_code="NVC",
        online_platform=None,
    )
    new = _create_normalized_activity(
        location_text=None,
        campus_code="LT",
        online_platform=None,
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=True, field_labels=authoritative_field_labels
    )
    assert plan.conflicts == []
    assert plan.apply == {"campus_code": "LT"}
    assert "location_text" not in plan.apply  # Preserved old Room A, not cleared!


def test_location_claude_case_1_different_source_conflicts_whole_group(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Claude Case 1: old(Room A, NVC, None), new(None, LT, None).

    Under different source, campus conflict causes the whole LOCATION group to conflict.
    Only changed columns are in the delta. Room A is kept.
    """
    existing = _create_existing_dto(
        location_text="Room A",
        campus_code="NVC",
        online_platform=None,
    )
    new = _create_normalized_activity(
        location_text=None,
        campus_code="LT",
        online_platform=None,
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert plan.apply == {}
    assert len(plan.conflicts) == 1
    conflict = plan.conflicts[0]
    assert conflict.field == ActivityField.LOCATION
    assert conflict.existing == {"campus_code": "NVC"}
    assert conflict.new == {"campus_code": "LT"}
    assert "Cơ sở: NVC" in conflict.existing_display_vi
    assert "Cơ sở: LT" in conflict.new_display_vi


def test_location_atomic_mixed_fill_and_conflict_blocks_all(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """When LOCATION has both a fill and a conflict under different source, apply NONE of that group.

    Conflict delta includes ALL changed columns (both conflicting changes and deferred fills).
    """
    existing = _create_existing_dto(
        location_text=None,  # fill candidate
        campus_code="NVC",  # conflicting candidate
        online_platform=None,
    )
    new = _create_normalized_activity(
        location_text="Room B",
        campus_code="LT",
        online_platform=None,
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    # Deferred fill must NOT be applied into apply!
    assert "location_text" not in plan.apply
    assert "campus_code" not in plan.apply
    assert len(plan.conflicts) == 1

    conflict = plan.conflicts[0]
    assert conflict.field == ActivityField.LOCATION
    # Both changed columns included with matching keys:
    assert conflict.existing == {"location_text": None, "campus_code": "NVC"}
    assert conflict.new == {"location_text": "Room B", "campus_code": "LT"}


def test_location_pure_fills_apply_safely(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """When all changed columns in LOCATION are fills from None, they apply without conflict."""
    existing = _create_existing_dto(
        location_text=None,
        campus_code="NVC",
        online_platform=None,
    )
    new = _create_normalized_activity(
        location_text="Room B",
        campus_code="NVC",
        online_platform="Zoom",
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert plan.conflicts == []
    assert plan.apply == {"location_text": "Room B", "online_platform": "Zoom"}


# --- Tests for START Atomic Coupling & IO-33 (Claude Risk Case 2) -----------------------------


def test_start_claude_case_2_new_start_none_keeps_both_old(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Claude Case 2: old(known 09:00 UTC, True), new(None, False).

    Coupled rule: if new.start_at is None, keep BOTH old columns regardless of new bool.
    """
    existing = _create_existing_dto(
        start_at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
        start_has_time=True,
    )
    new = _create_normalized_activity(
        start_at=None,
        start_has_time=False,
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert "start_at" not in plan.apply
    assert "start_has_time" not in plan.apply
    assert not any(c.field == ActivityField.START for c in plan.conflicts)


def test_start_coupled_both_keys_in_conflict(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """When START differs, conflict delta includes BOTH start_at and start_has_time atomically."""
    dt_old = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    dt_new = datetime(2026, 11, 21, 14, 0, tzinfo=UTC)
    existing = _create_existing_dto(start_at=dt_old, start_has_time=True)
    new = _create_normalized_activity(start_at=dt_new, start_has_time=True)

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    start_conflicts = [c for c in plan.conflicts if c.field == ActivityField.START]
    assert len(start_conflicts) == 1
    conflict = start_conflicts[0]
    assert conflict.existing == {"start_at": dt_old.isoformat(), "start_has_time": True}
    assert conflict.new == {"start_at": dt_new.isoformat(), "start_has_time": True}


def test_start_date_only_io33_midnight_validation(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """IO-33 requires date-only (start_has_time=False) to be 00:00 Vietnam local (17:00 UTC previous day)."""
    # 2026-11-20 00:00:00 in Asia/Ho_Chi_Minh is 2026-11-19 17:00:00 UTC
    dt_valid = datetime(2026, 11, 19, 17, 0, 0, tzinfo=UTC)
    existing = _create_existing_dto(start_at=None, start_has_time=False)
    new_valid = _create_normalized_activity(start_at=dt_valid, start_has_time=False)

    plan = _merge_plan_sandbox(
        existing, new_valid, same_url=False, field_labels=authoritative_field_labels
    )
    assert plan.apply["start_at"] == dt_valid.isoformat()
    assert plan.apply["start_has_time"] is False

    # Non-midnight Vietnam time with start_has_time=False must be rejected!
    dt_invalid = datetime(2026, 11, 20, 9, 0, 0, tzinfo=UTC)  # 16:00 Vietnam time
    new_invalid = _create_normalized_activity(start_at=dt_invalid, start_has_time=False)
    with pytest.raises(ValueError, match="start_has_time=False requires 00:00 Vietnam local time"):
        _merge_plan_sandbox(
            existing, new_invalid, same_url=False, field_labels=authoritative_field_labels
        )


def test_start_naive_datetime_rejected(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Naive datetime without timezone must be rejected."""
    dt_naive = datetime(2026, 11, 20, 9, 0)
    existing = _create_existing_dto(start_at=None, start_has_time=True)
    new_naive = _create_normalized_activity(start_at=dt_naive, start_has_time=True)
    with pytest.raises(ValueError, match="timezone-aware"):
        _merge_plan_sandbox(
            existing, new_naive, same_url=False, field_labels=authoritative_field_labels
        )


# --- Tests for SESSIONS Identity & Matching (Claude Risk Case 3) ------------------------------


def test_sessions_identical_content_is_noop_and_preserves_ids(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Claude Case 3: Identical session content in identical order is a no-op."""
    s1_id = uuid4()
    s2_id = uuid4()
    dt1 = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    dt2 = datetime(2026, 11, 21, 8, 0, tzinfo=UTC)

    existing_sessions = [
        SessionDTO(
            id=s1_id,
            label="Buổi 1",
            start_at=dt1,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
        SessionDTO(
            id=s2_id,
            label="Buổi 2",
            start_at=dt2,
            start_has_time=True,
            end_at=None,
            location_text="B.23",
            campus_code="NVC",
        ),
    ]
    new_sessions = [
        NormalizedSession(
            label="Buổi 1",
            start_at=dt1,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
        NormalizedSession(
            label="Buổi 2",
            start_at=dt2,
            start_has_time=True,
            end_at=None,
            location_text="B.23",
            campus_code="NVC",
        ),
    ]

    existing = _create_existing_dto(sessions=existing_sessions)
    new = _create_normalized_activity(sessions=new_sessions)

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert "sessions" not in plan.apply
    assert not any(c.field == ActivityField.SESSIONS for c in plan.conflicts)
    assert plan.consumer_gaps == ()


def test_sessions_reorder_preserves_ids_by_content_match(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Reordering sessions is a change: proposed list preserves IDs matching content in new order."""
    s1_id = uuid4()
    s2_id = uuid4()
    dt1 = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    dt2 = datetime(2026, 11, 21, 8, 0, tzinfo=UTC)

    existing_sessions = [
        SessionDTO(
            id=s1_id,
            label="Buổi 1",
            start_at=dt1,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
        SessionDTO(
            id=s2_id,
            label="Buổi 2",
            start_at=dt2,
            start_has_time=True,
            end_at=None,
            location_text="B.23",
            campus_code="NVC",
        ),
    ]
    # Reordered: Buổi 2 then Buổi 1
    new_sessions = [
        NormalizedSession(
            label="Buổi 2",
            start_at=dt2,
            start_has_time=True,
            end_at=None,
            location_text="B.23",
            campus_code="NVC",
        ),
        NormalizedSession(
            label="Buổi 1",
            start_at=dt1,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
    ]

    existing = _create_existing_dto(sessions=existing_sessions)
    new = _create_normalized_activity(sessions=new_sessions)

    plan = _merge_plan_sandbox(
        existing, new, same_url=True, field_labels=authoritative_field_labels
    )
    proposed = plan.apply["sessions"]
    assert isinstance(proposed, list)
    assert len(proposed) == 2
    # First proposed session matches Buổi 2, so it must carry s2_id
    assert proposed[0]["id"] == str(s2_id)
    assert proposed[0]["label"] == "Buổi 2"
    # Second proposed session matches Buổi 1, so it must carry s1_id
    assert proposed[1]["id"] == str(s1_id)
    assert proposed[1]["label"] == "Buổi 1"


def test_sessions_add_and_remove_id_preservation(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """When adding/removing sessions, existing matches keep their IDs, new unmatched gets id=None."""
    s1_id = uuid4()
    s2_id = uuid4()
    dt1 = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    dt2 = datetime(2026, 11, 21, 8, 0, tzinfo=UTC)
    dt3 = datetime(2026, 11, 22, 8, 0, tzinfo=UTC)

    existing_sessions = [
        SessionDTO(
            id=s1_id,
            label="Buổi 1",
            start_at=dt1,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
        SessionDTO(
            id=s2_id,
            label="Buổi 2",
            start_at=dt2,
            start_has_time=True,
            end_at=None,
            location_text="B.23",
            campus_code="NVC",
        ),
    ]
    # Keep Buổi 1, drop Buổi 2, add new Buổi 3
    new_sessions = [
        NormalizedSession(
            label="Buổi 1",
            start_at=dt1,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
        NormalizedSession(
            label="Buổi 3",
            start_at=dt3,
            start_has_time=True,
            end_at=None,
            location_text="B.24",
            campus_code="NVC",
        ),
    ]

    existing = _create_existing_dto(sessions=existing_sessions)
    new = _create_normalized_activity(sessions=new_sessions)

    plan = _merge_plan_sandbox(
        existing, new, same_url=True, field_labels=authoritative_field_labels
    )
    proposed = plan.apply["sessions"]
    assert isinstance(proposed, list)
    assert len(proposed) == 2
    assert proposed[0]["id"] == str(s1_id)
    assert proposed[1]["id"] is None  # Unmatched new session gets id=None, not random UUID!


def test_sessions_duplicate_deterministic_matching(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Duplicate session contents match in first-unused old order deterministically."""
    s1_id = uuid4()
    s2_id = uuid4()
    dt = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)

    # Two identical sessions with different IDs in existing
    existing_sessions = [
        SessionDTO(
            id=s1_id,
            label="Buổi chung",
            start_at=dt,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
        SessionDTO(
            id=s2_id,
            label="Buổi chung",
            start_at=dt,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
    ]
    # New has three identical sessions
    new_sessions = [
        NormalizedSession(
            label="Buổi chung",
            start_at=dt,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
        NormalizedSession(
            label="Buổi chung",
            start_at=dt,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
        NormalizedSession(
            label="Buổi chung",
            start_at=dt,
            start_has_time=True,
            end_at=None,
            location_text="B.22",
            campus_code="NVC",
        ),
    ]

    existing = _create_existing_dto(sessions=existing_sessions)
    new = _create_normalized_activity(sessions=new_sessions)

    plan = _merge_plan_sandbox(
        existing, new, same_url=True, field_labels=authoritative_field_labels
    )
    proposed = plan.apply["sessions"]
    assert isinstance(proposed, list)
    assert len(proposed) == 3
    assert proposed[0]["id"] == str(s1_id)
    assert proposed[1]["id"] == str(s2_id)
    assert proposed[2]["id"] is None


# --- Tests for B08 ActivityEdit Roundtrip & SessionEdit Gap -------------------------------------


def test_b08_representable_conflicts_roundtrip_activity_edit(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Scalar, LOCATION, and START conflict payloads pass ActivityEdit.model_validate proving model_fields_set."""
    existing = _create_existing_dto(
        title="Title Old",
        summary="Summary Old",
        organizer="Org Old",
        location_text="Room A",
        campus_code="NVC",
        online_platform=None,
        start_at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
        start_has_time=True,
    )
    new = _create_normalized_activity(
        title="Title New",
        summary="Summary New",
        organizer="Org New",
        location_text="Room B",
        campus_code="LT",
        online_platform="Zoom",
        start_at=datetime(2026, 11, 21, 10, 0, tzinfo=UTC),
        start_has_time=True,
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    for conflict in plan.conflicts:
        # Validate that conflict.existing and conflict.new pass ActivityEdit validation:
        edit_existing = ActivityEdit.model_validate(conflict.existing)
        edit_new = ActivityEdit.model_validate(conflict.new)
        # model_fields_set must strictly match the keys of the conflict delta:
        assert isinstance(conflict.existing, dict)
        assert isinstance(conflict.new, dict)
        assert edit_existing.model_fields_set == set(conflict.existing.keys())
        assert edit_new.model_fields_set == set(conflict.new.keys())


def test_b08_session_edit_campus_code_gap_recorded_and_rejected() -> None:
    """SessionEdit lacks campus_code: verify actual ValidationError and consumer_gaps recording."""
    sessions_payload = [
        {
            "id": str(uuid4()),
            "label": "Buổi 1",
            "start_at": "2026-11-20T09:00:00Z",
            "start_has_time": True,
            "end_at": None,
            "location_text": "Room B",
            "campus_code": "NVC",  # Extra field forbidden by SessionEdit
        }
    ]

    # Explicitly verify that ActivityEdit.model_validate rejects this:
    with pytest.raises(ValidationError) as exc_info:
        ActivityEdit.model_validate({"sessions": sessions_payload})
    assert "extra_forbidden" in str(exc_info.value)

    # Verify that _merge_plan_sandbox faithfully preserves campus_code and records the gap:
    existing = _create_existing_dto()
    new = _create_normalized_activity(
        sessions=[
            NormalizedSession(
                label="Buổi 1",
                start_at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
                start_has_time=True,
                end_at=None,
                location_text="Room B",
                campus_code="NVC",
            )
        ]
    )

    labels = {field: "Nhãn" for field in ActivityField}
    plan = _merge_plan_sandbox(existing, new, same_url=True, field_labels=labels)
    assert any("SessionEdit lacks campus_code" in gap for gap in plan.consumer_gaps)
    # The faithful data has campus_code intact:
    assert plan.apply["sessions"][0]["campus_code"] == "NVC"  # type: ignore[index]


# --- Tests for Cancellation Notice -------------------------------------------------------------


def test_cancellation_notice_different_source_sets_cancellation_conflict(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Different source cancellation notice sets cancellation_conflict=True without STATUS in apply/conflicts."""
    existing = _create_existing_dto()
    new = _create_normalized_activity(is_cancellation_notice=True)

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )
    assert plan.cancellation_conflict is True
    assert "status" not in plan.apply
    assert not any(c.field == ActivityField.STATUS for c in plan.conflicts)
    assert any("caller must use set_cancelled" in gap for gap in plan.consumer_gaps)


def test_cancellation_notice_same_url_does_not_set_cancellation_conflict(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Same URL cancellation notice sets cancellation_conflict=False without STATUS in apply/conflicts."""
    existing = _create_existing_dto()
    new = _create_normalized_activity(is_cancellation_notice=True)

    plan = _merge_plan_sandbox(
        existing, new, same_url=True, field_labels=authoritative_field_labels
    )
    assert plan.cancellation_conflict is False
    assert "status" not in plan.apply
    assert not any(c.field == ActivityField.STATUS for c in plan.conflicts)


# --- Tests for Provenance Missing Fail-Closed --------------------------------------------------


def test_provenance_missing_fail_closed(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """When existing.field_sources lacks provenance for a conflicting field, fail closed."""
    # Omit TITLE from field_sources
    field_sources = {
        field: ValueSource.AI for field in ActivityField if field != ActivityField.TITLE
    }
    existing = _create_existing_dto(title="Tiêu đề cũ", field_sources=field_sources)
    new = _create_normalized_activity(title="Tiêu đề mới")

    with pytest.raises(MissingFieldProvenanceError, match="Provenance missing.*title"):
        _merge_plan_sandbox(existing, new, same_url=False, field_labels=authoritative_field_labels)


# --- Tests for Vietnamese Display Strings -----------------------------------------------------


def test_display_strings_no_internal_column_names_or_uuids(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Conflict display strings must contain meaningful Vietnamese context and no internal column names or UUIDs."""
    s_id = uuid4()
    existing = _create_existing_dto(
        location_text="Phòng 101",
        campus_code="NVC",
        online_platform=None,
        sessions=[
            SessionDTO(
                id=s_id,
                label="Buổi khai mạc",
                start_at=datetime(2026, 11, 20, 8, 30, tzinfo=UTC),
                start_has_time=True,
                end_at=None,
                location_text="Giảng đường 1",
                campus_code="NVC",
            )
        ],
    )
    new = _create_normalized_activity(
        location_text="Phòng 202",
        campus_code="LT",
        online_platform="Google Meet",
        sessions=[],
    )

    plan = _merge_plan_sandbox(
        existing, new, same_url=False, field_labels=authoritative_field_labels
    )

    for conflict in plan.conflicts:
        assert isinstance(conflict.existing_display_vi, str)
        assert isinstance(conflict.new_display_vi, str)
        # Verify no internal column names in display strings:
        for bad_col in (
            "location_text",
            "campus_code",
            "online_platform",
            "start_at",
            "start_has_time",
            "attendance_requirement",
        ):
            assert bad_col not in conflict.existing_display_vi
            assert bad_col not in conflict.new_display_vi
        # Verify no raw session UUID in display strings:
        assert str(s_id) not in conflict.existing_display_vi


def test_missing_or_blank_field_label_raises(
    authoritative_field_labels: dict[ActivityField, str],
) -> None:
    """Missing or blank field label for a conflicting field raises an error."""
    existing = _create_existing_dto(title="Old Title")
    new = _create_normalized_activity(title="New Title")

    # Missing label:
    incomplete_labels = {
        k: v for k, v in authoritative_field_labels.items() if k != ActivityField.TITLE
    }
    with pytest.raises(MissingFieldLabelError):
        _merge_plan_sandbox(existing, new, same_url=False, field_labels=incomplete_labels)

    # Blank label:
    blank_labels = dict(authoritative_field_labels)
    blank_labels[ActivityField.TITLE] = "   "
    with pytest.raises(BlankFieldLabelError):
        _merge_plan_sandbox(existing, new, same_url=False, field_labels=blank_labels)


# --- Tests for Non-Finite Float Rejection ------------------------------------------------------


def test_non_finite_float_rejected(authoritative_field_labels: dict[ActivityField, str]) -> None:
    """NaN or Inf float in claims is rejected with ValueError."""
    existing = _create_existing_dto()
    new = _create_normalized_activity(
        explicit_drl=[
            ExplicitDRLClaim(
                category_text="Điều 3",
                points_text="NaN đ",
                points_min=float("nan"),
                points_max=5.0,
                applies_to_role=None,
                combination_hint=None,
                excerpt="Tham gia",
            )
        ]
    )

    with pytest.raises(ValueError, match="Non-finite float value"):
        _merge_plan_sandbox(existing, new, same_url=True, field_labels=authoritative_field_labels)


@pytest.mark.parametrize("field", ["end_at", "registration_deadline", "start_at"])
@pytest.mark.parametrize("new_null", [False, True])
def test_invalid_existing_timestamp_cannot_hide_in_equal_or_keep_branch(
    authoritative_field_labels, field, new_null
):
    invalid = datetime(2026, 11, 20, 9, 0)
    old = _create_existing_dto(**{field: invalid})
    incoming = _create_normalized_activity(**{field: None if new_null else invalid})
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        _merge_plan_sandbox(old, incoming, False, field_labels=authoritative_field_labels)


def test_invalid_old_session_cannot_hide_when_refetch_replaces_it(authoritative_field_labels):
    session = SessionDTO(
        id=uuid4(),
        label="Buổi cũ",
        start_at=None,
        start_has_time=False,
        end_at=datetime(2026, 11, 20, 9, 0),
        location_text=None,
        campus_code=None,
    )
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        _merge_plan_sandbox(
            _create_existing_dto(sessions=[session]),
            _create_normalized_activity(sessions=[]),
            True,
            field_labels=authoritative_field_labels,
        )


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_old_nested_content_rejected_before_refetch_overwrite(
    authoritative_field_labels, bad_value
):
    claim = ExplicitDRLClaim(
        category_text=None,
        points_text="Chưa rõ",
        points_min=None,
        points_max=bad_value,
        applies_to_role=None,
        combination_hint=None,
        excerpt="Thông báo",
    )
    with pytest.raises(ValueError, match="Non-finite"):
        _merge_plan_sandbox(
            _create_existing_dto(explicit_drl=[claim]),
            _create_normalized_activity(explicit_drl=[]),
            True,
            field_labels=authoritative_field_labels,
        )


@pytest.mark.parametrize("unmapped", [[], ["Khoa theo nguyên văn thông báo"]])
def test_unknown_eligibility_never_claims_unrestricted(authoritative_field_labels, unmapped):
    incoming = _create_normalized_activity(
        eligibility=EligibilityConstraints(open_to_all_students=None, unmapped_faculties=unmapped)
    )
    plan = _merge_plan_sandbox(
        _create_existing_dto(), incoming, False, field_labels=authoritative_field_labels
    )
    conflict = next(c for c in plan.conflicts if c.field == ActivityField.ELIGIBILITY)
    assert "Không giới hạn" not in conflict.new_display_vi
    assert "Tất cả sinh viên" not in conflict.new_display_vi
    if unmapped:
        assert unmapped[0] in conflict.new_display_vi
    else:
        assert conflict.new_display_vi == "Chưa rõ điều kiện tham gia"


@pytest.mark.parametrize("bad_flag", ["false", 1, None])
def test_same_url_requires_real_boolean(authoritative_field_labels, bad_flag):
    with pytest.raises(TypeError, match="same_url must be bool"):
        _merge_plan_sandbox(
            _create_existing_dto(),
            _create_normalized_activity(title="Đổi tên"),
            bad_flag,
            field_labels=authoritative_field_labels,
        )


def test_merge_is_pure_fresh_and_displays_escape_with_jinja(
    authoritative_field_labels, monkeypatch
):
    import builtins
    import socket

    from jinja2 import Environment

    old = _create_existing_dto()
    incoming = _create_normalized_activity(title='<img src=x onerror="alert(1)">', tags=[])
    old_snapshot = old.model_dump(mode="json")
    new_snapshot = incoming.model_dump(mode="json")

    def forbidden(*args, **kwargs):
        raise AssertionError("Merge planner attempted IO")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    first = _merge_plan_sandbox(old, incoming, False, field_labels=authoritative_field_labels)
    title = next(c for c in first.conflicts if c.field == ActivityField.TITLE)
    assert type(title.new_display_vi) is str
    rendered = (
        Environment(autoescape=True).from_string("{{ text }}").render(text=title.new_display_vi)
    )
    assert "<img" not in rendered
    assert "&lt;img" in rendered
    tags = next(c for c in first.conflicts if c.field == ActivityField.TAGS)
    tags.new["tags"].append("MUTATED_RESULT")
    second = _merge_plan_sandbox(old, incoming, False, field_labels=authoritative_field_labels)
    assert next(c for c in second.conflicts if c.field == ActivityField.TAGS).new == {"tags": []}
    assert old.model_dump(mode="json") == old_snapshot
    assert incoming.model_dump(mode="json") == new_snapshot


@pytest.mark.parametrize(
    ("field", "changes"),
    [
        (ActivityField.TITLE, {"title": "Tên mới"}),
        (ActivityField.SUMMARY, {"summary": "Tóm tắt mới"}),
        (ActivityField.ORGANIZER, {"organizer": "Đơn vị mới"}),
        (ActivityField.FORMAT, {"format": ActivityFormat.ONLINE}),
        (ActivityField.LOCATION, {"location_text": "Phòng mới"}),
        (ActivityField.START, {"start_at": datetime(2026, 11, 20, 10, tzinfo=UTC)}),
        (ActivityField.END, {"end_at": datetime(2026, 11, 20, 12, tzinfo=UTC)}),
        (
            ActivityField.SESSIONS,
            {
                "sessions": [
                    NormalizedSession(
                        label="Buổi mới",
                        start_at=None,
                        start_has_time=False,
                        end_at=None,
                        location_text=None,
                        campus_code=None,
                    )
                ]
            },
        ),
        (
            ActivityField.ATTENDANCE,
            {"attendance_requirement": AttendanceRequirement.ANY_ONE_SESSION},
        ),
        (
            ActivityField.REGISTRATION_DEADLINE,
            {"registration_deadline": datetime(2026, 11, 18, tzinfo=UTC)},
        ),
        (ActivityField.REGISTRATION_URL, {"registration_url": "https://example.org/new"}),
        (
            ActivityField.ELIGIBILITY,
            {"eligibility": EligibilityConstraints(open_to_all_students=False)},
        ),
        (ActivityField.ROLES, {"roles_offered": []}),
        (ActivityField.EVIDENCE, {"required_evidence": "Minh chứng mới"}),
        (ActivityField.TAGS, {"tags": []}),
        (
            ActivityField.EXPLICIT_DRL,
            {
                "explicit_drl": [
                    ExplicitDRLClaim(
                        category_text=None,
                        points_text="Theo quy định",
                        points_min=None,
                        points_max=None,
                        applies_to_role=None,
                        combination_hint=None,
                        excerpt="Nguyên văn",
                    )
                ]
            },
        ),
    ],
)
@pytest.mark.parametrize("same_url", [False, True])
def test_all_sixteen_content_groups_protect_user_or_allow_refetch(
    authoritative_field_labels, field, changes, same_url
):
    from app.contracts.activity import FIELD_COLUMNS

    plan = _merge_plan_sandbox(
        _create_existing_dto(),
        _create_normalized_activity(**changes),
        same_url,
        field_labels=authoritative_field_labels,
    )
    if same_url:
        assert not plan.conflicts
        columns = {"sessions"} if field == ActivityField.SESSIONS else set(FIELD_COLUMNS[field])
        assert set(plan.apply) == (columns if field == ActivityField.START else set(changes))
    else:
        assert not plan.apply
        assert [c.field for c in plan.conflicts] == [field]
        assert plan.conflicts[0].existing_source == ValueSource.USER


@pytest.mark.parametrize("old_text,new_text", [("Phòng A", " Phòng A "), ("é", "e\u0301")])
def test_raw_text_differences_are_never_normalized_away(
    authoritative_field_labels, old_text, new_text
):
    plan = _merge_plan_sandbox(
        _create_existing_dto(title=old_text),
        _create_normalized_activity(title=new_text),
        False,
        field_labels=authoritative_field_labels,
    )
    assert plan.conflicts[0].existing == {"title": old_text}
    assert plan.conflicts[0].new == {"title": new_text}
