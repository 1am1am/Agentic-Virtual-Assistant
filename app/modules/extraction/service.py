"""extract, normalize, parse_local_datetime, compute_confidence, uncertainty.

Owner: M2 | Layer: L2 | Status: partial (parse_local_datetime implemented; the rest needs T1.2/T1.6)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.3
Module doc: docs/modules/M02_AI_Extraction.md
"""

from datetime import date, datetime

from app.modules.extraction import dates


def parse_local_datetime(value: str, reference_date: date) -> tuple[datetime | None, bool, bool]:
    """[pure] Parse an LLM local date/time ("YYYY-MM-DD[THH:MM]", year may be "XXXX").

    Returns (UTC datetime or None, has_time, year_inferred). A missing year is inferred as the
    date closest to `reference_date` among those on or after `reference_date` - 30 days.

    >>> at, has_time, inferred = parse_local_datetime("XXXX-11-21", date(2026, 11, 12))
    >>> at.isoformat(), has_time, inferred
    ('2026-11-20T17:00:00+00:00', False, True)
    """
    return dates.parse_local_datetime(value, reference_date)
