"""Pure eligibility check comparing profile fields with extracted constraints (REC-01).

Owner: M7 | Layer: L6 | Status: implemented (T7.3)
Private to this module: ``service.check_eligibility`` re-exports the contract entrypoint.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

from app.contracts.enums import EligibilityStatus
from app.contracts.extraction import EligibilityConstraints
from app.contracts.profile import ProfileDTO
from app.contracts.recommendation import EligibilityResult

_FACULTIES_PATH = Path(__file__).resolve().parents[3] / "data" / "vocab" / "faculties.yaml"
_COHORT_RE = re.compile(r"^(?:kh[oó]a\s*)?(?:k\s*)?(?P<num>\d{2}|\d{4})$", re.IGNORECASE)


@lru_cache(maxsize=1)
def _faculty_names() -> dict[str, str]:
    raw = yaml.safe_load(_FACULTIES_PATH.read_text(encoding="utf-8")) or {}
    return {
        str(code): str(entry["name"])
        for code, entry in raw.items()
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }


def _normalize_cohort_year(raw: str | None) -> str | None:
    """Normalize year-based cohorts (``K23``, ``2023``, ``Khóa 24``) to ``KYYYY`` or ``None``."""
    if raw is None:
        return None
    text = " ".join(raw.strip().split())
    if not text:
        return None
    match = _COHORT_RE.match(text)
    if match is None:
        return None
    digits = match.group("num")
    if len(digits) == 2:
        return f"K20{digits}"
    return f"K{digits}"


def _check_faculty(
    profile: ProfileDTO,
    constraints: EligibilityConstraints,
    eligible_reasons: list[str],
    unknown_reasons: list[str],
    ineligible_reasons: list[str],
) -> None:
    names = _faculty_names()
    faculty_codes = [c.strip() for c in constraints.faculty_codes if c.strip()]
    unmapped = [u.strip() for u in constraints.unmapped_faculties if u.strip()]

    if faculty_codes:
        allowed_labels = [names.get(code, code) for code in faculty_codes]
        if profile.faculty_code is None:
            unknown_reasons.append(
                f"Dành cho sinh viên {', '.join(allowed_labels)}. Hãy cập nhật khoa trong hồ sơ."
            )
            return
        if profile.faculty_code in faculty_codes:
            label = names.get(profile.faculty_code, profile.faculty_code)
            eligible_reasons.append(f"Phù hợp đối tượng: {label}.")
            return
        if unmapped:
            unknown_reasons.append(f"Dành cho sinh viên {', '.join(allowed_labels + unmapped)}.")
            return
        ineligible_reasons.append(f"Chỉ dành cho sinh viên {', '.join(allowed_labels)}.")
        return

    if unmapped:
        unknown_reasons.append(f"Dành cho sinh viên {', '.join(unmapped)}.")


def _check_cohorts(
    profile: ProfileDTO,
    constraints: EligibilityConstraints,
    eligible_reasons: list[str],
    unknown_reasons: list[str],
    ineligible_reasons: list[str],
) -> None:
    cohorts = [c.strip() for c in constraints.cohorts if c.strip()]
    if not cohorts:
        return

    year_tokens: list[str] = []
    free_text_cohorts: list[str] = []
    for raw in cohorts:
        parsed = _normalize_cohort_year(raw)
        if parsed is not None:
            if parsed not in year_tokens:
                year_tokens.append(parsed)
        else:
            free_text_cohorts.append(raw)

    if year_tokens:
        if profile.cohort is None or not profile.cohort.strip():
            unknown_reasons.append(
                f"Dành cho khóa {', '.join(cohorts)}. Hãy cập nhật khóa học trong hồ sơ."
            )
            return
        student_year = _normalize_cohort_year(profile.cohort)
        if student_year is not None:
            if student_year in year_tokens:
                eligible_reasons.append(f"Phù hợp khóa {student_year}.")
                return
            if free_text_cohorts:
                unknown_reasons.append(
                    f"Dành cho {', '.join(cohorts)}. Hãy kiểm tra lại khóa học của bạn."
                )
                return
            ineligible_reasons.append(f"Chỉ dành cho khóa {', '.join(cohorts)}.")
            return
        if any(profile.cohort.strip().casefold() == raw.casefold() for raw in cohorts):
            eligible_reasons.append(f"Phù hợp khóa {profile.cohort.strip()}.")
            return
        unknown_reasons.append(
            f"Dành cho khóa {', '.join(cohorts)}. Hãy kiểm tra lại khóa học của bạn."
        )
        return

    # Purely free-text cohort restrictions (e.g., "sinh viên năm nhất") cannot be strictly rejected.
    unknown_reasons.append(f"Dành cho {', '.join(free_text_cohorts)}.")


def check_eligibility(
    profile: ProfileDTO, constraints: EligibilityConstraints
) -> EligibilityResult:
    """[pure] Compare student profile with activity eligibility constraints (REC-01)."""
    eligible_reasons: list[str] = []
    unknown_reasons: list[str] = []
    ineligible_reasons: list[str] = []

    _check_faculty(profile, constraints, eligible_reasons, unknown_reasons, ineligible_reasons)
    _check_cohorts(profile, constraints, eligible_reasons, unknown_reasons, ineligible_reasons)

    other = constraints.other_conditions.strip() if constraints.other_conditions else ""
    if other:
        if other.casefold().startswith("sinh viên trường "):
            other = "Dành cho sinh viên Trường " + other[len("sinh viên trường ") :]
        unknown_reasons.append(other if other.endswith((".", "!", "?", "…")) else other + ".")

    if ineligible_reasons:
        return EligibilityResult(
            status=EligibilityStatus.INELIGIBLE,
            reasons_vi=ineligible_reasons,
        )
    if unknown_reasons:
        return EligibilityResult(
            status=EligibilityStatus.UNKNOWN,
            reasons_vi=eligible_reasons + unknown_reasons,
        )
    if not eligible_reasons:
        if constraints.open_to_all_students is True:
            eligible_reasons.append("Mở cho toàn thể sinh viên.")
        else:
            eligible_reasons.append("Không có giới hạn đối tượng tham gia.")
    return EligibilityResult(
        status=EligibilityStatus.ELIGIBLE,
        reasons_vi=eligible_reasons,
    )
