"""extract, normalize, parse_local_datetime, compute_confidence, uncertainty.

Owner: M2 | Layer: L2 | Status: implemented (T2.5)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.3
Module doc: docs/modules/M02_AI_Extraction.md
"""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.contracts.common import UncertainField
from app.contracts.drl import RegulationDTO
from app.contracts.enums import (
    ConfidenceLevel,
    ExtractionStatus,
    LLMPurpose,
    UncertaintyCode,
    WarningCode,
)
from app.contracts.extraction import ExtractionOutputLLM, ExtractionResult, NormalizedActivity
from app.contracts.ingestion import RawAnnouncementDTO
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError
from app.llm import gateway
from app.llm.prompts import load_prompt, render_user
from app.models.extraction import ExtractionRun
from app.modules.drl import regulation as drl_regulation
from app.modules.extraction import dates, jev, prompt, validate
from app.modules.extraction import normalize as normalize_module
from app.modules.extraction.confidence import ActivityFacts, confidence_level
from app.modules.extraction.messages import warning
from app.modules.extraction.uncertainty import needs_user_confirmation, uncertain_fields

_AI_ERROR_VI = "Hệ thống AI đang bận, vui lòng thử lại sau."
AI_BUSY_VI = _AI_ERROR_VI  # public: ingestion retries a Facebook post only for this reason
# The model said "activity" but no activity survived normalization (for example no title among the
# candidates): the same input gives the same cached answer, so this is not a transient error.
_NO_ACTIVITY_NAME_VI = (
    "AI nhận ra đây là thông báo hoạt động nhưng không xác định được tên hoạt động."
)
_REGULATION_CODES = frozenset(
    {UncertaintyCode.POINTS_OVER_CATEGORY_MAX, UncertaintyCode.CATEGORY_UNMAPPED}
)


def extract(db: Session, raw: RawAnnouncementDTO) -> ExtractionResult:
    """[service] Extract one announcement and append its run in the caller's transaction."""
    settings = _settings_for_submitter(get_settings(), raw.submitted_by)
    version = _prompt_version(settings)
    content = prompt.prepare_content(raw.raw_text or "")
    warnings = [warning(None, WarningCode.TEXT_TRUNCATED)] if content.truncated else []
    status = ExtractionStatus.INVALID
    output: ExtractionOutputLLM | None = None
    activities: list[NormalizedActivity] = []
    latency_ms: int | None = None
    error_message_vi: str | None = _AI_ERROR_VI

    if content.source_text:
        try:
            if settings.extraction_provider == "jev":
                answer = jev.extract(
                    content.source_text, raw.reference_date, settings, truncated=content.truncated
                )
            else:
                template = load_prompt(LLMPurpose.EXTRACTION, version)
                user_content = render_user(
                    template, reference_date=raw.reference_date.isoformat(), content=content.content
                )
                answer = gateway.generate_structured(
                    purpose=LLMPurpose.EXTRACTION,
                    prompt_version=version,
                    system_instruction=template.system,
                    user_content=user_content,
                    schema=ExtractionOutputLLM,
                )
        except LLMUnavailableError:
            status = ExtractionStatus.FAILED
        except LLMOutputInvalidError:
            pass  # The default outcome is invalid with no validated payload.
        else:
            output = answer.value
            model_id = answer.model_id
            latency_ms = answer.latency_ms
            if output.is_activity:
                regulation = drl_regulation.get_active_regulation(db)
                activities, warnings = normalize_module.normalize_with_warnings(
                    output,
                    content.source_text,
                    raw.reference_date,
                    regulation,
                    input_warnings=warnings,
                    include_candidate_ambiguities=settings.extraction_provider == "jev",
                )
                if activities:
                    status = ExtractionStatus.OK
                    error_message_vi = None
                else:
                    error_message_vi = _NO_ACTIVITY_NAME_VI
            else:
                status = ExtractionStatus.NOT_ACTIVITY
                error_message_vi = None
    else:
        error_message_vi = "Thông báo không có nội dung để trích xuất."

    if output is None:
        # Gateway exceptions carry no result metadata. Record the configured model for this attempt.
        configured_model = (
            settings.typesafe_model
            if settings.extraction_provider == "jev"
            else settings.gemini_model
        )
        model_id = "fake" if settings.llm_mode == "fake" else configured_model or "unconfigured"
    run = ExtractionRun(
        raw_announcement_id=raw.id,
        model_id=model_id,
        prompt_version=version,
        status=status.value,
        output_json=output.model_dump(mode="json") if output is not None else None,
        normalized_json=[activity.model_dump(mode="json") for activity in activities],
        warnings=[item.model_dump(mode="json") for item in warnings],
        latency_ms=latency_ms,
    )
    db.add(run)
    db.flush()
    return ExtractionResult(
        raw_announcement_id=raw.id,
        extraction_run_id=run.id,
        prompt_version=version,
        status=status,
        is_activity=output.is_activity if output is not None else False,
        detection_reason=validate.clean_text(output.detection_reason)
        if output is not None
        else None,
        activities=activities,
        error_message_vi=error_message_vi,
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
    """[pure] Version of the extraction prompt selected by the module.

    >>> current_prompt_version()
    'extraction/v7'
    """
    return _prompt_version(get_settings())


def _settings_for_submitter(settings: Settings, user_id: UUID | None) -> Settings:
    """Select the reviewed Jev v23 canary locally, using only the submitter ID."""
    if settings.jev_canary_prompt_version(user_id) is not None:
        return settings.model_copy(
            update={"extraction_provider": "jev", "jev_gemini_assist": False}
        )
    return settings


def _prompt_version(settings: Settings) -> str:
    if settings.extraction_provider == "jev":
        return jev.prompt_version(settings.jev_gemini_assist)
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
