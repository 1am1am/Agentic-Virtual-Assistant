"""Intake-year choices for the profile form: "K19" up to the newest intake (pure).

Owner: M8 | Layer: L4 | Status: implemented (2026-12-13)
Students pick their intake from a list instead of typing it. The list starts at K19 and gains one
entry each school year: a new intake joins on 1 September (the HK1 start, service._default_term_for),
so K27 appears on 2027-09-01. Older saved values ("2024", "K2024", "Khóa 2024") still read as K24.
"""

from __future__ import annotations

import re
from datetime import date

FIRST_INTAKE_YEAR = 2019
_INTAKE = re.compile(r"(?:(?:khóa|khoá|khoa)\s*)?(?:k\s*)?([0-9]{2}|20[0-9]{2})", re.IGNORECASE)


def newest_intake_year(today: date) -> int:
    """[pure] The newest intake on `today`: the year of the latest 1 September.

    >>> newest_intake_year(date(2026, 12, 13)), newest_intake_year(date(2027, 8, 31))
    (2026, 2026)
    >>> newest_intake_year(date(2027, 9, 1))
    2027
    """
    return today.year if (today.month, today.day) >= (9, 1) else today.year - 1


def cohort_options(today: date) -> list[str]:
    """[pure] "K19" ... the newest intake, oldest first.

    >>> cohort_options(date(2026, 12, 13))
    ['K19', 'K20', 'K21', 'K22', 'K23', 'K24', 'K25', 'K26']
    >>> cohort_options(date(2027, 9, 1))[-1]
    'K27'
    """
    last = max(newest_intake_year(today), FIRST_INTAKE_YEAR)
    return [f"K{year % 100:02d}" for year in range(FIRST_INTAKE_YEAR, last + 1)]


def as_option(value: str | None, today: date) -> str | None:
    """[pure] The list entry a saved or submitted intake stands for, or None if it is not one.

    >>> [as_option(v, date(2026, 12, 13)) for v in ["K24", "2024", "k 2024", "Khóa 24", " K19 "]]
    ['K24', 'K24', 'K24', 'K24', 'K19']
    >>> [as_option(v, date(2026, 12, 13)) for v in ["", None, "K18", "K27", "Khoa học", "0001"]]
    [None, None, None, None, None, None]
    """
    match = _INTAKE.fullmatch((value or "").strip())
    if not match:
        return None
    digits = match[1]
    year = int(digits) + (2000 if len(digits) == 2 else 0)
    option = f"K{year % 100:02d}"
    return option if option in cohort_options(today) else None
