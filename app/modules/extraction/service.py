"""extract, normalize, parse_local_datetime, compute_confidence, uncertainty.

Owner: M2 | Layer: L2 | Status: partial (pure functions implemented; extract needs the gateway, T1.6)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.3
Module doc: docs/modules/M02_AI_Extraction.md
"""

from datetime import date, datetime

from app.contracts.common import UncertainField
from app.contracts.drl import RegulationDTO
from app.contracts.enums import ConfidenceLevel, UncertaintyCode
from app.contracts.extraction import ExtractionOutputLLM, NormalizedActivity
from app.modules.extraction import dates, prompt
from app.modules.extraction import normalize as normalize_module
from app.modules.extraction.confidence import ActivityFacts, confidence_level
from app.modules.extraction.uncertainty import needs_user_confirmation, uncertain_fields

_REGULATION_CODES = frozenset(
    {UncertaintyCode.POINTS_OVER_CATEGORY_MAX, UncertaintyCode.CATEGORY_UNMAPPED}
)


def parse_local_datetime(value: str, reference_date: date) -> tuple[datetime | None, bool, bool]:
    """[pure] Parse an LLM local date/time ("YYYY-MM-DD[THH:MM]", year may be "XXXX").

    Returns (UTC datetime or None, has_time, year_inferred). A missing year is inferred as the
    date closest to `reference_date` among those on or after `reference_date` - 30 days.

    >>> at, has_time, inferred = parse_local_datetime("XXXX-11-21", date(2026, 11, 12))
    >>> at.isoformat(), has_time, inferred
    ('2026-11-20T17:00:00+00:00', False, True)
    """
    return dates.parse_local_datetime(value, reference_date)


def current_prompt_version() -> str:
    """[pure] Version of the extraction prompt in use, e.g. "extraction/v1".

    >>> current_prompt_version()
    'extraction/v1'
    """
    return prompt.PROMPT_VERSION


def normalize(
    output: ExtractionOutputLLM,
    source_text: str,
    reference_date: date,
    regulation: RegulationDTO | None,
) -> list[NormalizedActivity]:
    """[pure] Validated, normalized activities of one Gemini output (M02 §7 step 4).

    [] for a non-activity; at most 5 activities; activities without a title are skipped. Every
    field reference uses `ActivityField`; uncertain values are listed in `uncertain_fields`.
    `regulation` (the active one, public data) enables the explicit-points check of M4.
    """
    return normalize_module.normalize(output, source_text, reference_date, regulation)


def _facts(a: NormalizedActivity) -> ActivityFacts:
    return ActivityFacts(
        has_title=bool(a.title),
        start_date_known=a.start_at is not None,
        start_has_time=a.start_has_time,
        format=a.format,
        location_known=a.location_text is not None or a.campus_code is not None,
        year_inferred=a.year_inferred,
    )


def compute_confidence(a: NormalizedActivity) -> ConfidenceLevel:
    """[pure] Confidence computed from the activity's values and warnings (spec §6.6.3)."""
    return confidence_level(_facts(a), a.warnings)


def uncertainty(a: NormalizedActivity) -> tuple[list[UncertainField], bool]:
    """[pure] (uncertain fields with Vietnamese reasons, needs_user_confirmation) of an activity.

    Regulation findings already stored on the activity (points over max, unmapped category) are
    kept, because they cannot be recomputed without the regulation.
    """
    kept = [u for u in a.uncertain_fields if u.code in _REGULATION_CODES]
    found = uncertain_fields(_facts(a), a.warnings, kept)
    return found, needs_user_confirmation(compute_confidence(a), found)
