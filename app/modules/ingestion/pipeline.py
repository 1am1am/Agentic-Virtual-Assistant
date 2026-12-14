"""Pipeline orchestration: extraction -> catalog -> verification tasks (T9.3).

Owner: M9 | Layer: L5 | Status: implemented (T9.3)
Private to this module: other modules must not import it (public entry: `service.process_raw_announcement`).
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §7
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

import app.core.errors as _core_errors
import app.modules.catalog.service as _catalog_service
import app.modules.extraction.service as _extraction_service
import app.modules.ingestion.registration_enrichment as _reg_enrichment
import app.modules.moderation.service as _moderation_service
import app.modules.verification.service as _verification_service
from app.config import get_settings
from app.contracts.activity import ActivityEdit, SessionEdit, UpsertOutcome
from app.contracts.common import UncertainField
from app.contracts.enums import (
    ActivityStatus,
    ConfidenceLevel,
    DuplicateDecision,
    ExtractionStatus,
    FetchStatus,
    InputType,
    NoticeKind,
    PipelineOutcomeKind,
    RawStatus,
    VerificationTaskType,
)
from app.contracts.extraction import ExtractionResult, NormalizedActivity
from app.contracts.ingestion import FetchResult, PipelineOutcome, RawAnnouncementDTO
from app.contracts.verification import VerificationPayload
from app.core import timeutil
from app.db import get_session_factory
from app.models.ingestion import RawAnnouncement

NoticeTargetNotFoundError: type[Exception] = getattr(
    _core_errors,
    "NoticeTargetNotFoundError",
    type("_FallbackNoticeTargetNotFoundError", (Exception,), {}),
)

logger = logging.getLogger(__name__)

_pipeline_session_factory_override: Callable[[], Session] | None = None
_extract_fn_override: Callable[[Session, RawAnnouncementDTO], ExtractionResult] | None = None
_registration_fetch_fn_override: Callable[[str], FetchResult] | None = None


def _bind_pipeline_runtime(
    *,
    session_factory: Callable[[], Session] | None = None,
    extract_fn: Callable[[Session, RawAnnouncementDTO], ExtractionResult] | None = None,
) -> None:
    """Bind custom session factory or extraction callable for isolated testing."""
    global _pipeline_session_factory_override, _extract_fn_override
    _pipeline_session_factory_override = session_factory
    _extract_fn_override = extract_fn


def _open_pipeline_session() -> Session:
    if _pipeline_session_factory_override is not None:
        return _pipeline_session_factory_override()
    return get_session_factory()()


def row_to_raw_dto(row: RawAnnouncement) -> RawAnnouncementDTO:
    """Convert a `RawAnnouncement` ORM row to `RawAnnouncementDTO`."""
    return RawAnnouncementDTO(
        id=row.id,
        input_type=InputType(row.input_type),
        submitted_by=row.submitted_by,
        url=row.url,
        raw_text=row.raw_text,
        content_hash=row.content_hash,
        reference_date=row.reference_date,
        fetch_status=FetchStatus(row.fetch_status),
        status=RawStatus(row.status),
    )


@dataclass(frozen=True)
class PlannedTaskSpec:
    """Pure specification of a verification task to create from an `UpsertOutcome`."""

    type: VerificationTaskType
    payload: VerificationPayload
    candidate_activity_id: UUID | None = None


def _build_notice_edit_from_normalized(
    norm_activity: NormalizedActivity | None,
    notice_kind: NoticeKind,
) -> ActivityEdit | None:
    """[pure] Build `VerificationPayload.notice_edit` from a postponement notice's new schedule (1.3.1)."""
    if norm_activity is None or notice_kind not in (NoticeKind.POSTPONED, NoticeKind.UNCLEAR):
        return None
    kwargs: dict[str, Any] = {}
    if norm_activity.start_at is not None:
        kwargs["start_at"] = norm_activity.start_at
        kwargs["start_has_time"] = norm_activity.start_has_time
    if norm_activity.end_at is not None:
        kwargs["end_at"] = norm_activity.end_at
    if norm_activity.sessions:
        kwargs["sessions"] = [
            SessionEdit(
                label=s.label,
                start_at=s.start_at,
                start_has_time=s.start_has_time,
                end_at=s.end_at,
                location_text=s.location_text,
            )
            for s in norm_activity.sessions
        ]
    return ActivityEdit(**kwargs) if kwargs else None


def plan_outcome_tasks_and_pipeline_outcome(
    outcome: UpsertOutcome,
    uncertain_fields: list[UncertainField],
    norm_activity: NormalizedActivity | None = None,
) -> tuple[list[PlannedTaskSpec], PipelineOutcome]:
    """[pure] Map a catalog `UpsertOutcome` and extracted `uncertain_fields` to tasks and `PipelineOutcome`."""
    specs: list[PlannedTaskSpec] = []

    if not outcome.created and (
        getattr(outcome, "activity_id", None) is None
        or bool(getattr(outcome, "notice_target_missing", False))
    ):
        return (
            specs,
            PipelineOutcome(
                kind=PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND,
                activity_id=None,
                message_vi="Không tìm thấy hoạt động gốc trong danh mục để áp dụng thông báo hủy/hoãn.",
            ),
        )

    if outcome.created:
        if outcome.status == ActivityStatus.PENDING_REVIEW and (
            outcome.decision == DuplicateDecision.POSSIBLE
            or outcome.candidate_activity_id is not None
        ):
            return (
                specs,
                PipelineOutcome(
                    kind=PipelineOutcomeKind.PENDING_REVIEW,
                    activity_id=outcome.activity_id,
                    message_vi="Phát hiện hoạt động có thể trùng lặp; đã chuyển sang hàng đợi quản trị viên duyệt.",
                ),
            )
        if (
            outcome.decision == DuplicateDecision.POSSIBLE
            or outcome.candidate_activity_id is not None
        ):
            specs.append(
                PlannedTaskSpec(
                    type=VerificationTaskType.POSSIBLE_DUPLICATE,
                    payload=VerificationPayload(similarity=outcome.similarity),
                    candidate_activity_id=outcome.candidate_activity_id,
                )
            )
            if uncertain_fields:
                specs.append(
                    PlannedTaskSpec(
                        type=VerificationTaskType.UNCERTAIN_FIELDS,
                        payload=VerificationPayload(uncertain_fields=list(uncertain_fields)),
                    )
                )
            return (
                specs,
                PipelineOutcome(
                    kind=PipelineOutcomeKind.NEEDS_CONFIRMATION,
                    activity_id=outcome.activity_id,
                    message_vi="Phát hiện hoạt động có thể trùng lặp, cần bạn kiểm tra và xác nhận.",
                ),
            )

        if outcome.status == ActivityStatus.PENDING_CONFIRMATION or outcome.needs_user_confirmation:
            specs.append(
                PlannedTaskSpec(
                    type=VerificationTaskType.UNCERTAIN_FIELDS,
                    payload=VerificationPayload(uncertain_fields=list(uncertain_fields)),
                )
            )
            return (
                specs,
                PipelineOutcome(
                    kind=PipelineOutcomeKind.NEEDS_CONFIRMATION,
                    activity_id=outcome.activity_id,
                    message_vi="Hoạt động có thông tin chưa chắc chắn cần bạn kiểm tra và xác nhận.",
                ),
            )

        if outcome.status == ActivityStatus.PENDING_REVIEW:
            return (
                specs,
                PipelineOutcome(
                    kind=PipelineOutcomeKind.PENDING_REVIEW,
                    activity_id=outcome.activity_id,
                    message_vi="Đã tiếp nhận thông báo và chuyển sang hàng đợi quản trị viên duyệt.",
                ),
            )

        return (
            specs,
            PipelineOutcome(
                kind=PipelineOutcomeKind.CREATED_PUBLISHED,
                activity_id=outcome.activity_id,
                message_vi="Đã tạo và công bố hoạt động thành công.",
            ),
        )

    if outcome.status == ActivityStatus.PENDING_REVIEW:
        return (
            specs,
            PipelineOutcome(
                kind=PipelineOutcomeKind.PENDING_REVIEW,
                activity_id=outcome.activity_id,
                message_vi="Đã ghi nhận thông báo bổ sung cho hoạt động đang chờ quản trị viên duyệt.",
            ),
        )

    if outcome.conflicts or outcome.cancellation_conflict or outcome.needs_user_confirmation:
        if outcome.cancellation_conflict:
            extracted_kind = (
                norm_activity.notice.kind
                if norm_activity is not None and norm_activity.notice.kind != NoticeKind.NONE
                else NoticeKind.UNCLEAR
            )
            notice_target_ids = list(getattr(outcome, "notice_target_ids", []) or [])
            notice_edit = _build_notice_edit_from_normalized(norm_activity, extracted_kind)
            payload = VerificationPayload(
                conflicts=list(outcome.conflicts),
                cancellation=True,
                notice_kind=extracted_kind,
                notice_target_ids=notice_target_ids,
                notice_edit=notice_edit,
            )
        else:
            payload = VerificationPayload(
                conflicts=list(outcome.conflicts),
                cancellation=False,
            )
        specs.append(
            PlannedTaskSpec(
                type=VerificationTaskType.CONFLICTING_UPDATE,
                payload=payload,
                candidate_activity_id=outcome.candidate_activity_id,
            )
        )
        return (
            specs,
            PipelineOutcome(
                kind=PipelineOutcomeKind.MERGED_NEEDS_CONFIRMATION,
                activity_id=outcome.activity_id,
                message_vi="Phát hiện thông tin cập nhật khác với hoạt động đã có, cần bạn xác nhận.",
            ),
        )

    return (
        specs,
        PipelineOutcome(
            kind=PipelineOutcomeKind.MERGED,
            activity_id=outcome.activity_id,
            message_vi="Hoạt động này đã có",
        ),
    )


def _prompt_version_for_submitter(user_id: UUID | None) -> str:
    """Version eligible for content-hash reuse under the submitter's configuration."""
    return (
        get_settings().jev_canary_prompt_version(user_id)
        or _extraction_service.current_prompt_version()
    )


def _call_extract(db: Session, raw_dto: RawAnnouncementDTO) -> ExtractionResult:
    if _extract_fn_override is not None:
        return _extract_fn_override(db, raw_dto)
    extract_fn = getattr(_extraction_service, "extract", None)
    if callable(extract_fn):
        return extract_fn(db, raw_dto)
    return ExtractionResult(
        raw_announcement_id=raw_dto.id,
        extraction_run_id=None,
        prompt_version=_prompt_version_for_submitter(raw_dto.submitted_by),
        status=ExtractionStatus.FAILED,
        is_activity=False,
        detection_reason=None,
        activities=[],
        error_message_vi="Dịch vụ trích xuất AI hiện chưa sẵn sàng. Vui lòng thử lại sau.",
    )


def _supports_batch_activity_count(fn: Callable[..., Any]) -> bool:
    """Return True if `fn` accepts `batch_activity_count` (explicitly or via `**kwargs`)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    params = sig.parameters
    if "batch_activity_count" in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _call_upsert_from_extraction(
    db: Session,
    raw_id: UUID,
    norm_activity: NormalizedActivity,
    submitted_by: UUID | None,
    url: str | None,
    *,
    batch_activity_count: int,
) -> UpsertOutcome:
    """Invoke M6 `upsert_from_extraction`, forwarding `batch_activity_count` when supported (B01)."""
    upsert_fn: Callable[..., Any] = _catalog_service.upsert_from_extraction
    if _supports_batch_activity_count(upsert_fn):
        return upsert_fn(
            db,
            raw_id,
            norm_activity,
            submitted_by,
            url,
            batch_activity_count=batch_activity_count,
        )
    return upsert_fn(
        db,
        raw_id,
        norm_activity,
        submitted_by,
        url,
    )


# --- auto-publish of articles fetched from the school's pages (ING-03 option B) ----------------

_CONFIDENCE_RANK = {ConfidenceLevel.LOW: 0, ConfidenceLevel.MEDIUM: 1, ConfidenceLevel.HIGH: 2}
_CONFIDENCE_VI = {
    ConfidenceLevel.LOW: "thấp",
    ConfidenceLevel.MEDIUM: "trung bình",
    ConfidenceLevel.HIGH: "cao",
}
AUTO_SKIP_PREFIX_VI = "Không tự đăng: "
AUTO_SKIP_CANCEL_VI = "Thông báo hủy hoặc dời lịch cần người xác nhận."
AUTO_SKIP_PAST_VI = "Hoạt động đã diễn ra."
AUTO_SKIP_LOW_CONFIDENCE_VI = "AI chưa đủ tự tin"


@dataclass(frozen=True)
class AutoPublishPolicy:
    """Rule for an article the app fetched itself (no submitter): publish from ``min_confidence``."""

    min_confidence: ConfidenceLevel = ConfidenceLevel.MEDIUM
    route_low_to_moderation: bool = True


def auto_publish_refusal_vi(
    norm: NormalizedActivity, policy: AutoPublishPolicy, now: datetime
) -> str | None:
    """[pure] Why an activity without a submitter is skipped altogether (Vietnamese), or None.

    Python decides from the extraction output (AGENTS.md §4.1): the confidence level computed by
    M2, the notice kind and the dates. A past event is refused when the LLM says so or when its end
    (or start, or registration deadline when start is absent) is before ``now``. When
    ``policy.route_low_to_moderation`` is True, activities below ``policy.min_confidence`` are NOT
    refused here: the pipeline routes them into ``PENDING_REVIEW`` for admin moderation.

    >>> from datetime import UTC, datetime
    >>> from app.contracts.extraction import NormalizedActivity
    >>> base = dict(title="Hội thảo", summary=None, organizer=None, format=None,
    ...     location_text=None, campus_code=None, online_platform=None, start_at=None,
    ...     start_has_time=False, end_at=None, sessions=[], attendance_requirement="unknown",
    ...     registration_url=None, registration_deadline=None, eligibility={}, roles_offered=[],
    ...     required_evidence=None, tags=[], explicit_drl=[], is_past_event=False,
    ...     is_cancellation_notice=False, year_inferred=False, missing_fields=[], warnings=[],
    ...     uncertain_fields=[], needs_user_confirmation=True, field_evidence={})
    >>> now = datetime(2026, 11, 27, tzinfo=UTC)
    >>> medium = NormalizedActivity(confidence_level="medium", **base)
    >>> auto_publish_refusal_vi(medium, AutoPublishPolicy(), now) is None
    True
    >>> low = NormalizedActivity(confidence_level="low", **base)
    >>> auto_publish_refusal_vi(low, AutoPublishPolicy(route_low_to_moderation=False), now)
    'AI chưa đủ tự tin (mức thấp).'
    >>> auto_publish_refusal_vi(low, AutoPublishPolicy(), now) is None
    True
    """
    if norm.notice.kind != NoticeKind.NONE or norm.is_cancellation_notice:
        return AUTO_SKIP_CANCEL_VI
    last_moment = norm.end_at or norm.start_at or norm.registration_deadline
    if norm.is_past_event or (last_moment is not None and last_moment < now):
        return AUTO_SKIP_PAST_VI
    if (
        not policy.route_low_to_moderation
        and _CONFIDENCE_RANK[norm.confidence_level] < _CONFIDENCE_RANK[policy.min_confidence]
    ):
        return f"{AUTO_SKIP_LOW_CONFIDENCE_VI} (mức {_CONFIDENCE_VI[norm.confidence_level]})."
    return None


def process_raw_announcement_in_session(
    db: Session,
    raw_announcement_id: UUID,
    *,
    auto_publish: AutoPublishPolicy | None = None,
) -> None:
    """Execute pipeline logic for `raw_announcement_id` inside `db` with per-activity SAVEPOINTs.

    `auto_publish` is given only for an article the app fetched itself (ING-03 option B, no
    submitter): each activity is either refused (outcome FAILED with a "Không tự đăng: …" reason,
    nothing stored) or sent to the catalog with `needs_user_confirmation=False`.
    """
    row = db.scalars(
        select(RawAnnouncement).where(RawAnnouncement.id == raw_announcement_id)
    ).first()
    if row is None:
        return

    # Idempotency: if already done, do not re-process (M09 §7, IO-49).
    if row.status == RawStatus.DONE.value:
        return

    if not row.raw_text or row.fetch_status not in (
        FetchStatus.OK.value,
        FetchStatus.NOT_APPLICABLE.value,
    ):
        row.status = RawStatus.FAILED.value
        if not row.outcome:
            row.outcome = [
                PipelineOutcome(
                    kind=PipelineOutcomeKind.FAILED,
                    activity_id=None,
                    message_vi=row.fetch_error or "Không có nội dung văn bản để xử lý.",
                ).model_dump(mode="json")
            ]
        db.flush()
        return

    row.status = RawStatus.PROCESSING.value
    db.flush()

    raw_dto = row_to_raw_dto(row)
    if raw_dto.raw_text and (
        _registration_fetch_fn_override is not None or get_settings().llm_mode == "real"
    ):
        enriched_text = _reg_enrichment.enrich_text_with_registration_page(
            raw_dto.raw_text,
            source_url=raw_dto.url,
            fetch_fn=_registration_fetch_fn_override,
        )
        if enriched_text != raw_dto.raw_text:
            raw_dto = raw_dto.model_copy(update={"raw_text": enriched_text})
    try:
        extraction_res = _call_extract(db, raw_dto)
    except Exception:
        logger.exception("Extraction raised unexpected error for raw_id=%s", row.id)
        row.status = RawStatus.FAILED.value
        row.outcome = [
            PipelineOutcome(
                kind=PipelineOutcomeKind.FAILED,
                activity_id=None,
                message_vi="Đã xảy ra lỗi khi trích xuất thông báo. Vui lòng thử lại.",
            ).model_dump(mode="json")
        ]
        db.flush()
        return

    row.extraction_prompt_version = extraction_res.prompt_version

    if extraction_res.status == ExtractionStatus.NOT_ACTIVITY or not extraction_res.is_activity:
        if extraction_res.status in (ExtractionStatus.FAILED, ExtractionStatus.INVALID):
            row.status = RawStatus.FAILED.value
            row.outcome = [
                PipelineOutcome(
                    kind=PipelineOutcomeKind.FAILED,
                    activity_id=None,
                    message_vi=extraction_res.error_message_vi
                    or "Không thể trích xuất thông tin hoạt động. Vui lòng thử lại.",
                ).model_dump(mode="json")
            ]
        else:
            row.status = RawStatus.DONE.value
            row.outcome = [
                PipelineOutcome(
                    kind=PipelineOutcomeKind.NOT_ACTIVITY,
                    activity_id=None,
                    message_vi=extraction_res.detection_reason
                    or "Nội dung này không phải là thông báo hoạt động sinh viên.",
                ).model_dump(mode="json")
            ]
        db.flush()
        return

    if (
        extraction_res.status in (ExtractionStatus.FAILED, ExtractionStatus.INVALID)
        or not extraction_res.activities
    ):
        row.status = RawStatus.FAILED.value
        row.outcome = [
            PipelineOutcome(
                kind=PipelineOutcomeKind.FAILED,
                activity_id=None,
                message_vi=extraction_res.error_message_vi
                or "Không tìm thấy thông tin hoạt động hợp lệ trong thông báo.",
            ).model_dump(mode="json")
        ]
        db.flush()
        return

    outcomes: list[PipelineOutcome] = []
    handled_count = 0
    batch_activity_count = len(extraction_res.activities)

    for norm_activity in extraction_res.activities:
        below_min_confidence = False
        if auto_publish is not None:
            refusal = auto_publish_refusal_vi(norm_activity, auto_publish, timeutil.now())
            if refusal is not None:
                outcomes.append(
                    PipelineOutcome(
                        kind=PipelineOutcomeKind.FAILED,
                        activity_id=None,
                        message_vi=AUTO_SKIP_PREFIX_VI + refusal,
                    )
                )
                handled_count += 1
                continue
            below_min_confidence = (
                _CONFIDENCE_RANK[norm_activity.confidence_level]
                < _CONFIDENCE_RANK[auto_publish.min_confidence]
            )
            norm_activity = norm_activity.model_copy(update={"needs_user_confirmation": False})
        try:
            with db.begin_nested():
                upsert_outcome = _call_upsert_from_extraction(
                    db,
                    row.id,
                    norm_activity,
                    row.submitted_by,
                    row.url,
                    batch_activity_count=batch_activity_count,
                )
                hold_for_review = auto_publish is not None and (
                    below_min_confidence or upsert_outcome.decision == DuplicateDecision.POSSIBLE
                )
                if hold_for_review:
                    if (
                        upsert_outcome.activity_id is not None
                        and upsert_outcome.created
                        and upsert_outcome.status == ActivityStatus.PUBLISHED
                        and callable(getattr(_catalog_service, "moderate_activity_status", None))
                    ):
                        _catalog_service.moderate_activity_status(
                            db,
                            None,
                            upsert_outcome.activity_id,
                            ActivityStatus.PENDING_REVIEW,
                            note_vi=None,
                            emit_published_event=False,
                        )
                        upsert_outcome = upsert_outcome.model_copy(
                            update={"status": ActivityStatus.PENDING_REVIEW}
                        )
                elif (
                    upsert_outcome.activity_id is not None
                    and (
                        upsert_outcome.created
                        or upsert_outcome.status == ActivityStatus.PENDING_REVIEW
                    )
                    and upsert_outcome.status
                    in (ActivityStatus.PUBLISHED, ActivityStatus.PENDING_REVIEW)
                    and callable(getattr(_catalog_service, "get_activity_for_admin", None))
                    and callable(getattr(_catalog_service, "moderate_activity_status", None))
                    and (
                        getattr(_catalog_service, "_is_moderation_ready", None) is None
                        or _catalog_service._is_moderation_ready()
                    )
                ):
                    moderated_status = _moderation_service.evaluate_submission_moderation(
                        db,
                        upsert_outcome.activity_id,
                        # Plan 4B: a pushed post is moderated as its source (per_source_mode).
                        source_kind=row.source or row.input_type,
                        is_new_submission=upsert_outcome.created,
                    )
                    upsert_outcome = upsert_outcome.model_copy(update={"status": moderated_status})
                task_specs, pipe_outcome = plan_outcome_tasks_and_pipeline_outcome(
                    upsert_outcome,
                    list(norm_activity.uncertain_fields),
                    norm_activity=norm_activity,
                )
                # Privacy guard (Plan 4A): if a non-owner merged into another user's PENDING_REVIEW
                # activity, do not expose that foreign pending activity_id in the outcome link.
                if (
                    pipe_outcome.kind == PipelineOutcomeKind.PENDING_REVIEW
                    and not upsert_outcome.created
                    and pipe_outcome.activity_id is not None
                    and callable(getattr(_catalog_service, "get_activity_for_admin", None))
                ):
                    pending_act = _catalog_service.get_activity_for_admin(
                        db, pipe_outcome.activity_id
                    )
                    if row.submitted_by is None or pending_act.created_by != row.submitted_by:
                        pipe_outcome = pipe_outcome.model_copy(update={"activity_id": None})
                target_activity_id = getattr(upsert_outcome, "activity_id", None)
                if row.submitted_by is not None and target_activity_id is not None:
                    for spec in task_specs:
                        _verification_service.create_task(
                            db,
                            row.submitted_by,
                            spec.type,
                            target_activity_id,
                            spec.payload,
                            candidate_activity_id=spec.candidate_activity_id,
                            raw_announcement_id=row.id,
                        )
            outcomes.append(pipe_outcome)
            handled_count += 1
        except NoticeTargetNotFoundError as exc:
            outcomes.append(
                PipelineOutcome(
                    kind=PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND,
                    activity_id=None,
                    message_vi=getattr(
                        exc,
                        "message_vi",
                        "Không tìm thấy hoạt động gốc trong danh mục để áp dụng thông báo hủy/hoãn.",
                    ),
                )
            )
            handled_count += 1
        except Exception as exc:
            if getattr(exc, "code", None) == "NOTICE_TARGET_NOT_FOUND":
                outcomes.append(
                    PipelineOutcome(
                        kind=PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND,
                        activity_id=None,
                        message_vi=getattr(
                            exc,
                            "message_vi",
                            "Không tìm thấy hoạt động gốc trong danh mục để áp dụng thông báo hủy/hoãn.",
                        ),
                    )
                )
                handled_count += 1
                continue
            logger.exception(
                "Failed processing extracted activity in SAVEPOINT for raw_id=%s",
                row.id,
            )
            outcomes.append(
                PipelineOutcome(
                    kind=PipelineOutcomeKind.FAILED,
                    activity_id=None,
                    message_vi="Không thể lưu hoạt động này do lỗi hệ thống.",
                )
            )

    row.outcome = [o.model_dump(mode="json") for o in outcomes]
    row.status = RawStatus.DONE.value if handled_count > 0 else RawStatus.FAILED.value
    db.flush()


def process_raw_announcement(raw_announcement_id: UUID) -> None:
    """[background] Process a raw announcement in its own session (idempotent, one SAVEPOINT per activity)."""
    try:
        with _open_pipeline_session() as db:
            process_raw_announcement_in_session(db, raw_announcement_id)
            db.commit()
    except Exception:
        logger.exception(
            "process_raw_announcement failed for raw_announcement_id=%s",
            raw_announcement_id,
        )
