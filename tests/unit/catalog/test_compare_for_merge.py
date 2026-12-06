"""Unit tests for M6 `compare_for_merge` and `_compare_activities_for_merge`."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.enums import ActivityField, ActivityStatus
from app.modules.catalog import service
from app.modules.verification.tasks import load_activity_field_labels


def test_compare_activities_for_merge_equivalent_returns_empty(
    fixture_activities: dict[str, ActivityDTO],
) -> None:
    labels = load_activity_field_labels()
    existing = fixture_activities["single_offline"]
    pending = existing.model_copy(
        update={
            "id": uuid4(),
            "status": ActivityStatus.PENDING_CONFIRMATION,
        }
    )
    assert service._compare_activities_for_merge(existing, pending, field_labels=labels) == []


def test_compare_activities_for_merge_detects_changed_session_time(
    fixture_activities: dict[str, ActivityDTO],
) -> None:
    labels = load_activity_field_labels()
    base = fixture_activities["single_offline"]
    old_session = SessionDTO(
        id=uuid4(),
        label="Buổi 1",
        start_at=datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 12, 10, 3, 0, tzinfo=UTC),
        location_text="Phòng I.23",
        campus_code="nvc",
    )
    new_session = old_session.model_copy(
        update={
            "id": uuid4(),
            "start_at": datetime(2026, 12, 10, 6, 30, tzinfo=UTC),
            "end_at": datetime(2026, 12, 10, 8, 30, tzinfo=UTC),
        }
    )
    existing = base.model_copy(update={"sessions": [old_session]})
    pending = base.model_copy(
        update={
            "id": uuid4(),
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "sessions": [new_session],
        }
    )
    conflicts = service._compare_activities_for_merge(existing, pending, field_labels=labels)
    assert [c.field for c in conflicts] == [ActivityField.SESSIONS]
    assert "08:00" in conflicts[0].existing_display_vi
    assert "13:30" in conflicts[0].new_display_vi


def test_compare_activities_for_merge_ignores_missing_source_values_and_flags_diffs(
    fixture_activities: dict[str, ActivityDTO],
) -> None:
    labels = load_activity_field_labels()
    existing = fixture_activities["single_offline"].model_copy(
        update={
            "title": "Hội thảo AI",
            "organizer": "Khoa CNTT",
            "location_text": "Phòng I.23",
            "start_at": datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
            "end_at": datetime(2026, 12, 10, 4, 0, tzinfo=UTC),
        }
    )
    pending = existing.model_copy(
        update={
            "id": uuid4(),
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "title": "Hội thảo AI kiểm tự động",
            "organizer": None,  # missing in incoming -> ignored (null-keep)
            "start_at": datetime(2026, 12, 11, 1, 0, tzinfo=UTC),
            "end_at": datetime(2026, 12, 11, 4, 0, tzinfo=UTC),
        }
    )
    conflicts = service._compare_activities_for_merge(existing, pending, field_labels=labels)
    fields = {c.field for c in conflicts}
    assert fields == {ActivityField.TITLE, ActivityField.START, ActivityField.END}
    by_field = {c.field: c for c in conflicts}
    assert by_field[ActivityField.TITLE].existing_display_vi == "Hội thảo AI"
    assert by_field[ActivityField.TITLE].new_display_vi == "Hội thảo AI kiểm tự động"


def test_compare_activities_for_merge_ignores_format_and_order_only_session_variants(
    fixture_activities: dict[str, ActivityDTO],
) -> None:
    labels = load_activity_field_labels()
    base = fixture_activities["single_offline"]
    s1 = SessionDTO(
        id=uuid4(),
        label="Chuyên đề 1 — Kỹ năng nghiên cứu",
        start_at=datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 12, 10, 3, 0, tzinfo=UTC),
        location_text="Hội trường I — Cơ sở NVC",
        campus_code="nvc",
    )
    s2 = SessionDTO(
        id=uuid4(),
        label="Chuyên đề 2: Thực hành",
        start_at=datetime(2026, 12, 11, 1, 0, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 12, 11, 3, 0, tzinfo=UTC),
        location_text="Phòng I.23",
        campus_code="nvc",
    )
    existing = base.model_copy(update={"sessions": [s1, s2]})
    # Reordered + dash/colon/whitespace/case variants, same dates/times/campus
    pending = base.model_copy(
        update={
            "id": uuid4(),
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "sessions": [
                s2.model_copy(
                    update={
                        "id": uuid4(),
                        "label": "  chuyên đề 2 -  Thực hành ",
                        "campus_code": "NVC",
                    }
                ),
                s1.model_copy(
                    update={
                        "id": uuid4(),
                        "label": "Chuyên đề 1: Kỹ năng nghiên cứu",
                        "location_text": "Hội trường I - Cơ sở NVC",
                    }
                ),
            ],
        }
    )
    assert service._compare_activities_for_merge(existing, pending, field_labels=labels) == []


def test_compare_activities_for_merge_flags_ambiguous_duplicate_sessions(
    fixture_activities: dict[str, ActivityDTO],
) -> None:
    labels = load_activity_field_labels()
    base = fixture_activities["single_offline"]
    dup = SessionDTO(
        id=uuid4(),
        label="Buổi 1",
        start_at=datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 12, 10, 3, 0, tzinfo=UTC),
        location_text="Phòng I.23",
        campus_code="nvc",
    )
    existing = base.model_copy(
        update={
            "sessions": [
                dup.model_copy(update={"id": uuid4(), "label": "Buổi 1 — AI"}),
                dup.model_copy(update={"id": uuid4(), "label": "Buổi 1: AI"}),
            ]
        }
    )
    pending = base.model_copy(
        update={
            "id": uuid4(),
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "sessions": [
                dup.model_copy(update={"id": uuid4(), "label": "Buổi 1 - AI"}),
                dup.model_copy(update={"id": uuid4(), "label": "Buổi 1: AI"}),
            ],
        }
    )
    conflicts = service._compare_activities_for_merge(existing, pending, field_labels=labels)
    assert [c.field for c in conflicts] == [ActivityField.SESSIONS]
