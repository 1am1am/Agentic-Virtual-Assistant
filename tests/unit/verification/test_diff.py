"""Unit tests for M9 word-level diff helper (`app/modules/verification/diff.py`)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.contracts.activity import ActivityDTO, FieldConflict, SessionDTO
from app.contracts.enums import ActivityField, ActivityStatus, ValueSource
from app.modules.verification.diff import (
    build_conflict_diffs,
    build_diff_pair,
    build_duplicate_comparison_diffs,
)


def test_title_diff_highlights_only_changed_words_and_never_truncates() -> None:
    existing = "Hội thảo Kỹ năng phỏng vấn sinh viên CNTT"
    incoming = "Hội thảo Kỹ năng phỏng vấn sinh viên CNTT kiểm tự động"

    pair = build_diff_pair(existing, incoming, excerpt_limit=None)
    assert pair.has_diff is True
    assert pair.truncated is False
    assert "".join(s.text for s in pair.left_full) == existing
    assert "".join(s.text for s in pair.right_full) == incoming
    changed_right = [s.text for s in pair.right_full if s.changed]
    assert changed_right == ["kiểm tự động"]


def test_identical_text_has_no_diff() -> None:
    pair = build_diff_pair("Hội trường I", "Hội trường I")
    assert pair.has_diff is False
    assert pair.truncated is False
    assert all(not s.changed for s in pair.left_full)
    assert all(not s.changed for s in pair.right_full)


def test_long_description_produces_excerpt_around_diff_and_keeps_full_text() -> None:
    prefix = "Đây là đoạn giới thiệu rất dài về chương trình ngoại khóa dành cho sinh viên. " * 4
    suffix = " Vui lòng mang theo thẻ sinh viên khi đến tham dự chương trình." * 4
    existing = f"{prefix}Địa điểm cũ là phòng A101.{suffix}"
    incoming = f"{prefix}Địa điểm mới là Hội trường I.{suffix}"

    pair = build_diff_pair(existing, incoming, excerpt_limit=200, excerpt_context=50)
    assert pair.has_diff is True
    assert pair.truncated is True
    assert "".join(s.text for s in pair.left_full) == existing
    assert "".join(s.text for s in pair.right_full) == incoming

    left_ex_text = "".join(s.text for s in pair.left_excerpt)
    right_ex_text = "".join(s.text for s in pair.right_excerpt)
    assert "A101" in left_ex_text
    assert "Hội trường I" in right_ex_text
    assert len(left_ex_text) < len(existing)
    assert len(right_ex_text) < len(incoming)


def test_duplicate_comparison_diffs_include_sessions_and_keep_title_full(
    fixture_activities: dict[str, ActivityDTO],
) -> None:
    base = fixture_activities["single_offline"]
    s1 = SessionDTO(
        id=uuid4(),
        label="Buổi 1",
        start_at=datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 12, 10, 3, 0, tzinfo=UTC),
        location_text="Phòng I.23",
        campus_code="nvc",
    )
    s2_changed = s1.model_copy(
        update={
            "id": uuid4(),
            "start_at": datetime(2026, 12, 10, 6, 30, tzinfo=UTC),
            "end_at": datetime(2026, 12, 10, 8, 30, tzinfo=UTC),
        }
    )
    long_title = "Hội thảo học thuật chuyên đề " + ("rất dài " * 25)
    existing = base.model_copy(
        update={
            "title": long_title + "bản gốc",
            "sessions": [s1],
            "summary": "Mô tả chi tiết chương trình. " * 15,
        }
    )
    incoming = base.model_copy(
        update={
            "id": uuid4(),
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "title": long_title + "kiểm tự động",
            "sessions": [s2_changed],
            "summary": ("Mô tả chi tiết chương trình. " * 15) + "Cập nhật thêm phần giao lưu.",
        }
    )

    diffs = build_duplicate_comparison_diffs(existing, incoming)
    assert diffs["title"].has_diff is True
    assert diffs["title"].truncated is False
    assert diffs["schedule"].has_diff is True
    assert "13:30" in "".join(s.text for s in diffs["schedule"].right_full)
    assert diffs["summary"].has_diff is True
    assert diffs["summary"].truncated is True


def test_conflict_diffs_keep_title_full_and_excerpt_long_summary() -> None:
    long_title = "Chương trình định hướng nghề nghiệp sinh viên khoa CNTT " * 6
    conflicts = [
        FieldConflict(
            field=ActivityField.TITLE,
            existing=long_title,
            new=long_title + " (kiểm tự động)",
            existing_source=ValueSource.AI,
            existing_display_vi=long_title,
            new_display_vi=long_title + " (kiểm tự động)",
        ),
        FieldConflict(
            field=ActivityField.SUMMARY,
            existing="Nội dung mô tả hoạt động. " * 20,
            new=("Nội dung mô tả hoạt động. " * 20) + "Bổ sung phần cấp giấy chứng nhận.",
            existing_source=ValueSource.AI,
            existing_display_vi="Nội dung mô tả hoạt động. " * 20,
            new_display_vi=("Nội dung mô tả hoạt động. " * 20)
            + "Bổ sung phần cấp giấy chứng nhận.",
        ),
    ]
    diffs = build_conflict_diffs(conflicts)
    assert diffs["title"].truncated is False
    assert diffs["title"].has_diff is True
    assert diffs["summary"].truncated is True
    assert diffs["summary"].has_diff is True


def test_diff_keeps_html_as_plain_text() -> None:
    pair = build_diff_pair("Phòng A", "Phòng <script>alert(1)</script>")
    assert pair.has_diff is True
    assert any("<script>" in s.text and s.changed for s in pair.right_full)
    # Plain str, never Markup
    for s in pair.right_full:
        assert type(s.text) is str
