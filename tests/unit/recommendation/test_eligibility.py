"""Unit tests for M7 pure eligibility checking (REC-01)."""

from __future__ import annotations

from app.contracts.enums import EligibilityStatus
from app.contracts.extraction import EligibilityConstraints
from app.modules.recommendation.service import check_eligibility
from tests.unit.recommendation.conftest import make_profile


def test_open_to_all_and_no_constraints_are_eligible() -> None:
    profile = make_profile(faculty_code="cntt", cohort="K2023")
    res_open = check_eligibility(profile, EligibilityConstraints(open_to_all_students=True))
    res_empty = check_eligibility(profile, EligibilityConstraints())
    assert res_open.status == EligibilityStatus.ELIGIBLE
    assert "Mở cho toàn thể sinh viên" in res_open.reasons_vi[0]
    assert res_empty.status == EligibilityStatus.ELIGIBLE


def test_faculty_match_mismatch_missing_and_unmapped() -> None:
    cntt = make_profile(faculty_code="cntt")
    hoa = make_profile(faculty_code="hoa_hoc")
    blank = make_profile(faculty_code=None)

    only_cntt = EligibilityConstraints(faculty_codes=["cntt"])
    assert check_eligibility(cntt, only_cntt).status == EligibilityStatus.ELIGIBLE
    assert "Khoa Công nghệ Thông tin" in check_eligibility(cntt, only_cntt).reasons_vi[0]

    res_hoa = check_eligibility(hoa, only_cntt)
    assert res_hoa.status == EligibilityStatus.INELIGIBLE
    assert "Khoa Công nghệ Thông tin" in res_hoa.reasons_vi[0]

    assert check_eligibility(blank, only_cntt).status == EligibilityStatus.UNKNOWN

    # If user matches a known faculty code while another is unmapped, user is still eligible.
    mixed = EligibilityConstraints(faculty_codes=["cntt"], unmapped_faculties=["Khoa Y"])
    assert check_eligibility(cntt, mixed).status == EligibilityStatus.ELIGIBLE
    # Another faculty might match the unmapped faculty -> UNKNOWN rather than hard reject.
    assert check_eligibility(hoa, mixed).status == EligibilityStatus.UNKNOWN

    # Purely unmapped faculty -> UNKNOWN.
    unmapped_only = EligibilityConstraints(unmapped_faculties=["Khoa Y"])
    assert check_eligibility(cntt, unmapped_only).status == EligibilityStatus.UNKNOWN


def test_cohort_normalization_variants_and_mismatch() -> None:
    profile_23 = make_profile(cohort="2023")
    profile_k23 = make_profile(cohort="k23")
    profile_khoa = make_profile(cohort="Khóa 23")
    profile_24 = make_profile(cohort="K2024")
    profile_none = make_profile(cohort=None)

    c_k23 = EligibilityConstraints(cohorts=["K2023"])
    c_short = EligibilityConstraints(cohorts=["K23"])

    for p in (profile_23, profile_k23, profile_khoa):
        assert check_eligibility(p, c_k23).status == EligibilityStatus.ELIGIBLE
        assert check_eligibility(p, c_short).status == EligibilityStatus.ELIGIBLE

    assert check_eligibility(profile_24, c_k23).status == EligibilityStatus.INELIGIBLE
    assert check_eligibility(profile_none, c_k23).status == EligibilityStatus.UNKNOWN


def test_free_text_other_conditions_and_unparseable_cohorts_return_unknown() -> None:
    profile = make_profile(faculty_code="cntt", cohort="K2024")

    other = EligibilityConstraints(
        open_to_all_students=True,
        other_conditions="GPA >= 3.2",
    )
    res_other = check_eligibility(profile, other)
    assert res_other.status == EligibilityStatus.UNKNOWN
    assert "GPA >= 3.2" in " ".join(res_other.reasons_vi)

    free_cohort = EligibilityConstraints(cohorts=["sinh viên năm nhất"])
    assert check_eligibility(profile, free_cohort).status == EligibilityStatus.UNKNOWN


def test_ineligible_precedence_over_unknown_other_conditions() -> None:
    hoa = make_profile(faculty_code="hoa_hoc")
    constraints = EligibilityConstraints(
        faculty_codes=["cntt"],
        other_conditions="Có laptop cá nhân",
    )
    res = check_eligibility(hoa, constraints)
    assert res.status == EligibilityStatus.INELIGIBLE
