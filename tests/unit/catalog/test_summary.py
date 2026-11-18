"""Unit tests for P0 revision summary helpers (M6).

Tests private deterministic template change summary formatting,
plain-text value formatting, error handling, autoescape safety,
round-trip structural integrity, and mutation independence.
"""

from __future__ import annotations

import copy
import datetime
import json
import socket
import time
from pathlib import Path

import jinja2
import pytest
import yaml

from app.contracts.activity import FieldChange
from app.contracts.enums import ActivityField, ActivityStatus
from app.modules.catalog.summary import (
    BlankFieldLabelError,
    MissingFieldLabelError,
    SummaryError,
    format_revision_value,
    template_change_summary,
)

# --- Fixtures and Helpers ---------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[3]
VOCAB_PATH = REPO_ROOT / "data" / "vocab" / "activity_fields.yaml"


@pytest.fixture(scope="module")
def authoritative_field_labels() -> dict[ActivityField, str]:
    """Load authoritative ActivityField Vietnamese labels directly from data/vocab/activity_fields.yaml."""
    assert VOCAB_PATH.exists(), f"activity_fields.yaml not found at {VOCAB_PATH}"
    with open(VOCAB_PATH, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    assert isinstance(raw, dict)
    labels = {ActivityField(k): str(v) for k, v in raw.items()}
    assert len(labels) == 17, f"Expected exactly 17 ActivityField labels, got {len(labels)}"
    return labels


# --- Tests for format_revision_value -----------------------------------------------------------


def test_format_revision_value_none():
    """None must format as 'Chưa có'."""
    assert format_revision_value(None) == "Chưa có"


def test_format_revision_value_booleans():
    """Booleans must format as 'Có' or 'Không' and stay distinct from numbers."""
    assert format_revision_value(True) == "Có"
    assert format_revision_value(False) == "Không"
    assert format_revision_value(True) != format_revision_value(1)
    assert format_revision_value(False) != format_revision_value(0)
    assert format_revision_value(False) != format_revision_value(None)


def test_format_revision_value_strings():
    """Non-empty strings remain unchanged; empty string formats as JSON quoted '""'."""
    assert format_revision_value("") == '""'
    assert format_revision_value("") != format_revision_value(None)
    assert format_revision_value("Hội thảo Khoa học Sinh viên") == "Hội thảo Khoa học Sinh viên"
    assert format_revision_value("   ") == "   "  # whitespace preserved unchanged
    assert format_revision_value("published") == "published"  # no status cast


def test_format_revision_value_numbers():
    """Finite integers and floats produce exact JSON representations."""
    assert format_revision_value(0) == "0"
    assert format_revision_value(42) == "42"
    assert format_revision_value(-100) == "-100"
    assert format_revision_value(3.14) == "3.14"
    assert format_revision_value(0.0) == "0.0"
    assert format_revision_value(-2.5) == "-2.5"


def test_format_revision_value_empty_containers():
    """Empty list and dict format as '[]' and '{}'."""
    assert format_revision_value([]) == "[]"
    assert format_revision_value({}) == "{}"
    assert format_revision_value([]) != format_revision_value(None)
    assert format_revision_value({}) != format_revision_value("")


def test_format_revision_value_composite_preserves_order_and_unicode():
    """Lists and dicts preserve source key order and emit raw Unicode."""
    payload = {
        "organizer": "Đoàn Thanh niên",
        "tags": ["học thuật", "tình nguyện"],
        "max_slots": 50,
        "is_open": True,
        "notes": None,
    }
    formatted = format_revision_value(payload)
    assert "Đoàn Thanh niên" in formatted
    assert "học thuật" in formatted
    assert "\\u" not in formatted  # ensure_ascii=False

    # Structural round-trip verification
    parsed = json.loads(formatted)
    assert parsed == payload
    assert list(parsed.keys()) == list(payload.keys())


def test_format_revision_value_nonfinite_floats_rejected():
    """Top-level and nested non-finite floats must be rejected with ValueError."""
    with pytest.raises(ValueError, match="Non-finite"):
        format_revision_value(float("nan"))
    with pytest.raises(ValueError, match="Non-finite"):
        format_revision_value(float("inf"))
    with pytest.raises(ValueError, match="Non-finite"):
        format_revision_value(float("-inf"))

    with pytest.raises(ValueError, match="Non-finite"):
        format_revision_value([1.0, float("nan")])
    with pytest.raises(ValueError, match="Non-finite"):
        format_revision_value({"score": float("inf")})
    with pytest.raises(ValueError, match="Non-finite"):
        format_revision_value({"nested": [{"key": float("-inf")}]})


def test_format_revision_value_unsupported_types():
    """Non-JSON-compatible types must raise TypeError."""
    with pytest.raises(TypeError, match="Unsupported value type"):
        format_revision_value(object())
    with pytest.raises(TypeError, match="Unsupported value type"):
        format_revision_value({1, 2, 3})


# --- Tests for template_change_summary --------------------------------------------------------


def test_empty_changes_returns_none(authoritative_field_labels):
    """Empty sequence of changes must return None."""
    assert template_change_summary([], field_labels=authoritative_field_labels) is None
    assert template_change_summary((), field_labels={}) is None


def test_all_seventeen_field_labels_covered(authoritative_field_labels):
    """Every one of the 17 ActivityFields must generate a valid documented sentence."""
    for field in ActivityField:
        assert field in authoritative_field_labels
        field_vi = authoritative_field_labels[field]
        change = FieldChange(field=field, old=None, new="Mới")
        summary = template_change_summary([change], field_labels=authoritative_field_labels)
        expected = f"Cập nhật: {field_vi} đổi từ Chưa có sang Mới."
        assert summary == expected


def test_single_change_representative_cases(authoritative_field_labels):
    """Documented sentence structure for representative fields."""
    c_title = FieldChange(field=ActivityField.TITLE, old="Tên cũ", new="Tên mới")
    assert (
        template_change_summary([c_title], field_labels=authoritative_field_labels)
        == "Cập nhật: Tên hoạt động đổi từ Tên cũ sang Tên mới."
    )

    c_status = FieldChange(
        field=ActivityField.STATUS,
        old=ActivityStatus.PENDING_CONFIRMATION.value,
        new=ActivityStatus.PUBLISHED.value,
    )
    assert (
        template_change_summary([c_status], field_labels=authoritative_field_labels)
        == "Cập nhật: Trạng thái đổi từ pending_confirmation sang published."
    )

    c_drl = FieldChange(field=ActivityField.EXPLICIT_DRL, old=None, new=5)
    assert (
        template_change_summary([c_drl], field_labels=authoritative_field_labels)
        == "Cập nhật: Điểm rèn luyện đổi từ Chưa có sang 5."
    )


def test_multiple_changes_joined_with_single_space(authoritative_field_labels):
    """Multiple changes must be joined with exactly one space and no trailing space."""
    changes = [
        FieldChange(field=ActivityField.TITLE, old="A", new="B"),
        FieldChange(field=ActivityField.LOCATION, old="Cơ sở NVC", new="Cơ sở Linh Trung"),
        FieldChange(field=ActivityField.START, old=None, new="2026-11-20T08:00:00Z"),
    ]
    summary = template_change_summary(changes, field_labels=authoritative_field_labels)
    expected = (
        "Cập nhật: Tên hoạt động đổi từ A sang B. "
        "Cập nhật: Địa điểm đổi từ Cơ sở NVC sang Cơ sở Linh Trung. "
        "Cập nhật: Thời gian bắt đầu đổi từ Chưa có sang 2026-11-20T08:00:00Z."
    )
    assert summary == expected
    assert not summary.startswith(" ")
    assert not summary.endswith(" ")
    assert "  " not in summary


def test_deterministic_source_order_preserved(authoritative_field_labels):
    """Changes must appear in source sequence order without sorting."""
    c1 = FieldChange(field=ActivityField.TITLE, old="A", new="B")
    c2 = FieldChange(field=ActivityField.ORGANIZER, old="X", new="Y")

    s1 = template_change_summary([c1, c2], field_labels=authoritative_field_labels)
    s2 = template_change_summary([c2, c1], field_labels=authoritative_field_labels)

    assert s1.startswith("Cập nhật: Tên hoạt động")
    assert s2.startswith("Cập nhật: Đơn vị tổ chức")
    assert s1 != s2


def test_repeated_fields_and_identical_old_new_preserved(authoritative_field_labels):
    """Repeats and old==new changes must not be suppressed, deduplicated, or reordered."""
    c1 = FieldChange(field=ActivityField.TITLE, old="Same", new="Same")
    c2 = FieldChange(field=ActivityField.TITLE, old="Same", new="Diff")
    c3 = FieldChange(field=ActivityField.TITLE, old="Same", new="Same")

    summary = template_change_summary([c1, c2, c3], field_labels=authoritative_field_labels)
    expected = (
        "Cập nhật: Tên hoạt động đổi từ Same sang Same. "
        "Cập nhật: Tên hoạt động đổi từ Same sang Diff. "
        "Cập nhật: Tên hoạt động đổi từ Same sang Same."
    )
    assert summary == expected


def test_null_vs_empty_string_vs_empty_containers(authoritative_field_labels):
    """Check distinction between null, empty string, and empty containers."""
    changes = [
        FieldChange(field=ActivityField.SUMMARY, old=None, new=""),
        FieldChange(field=ActivityField.ORGANIZER, old="", new=None),
        FieldChange(field=ActivityField.TAGS, old=[], new=["học thuật"]),
        FieldChange(field=ActivityField.ROLES, old={}, new={"ctv": 2}),
    ]
    summary = template_change_summary(changes, field_labels=authoritative_field_labels)
    expected = (
        'Cập nhật: Mô tả đổi từ Chưa có sang "". '
        'Cập nhật: Đơn vị tổ chức đổi từ "" sang Chưa có. '
        'Cập nhật: Loại hoạt động đổi từ [] sang ["học thuật"]. '
        'Cập nhật: Vai trò đổi từ {} sang {"ctv": 2}.'
    )
    assert summary == expected


def test_boolean_vs_numeric_in_summary(authoritative_field_labels):
    """Booleans and numeric values format distinctly in change sentences."""
    changes = [
        FieldChange(field=ActivityField.ATTENDANCE, old=True, new=False),
        FieldChange(field=ActivityField.EXPLICIT_DRL, old=1, new=0),
    ]
    summary = template_change_summary(changes, field_labels=authoritative_field_labels)
    expected = (
        "Cập nhật: Yêu cầu tham dự đổi từ Có sang Không. Cập nhật: Điểm rèn luyện đổi từ 1 sang 0."
    )
    assert summary == expected


def test_unicode_preservation_in_summary(authoritative_field_labels):
    """Vietnamese diacritics, emojis, and symbols are preserved without escaping."""
    title_old = "Hội thảo AI 2025"
    title_new = "Hội thảo Trí tuệ Nhân tạo & Tương lai 🤖 [HCMUS-VNU]"
    c = FieldChange(field=ActivityField.TITLE, old=title_old, new=title_new)
    summary = template_change_summary([c], field_labels=authoritative_field_labels)
    expected = f"Cập nhật: Tên hoạt động đổi từ {title_old} sang {title_new}."
    assert summary == expected


def test_missing_required_label_raises_explicitly():
    """Missing label for a field present in changes must fail explicitly."""
    labels = {ActivityField.TITLE: "Tên hoạt động"}
    change = FieldChange(field=ActivityField.LOCATION, old="A", new="B")

    with pytest.raises(MissingFieldLabelError) as exc_info:
        template_change_summary([change], field_labels=labels)

    assert "location" in str(exc_info.value)
    # Ensure it is also catchable as KeyError or ValueError
    assert issubclass(MissingFieldLabelError, (KeyError, ValueError, SummaryError))


def test_blank_required_label_raises_explicitly():
    """Blank or whitespace-only label for a present field must fail explicitly."""
    labels_empty = {ActivityField.TITLE: ""}
    change = FieldChange(field=ActivityField.TITLE, old="A", new="B")

    with pytest.raises(BlankFieldLabelError) as exc_info:
        template_change_summary([change], field_labels=labels_empty)
    assert "blank" in str(exc_info.value).lower()

    labels_whitespace = {ActivityField.TITLE: "   \t\n"}
    with pytest.raises(BlankFieldLabelError):
        template_change_summary([change], field_labels=labels_whitespace)

    assert issubclass(BlankFieldLabelError, (ValueError, SummaryError))


def test_unrelated_absent_labels_not_required():
    """Labels for fields NOT present in changes are not required and can be absent or blank."""
    labels = {
        ActivityField.TITLE: "Tên hoạt động",
        ActivityField.ORGANIZER: "",  # blank, but organizer is absent from changes!
    }
    change = FieldChange(field=ActivityField.TITLE, old="A", new="B")
    summary = template_change_summary([change], field_labels=labels)
    assert summary == "Cập nhật: Tên hoạt động đổi từ A sang B."


def test_no_input_mutation(authoritative_field_labels):
    """Function must not mutate the input changes sequence or field_labels mapping."""
    changes = [
        FieldChange(field=ActivityField.TITLE, old="A", new="B"),
        FieldChange(field=ActivityField.ORGANIZER, old="X", new="Y"),
    ]
    labels = dict(authoritative_field_labels)

    orig_changes = copy.deepcopy(changes)
    orig_labels = dict(labels)

    _ = template_change_summary(changes, field_labels=labels)

    assert changes == orig_changes
    assert labels == orig_labels


def test_no_implicit_io_or_clock_access(monkeypatch, authoritative_field_labels):
    """Helper must not access disk, clock, or network at call time."""

    def forbidden(*args, **kwargs):
        raise RuntimeError("Forbidden IO/clock/network access detected!")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(time, "time", forbidden)
    monkeypatch.setattr(datetime, "datetime", forbidden)

    change = FieldChange(field=ActivityField.TITLE, old="Old", new="New")
    summary = template_change_summary([change], field_labels=authoritative_field_labels)
    assert summary == "Cập nhật: Tên hoạt động đổi từ Old sang New."


def test_untrusted_html_and_jinja_autoescape(authoritative_field_labels):
    """Helper returns ordinary str without manual escaping; Jinja autoescape handles escaping."""
    script_str = "<script>alert('pwned')</script>"
    img_str = '<img src="x" onerror="alert(1)">'
    changes = [
        FieldChange(field=ActivityField.TITLE, old=script_str, new="Safe Title"),
        FieldChange(field=ActivityField.LOCATION, old="Room 101", new=img_str),
    ]

    summary = template_change_summary(changes, field_labels=authoritative_field_labels)
    assert isinstance(summary, str)
    assert type(summary) is str  # ordinary str, not Markup
    # Raw strings must be present in helper output without manual HTML escaping
    assert script_str in summary
    assert img_str in summary

    # Verify Jinja autoescape properly renders HTML-escaped output
    template = jinja2.Template("{{ summary }}", autoescape=True)
    rendered = template.render(summary=summary)

    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert "&lt;/script&gt;" in rendered
    assert "<img" not in rendered
    assert "&lt;img" in rendered


def test_nonfinite_floats_rejected_in_summary(authoritative_field_labels):
    """Non-finite floats in FieldChange values raise ValueError."""
    c_nan = FieldChange(field=ActivityField.EXPLICIT_DRL, old=float("nan"), new=5)
    with pytest.raises(ValueError, match="Non-finite"):
        template_change_summary([c_nan], field_labels=authoritative_field_labels)

    c_nested_inf = FieldChange(
        field=ActivityField.EXPLICIT_DRL, old=5, new={"nested": float("inf")}
    )
    with pytest.raises(ValueError, match="Non-finite"):
        template_change_summary([c_nested_inf], field_labels=authoritative_field_labels)


def test_type_validation_and_no_hidden_trailing_elements(authoritative_field_labels):
    """Validate sequence and mapping types, ensuring trailing invalid elements are not hidden."""
    with pytest.raises(TypeError, match="changes must be a Sequence"):
        template_change_summary(None, field_labels=authoritative_field_labels)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="changes must be a Sequence"):
        template_change_summary("invalid_string", field_labels=authoritative_field_labels)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="changes must be a Sequence"):
        template_change_summary(12345, field_labels=authoritative_field_labels)  # type: ignore[arg-type]

    valid_c = FieldChange(field=ActivityField.TITLE, old="A", new="B")

    with pytest.raises(TypeError, match="field_labels must be a Mapping"):
        template_change_summary([valid_c], field_labels=None)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="field_labels must be a Mapping"):
        template_change_summary([valid_c], field_labels=["not", "a", "mapping"])  # type: ignore[arg-type]

    # Trailing invalid element must not be hidden by early processing
    with pytest.raises(TypeError, match="must be a FieldChange"):
        template_change_summary(
            [valid_c, "invalid_element"], field_labels=authoritative_field_labels
        )  # type: ignore[list-item]

    with pytest.raises(TypeError, match="must be a FieldChange"):
        template_change_summary([valid_c, None], field_labels=authoritative_field_labels)  # type: ignore[list-item]

    # Non-string label in mapping
    with pytest.raises(TypeError, match="must be a str"):
        template_change_summary([valid_c], field_labels={ActivityField.TITLE: 12345})  # type: ignore[dict-item]
