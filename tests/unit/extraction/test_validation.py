"""Unit tests for validation, confidence and uncertain fields (T2.4).

Owner: M2 | Layer: test
Cases: docs/modules/M02_AI_Extraction.md §4, §7-§9; spec §6.6.3.
"""

import doctest
from dataclasses import replace

import pytest

from app.contracts.common import UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ConfidenceLevel,
    UncertaintyCode,
    WarningCode,
)
from app.modules.extraction import confidence, uncertainty, validate, vocab
from app.modules.extraction.confidence import ActivityFacts, confidence_level
from app.modules.extraction.messages import WARNING_MESSAGES_VI, warning
from app.modules.extraction.uncertainty import needs_user_confirmation, uncertain_fields

V = vocab.default_vocab()
FULL = ActivityFacts(
    has_title=True,
    start_date_known=True,
    start_has_time=True,
    format=ActivityFormat.OFFLINE,
    location_known=True,
    year_inferred=False,
)


@pytest.mark.parametrize("module", [vocab, validate, confidence, uncertainty])
def test_docstring_examples(module) -> None:
    failures, _ = doctest.testmod(module)
    assert failures == 0


def test_every_warning_code_has_a_message() -> None:
    assert set(WARNING_MESSAGES_VI) == set(WarningCode)


# --- campus and faculty mapping ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hint", "location", "fmt", "expected"),
    [
        ("cơ sở Nguyễn Văn Cừ", "Sảnh I", ActivityFormat.OFFLINE, "nvc"),
        (None, "Hội trường I, 227 Nguyễn Văn Cừ, Quận 5", ActivityFormat.OFFLINE, "nvc"),
        ("Linh Trung", None, ActivityFormat.HYBRID, "linh_trung"),
        ("co so 2", None, None, "linh_trung"),  # typed without diacritics
        (None, "Nhà Điều hành ĐHQG, phường Đông Hòa", ActivityFormat.OFFLINE, "linh_trung"),
        (None, None, ActivityFormat.ONLINE, "online"),
        ("cơ sở 1", None, ActivityFormat.ONLINE, "online"),
        (None, None, ActivityFormat.OFFLINE, None),
    ],
)
def test_map_campus(hint, location, fmt, expected) -> None:
    code, warnings = validate.map_campus(hint, location, fmt, V)
    assert code == expected
    assert warnings == []


@pytest.mark.parametrize("fmt", [ActivityFormat.OFFLINE, ActivityFormat.HYBRID, None])
def test_unknown_venue_is_campus_unmapped(fmt) -> None:
    code, warnings = validate.map_campus(None, "Nhà văn hoá Thanh niên", fmt, V)
    assert code is None
    assert [(w.field, w.code) for w in warnings] == [
        (ActivityField.LOCATION, WarningCode.CAMPUS_UNMAPPED)
    ]


def test_both_campuses_named_is_not_guessed() -> None:
    assert validate.map_campus("cơ sở 1 và cơ sở 2", None, ActivityFormat.OFFLINE, V)[0] is None


def test_map_faculties() -> None:
    codes, unmapped, warnings = validate.map_faculties(
        ["Khoa Công nghệ Thông tin", "khoa CNTT", "Điện tử - Viễn thông", "Khoa Luật", ""], V
    )
    assert codes == ["cntt", "dien_tu_vien_thong"]
    assert unmapped == ["Khoa Luật"]
    assert [w.code for w in warnings] == [WarningCode.FACULTY_UNMAPPED]


def test_every_vocab_faculty_name_maps_to_itself() -> None:
    for entry in V.faculties:
        assert validate.map_faculties([entry.name], V)[0] == [entry.code]


def test_short_alias_needs_whole_word() -> None:
    assert vocab.match_code("profit sharing workshop", V.faculties) is None  # "fit" inside a word


# --- other validation rules ----------------------------------------------------------------------


def test_filter_tags() -> None:
    tags, warnings = validate.filter_tags(
        ["volunteer", "made_up", "volunteer", "blood_donation"], V
    )
    assert tags == ["volunteer", "blood_donation"]
    assert [(w.field, w.code) for w in warnings] == [(ActivityField.TAGS, WarningCode.TAG_DROPPED)]


@pytest.mark.parametrize(
    ("url", "expected", "warned"),
    [
        ("https://forms.gle/AbC123", "https://forms.gle/AbC123", False),
        ("forms.gle/AbC123", "https://forms.gle/AbC123", False),
        ("http://fit.hcmus.edu.vn/dang-ky", "http://fit.hcmus.edu.vn/dang-ky", False),
        (None, None, False),
        ("N/A", None, False),
        ("link trong bio", None, True),
        ("ftp://files.example.com/a", None, True),
        ("javascript:alert(1)", None, True),
    ],
)
def test_clean_url(url, expected, warned) -> None:
    value, warnings = validate.clean_url(url)
    assert value == expected
    assert bool(warnings) is warned


@pytest.mark.parametrize(
    ("pmin", "pmax", "expected"),
    [
        (5, 5, (5, 5)),
        (3, 5, (3, 5)),
        (None, 5, (None, 5)),
        (3, None, (3, None)),
        (None, None, (None, None)),
        (-1, 5, (None, None)),
        (6, 5, (None, None)),
        (float("nan"), 5, (None, None)),
    ],
)
def test_check_points(pmin, pmax, expected) -> None:
    lo, hi, warnings = validate.check_points(pmin, pmax)
    assert (lo, hi) == expected
    assert bool(warnings) is (expected == (None, None) and (pmin, pmax) != (None, None))


def test_summary_is_cut_to_400_characters() -> None:
    summary = validate.truncate_summary("Đoàn khoa tổ chức ngày hội. " * 30)
    assert summary is not None and len(summary) <= 400 and summary.endswith("…")
    assert validate.truncate_summary("Ngắn gọn.") == "Ngắn gọn."
    assert validate.truncate_summary("   ") is None


SOURCE = (
    "Đoàn khoa CNTT tổ chức Ngày hội Hiến máu, 7h30–11h00 Thứ Bảy 21/11/2026 tại sảnh I, "
    "cơ sở Nguyễn Văn Cừ. Sinh viên tham gia được cộng 5 điểm rèn luyện (tiêu chí 3)."
)


def test_verify_field_evidence_keeps_real_excerpts() -> None:
    kept, warnings = validate.verify_field_evidence(
        {
            ActivityField.TITLE: "Ngày hội Hiến máu",
            ActivityField.START: "7h30–11h00 Thứ Bảy 21/11/2026",
            ActivityField.LOCATION: "Hội trường A, cơ sở Linh Trung",  # not in the text
        },
        SOURCE,
    )
    assert set(kept) == {ActivityField.TITLE, ActivityField.START}
    assert [(w.field, w.code) for w in warnings] == [
        (ActivityField.LOCATION, WarningCode.EXCERPT_NOT_FOUND)
    ]


def test_injected_points_are_not_found_in_source() -> None:
    assert not validate.excerpt_in_source("cộng 50 điểm rèn luyện", SOURCE)
    assert validate.excerpt_in_source("cộng 5 điểm rèn luyện (tiêu chí 3)", SOURCE)


# --- confidence ------------------------------------------------------------------------------------


def test_complete_activity_is_high() -> None:
    assert confidence_level(FULL, []) == ConfidenceLevel.HIGH


def test_online_activity_needs_no_location() -> None:
    online = replace(FULL, format=ActivityFormat.ONLINE, location_known=False)
    assert confidence_level(online, []) == ConfidenceLevel.HIGH


@pytest.mark.parametrize(
    "change",
    [
        {"start_has_time": False},
        {"location_known": False},
        {"format": None},
        {"year_inferred": True},
    ],
)
def test_one_gap_is_medium(change) -> None:
    assert confidence_level(replace(FULL, **change), []) == ConfidenceLevel.MEDIUM


def test_one_counted_warning_is_medium() -> None:
    w = [warning(ActivityField.SESSIONS, WarningCode.SESSION_OUTSIDE_RANGE)]
    assert confidence_level(FULL, w) == ConfidenceLevel.MEDIUM


def test_bookkeeping_warnings_keep_high() -> None:
    w = [
        warning(ActivityField.TAGS, WarningCode.TAG_DROPPED),
        warning(ActivityField.ELIGIBILITY, WarningCode.FACULTY_UNMAPPED),
    ]
    assert confidence_level(FULL, w) == ConfidenceLevel.HIGH


@pytest.mark.parametrize(
    ("facts", "warnings"),
    [
        (replace(FULL, start_date_known=False, start_has_time=False), []),
        (replace(FULL, has_title=False), []),
        (FULL, [warning(ActivityField.START, WarningCode.CONTRADICTORY_VALUES)]),
        (FULL, [warning(ActivityField.START, WarningCode.DATE_UNPARSEABLE)]),
        (FULL, [warning(ActivityField.EXPLICIT_DRL, WarningCode.EXCERPT_NOT_FOUND)]),
        (FULL, [warning(ActivityField.EXPLICIT_DRL, WarningCode.POINTS_OVER_CATEGORY_MAX)]),
        (FULL, [warning(ActivityField.EXPLICIT_DRL, WarningCode.POINTS_INVALID)]),
    ],
)
def test_low_confidence(facts, warnings) -> None:
    assert confidence_level(facts, warnings) == ConfidenceLevel.LOW


@pytest.mark.parametrize(
    ("facts", "warnings"),
    [
        (replace(FULL, start_has_time=False, year_inferred=True), []),
        (
            replace(
                FULL,
                start_has_time=False,
                location_known=False,
                format=None,
                year_inferred=True,
            ),
            [],
        ),
        (
            replace(
                FULL,
                start_date_known=False,
                start_has_time=False,
                has_registration_deadline=True,
            ),
            [],
        ),
        (
            FULL,
            [
                warning(ActivityField.END, WarningCode.END_DROPPED),
                warning(ActivityField.LOCATION, WarningCode.CAMPUS_UNMAPPED),
            ],
        ),
    ],
)
def test_relaxed_medium_confidence_allows_secondary_gaps_and_registration_deadline(
    facts, warnings
) -> None:
    assert confidence_level(facts, warnings) == ConfidenceLevel.MEDIUM


@pytest.mark.parametrize(
    "field",
    [
        ActivityField.REGISTRATION_URL,
        ActivityField.REGISTRATION_DEADLINE,
        ActivityField.ORGANIZER,
        ActivityField.LOCATION,
        ActivityField.ATTENDANCE,
        ActivityField.EXPLICIT_DRL,
    ],
)
def test_contradictions_on_detail_fields_stay_medium(field) -> None:
    """Secondary detail contradictions stay medium instead of dropping the activity."""
    one = [warning(field, WarningCode.CONTRADICTORY_VALUES)]
    assert confidence_level(FULL, one) == ConfidenceLevel.MEDIUM
    two = one + [warning(ActivityField.ORGANIZER, WarningCode.CONTRADICTORY_VALUES)]
    assert confidence_level(FULL, two) == ConfidenceLevel.MEDIUM


@pytest.mark.parametrize(
    "field",
    [None, ActivityField.TITLE, ActivityField.END, ActivityField.SESSIONS, ActivityField.STATUS],
)
def test_a_contradiction_about_what_or_when_is_still_low(field) -> None:
    w = [warning(field, WarningCode.CONTRADICTORY_VALUES)]
    assert confidence_level(FULL, w) == ConfidenceLevel.LOW


# --- uncertain fields ------------------------------------------------------------------------------


def pairs(items: list[UncertainField]) -> list[tuple[ActivityField, UncertaintyCode]]:
    return [(u.field, u.code) for u in items]


def test_clear_activity_has_no_uncertain_fields() -> None:
    assert uncertain_fields(FULL, []) == []
    assert needs_user_confirmation(ConfidenceLevel.HIGH, []) is False


def test_spec_example_thu_bay_21_11_flags_start() -> None:
    # spec §6.8.3 EXT-04/05: ref 2026-11-12 + "Thứ Bảy, 21/11" -> start uncertain (year_inferred)
    facts = replace(FULL, year_inferred=True)
    found = uncertain_fields(facts, [warning(ActivityField.START, WarningCode.YEAR_INFERRED)])
    assert pairs(found) == [(ActivityField.START, UncertaintyCode.YEAR_INFERRED)]
    assert found[0].message_vi == "Năm được hệ thống suy đoán"
    assert needs_user_confirmation(confidence_level(facts, []), found) is True


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (
            replace(FULL, start_date_known=False, start_has_time=False),
            [(ActivityField.START, "Không tìm thấy ngày diễn ra")],
        ),
        (
            replace(FULL, start_has_time=False),
            [(ActivityField.START, "Không tìm thấy giờ bắt đầu")],
        ),
        (
            replace(FULL, location_known=False),
            [(ActivityField.LOCATION, "Không tìm thấy địa điểm")],
        ),
        (
            replace(FULL, format=None, location_known=False),
            [
                (ActivityField.FORMAT, "Chưa rõ trực tiếp hay trực tuyến"),
                (ActivityField.LOCATION, "Không tìm thấy địa điểm"),
            ],
        ),
    ],
)
def test_missing_values_are_uncertain(facts, expected) -> None:
    found = uncertain_fields(facts, [])
    assert sorted((u.field, u.message_vi) for u in found) == sorted(expected)
    assert all(u.code == UncertaintyCode.MISSING for u in found)


@pytest.mark.parametrize(
    ("field", "code", "expected_code"),
    [
        (ActivityField.END, WarningCode.END_SWAPPED, UncertaintyCode.END_BEFORE_START),
        (ActivityField.END, WarningCode.END_DROPPED, UncertaintyCode.END_BEFORE_START),
        (
            ActivityField.REGISTRATION_DEADLINE,
            WarningCode.DATE_UNPARSEABLE,
            UncertaintyCode.DATE_UNPARSEABLE,
        ),
        (ActivityField.TITLE, WarningCode.EXCERPT_NOT_FOUND, UncertaintyCode.EXCERPT_NOT_FOUND),
        (ActivityField.LOCATION, WarningCode.CAMPUS_UNMAPPED, UncertaintyCode.CAMPUS_UNMAPPED),
        (
            ActivityField.EXPLICIT_DRL,
            WarningCode.POINTS_OVER_CATEGORY_MAX,
            UncertaintyCode.POINTS_OVER_CATEGORY_MAX,
        ),
        (
            ActivityField.EXPLICIT_DRL,
            WarningCode.CATEGORY_UNMAPPED,
            UncertaintyCode.CATEGORY_UNMAPPED,
        ),
    ],
)
def test_warnings_that_make_a_field_uncertain(field, code, expected_code) -> None:
    assert pairs(uncertain_fields(FULL, [warning(field, code)])) == [(field, expected_code)]


@pytest.mark.parametrize(
    "code",
    [
        WarningCode.SESSION_OUTSIDE_RANGE,
        WarningCode.DEADLINE_AFTER_START,
        WarningCode.POINTS_INVALID,
        WarningCode.TAG_DROPPED,
        WarningCode.URL_INVALID,
        WarningCode.FACULTY_UNMAPPED,
    ],
)
def test_warnings_that_stay_warnings(code) -> None:
    assert uncertain_fields(FULL, [warning(ActivityField.SESSIONS, code)]) == []


def test_unparseable_start_is_not_also_reported_missing() -> None:
    facts = replace(FULL, start_date_known=False, start_has_time=False)
    found = uncertain_fields(facts, [warning(ActivityField.START, WarningCode.DATE_UNPARSEABLE)])
    assert pairs(found) == [(ActivityField.START, UncertaintyCode.DATE_UNPARSEABLE)]


def test_extra_from_regulation_check_and_no_duplicates() -> None:
    extra = UncertainField(
        field=ActivityField.EXPLICIT_DRL,
        code=UncertaintyCode.POINTS_OVER_CATEGORY_MAX,
        message_vi="Điểm vượt mức tối đa của tiêu chí",
    )
    found = uncertain_fields(
        replace(FULL, year_inferred=True),
        [
            warning(ActivityField.START, WarningCode.YEAR_INFERRED),
            warning(ActivityField.EXPLICIT_DRL, WarningCode.POINTS_OVER_CATEGORY_MAX),
        ],
        [extra],
    )
    assert pairs(found) == [
        (ActivityField.START, UncertaintyCode.YEAR_INFERRED),
        (ActivityField.EXPLICIT_DRL, UncertaintyCode.POINTS_OVER_CATEGORY_MAX),
    ]
