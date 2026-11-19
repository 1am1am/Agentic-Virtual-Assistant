"""Pipeline orchestration: extraction -> catalog -> verification tasks (T9.3).

Owner: M9 | Layer: L5 | Status: implemented (T9.3)
Private to this module: other modules must not import it (public entry: `service.process_raw_announcement`).
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §7
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

import app.modules.catalog.service as _catalog_service
import app.modules.extraction.service as _extraction_service
import app.modules.verification.service as _verification_service
from app.contracts.enums import (
    ExtractionStatus,
    FetchStatus,
    InputType,
    PipelineOutcomeKind,
    RawStatus,
)
from app.contracts.extraction import ExtractionResult
from app.contracts.ingestion import PipelineOutcome, RawAnnouncementDTO
from app.db import get_session_factory
from app.models.ingestion import RawAnnouncement
from app.modules.verification.tasks import plan_outcome_tasks_and_pipeline_outcome

logger = logging.getLogger(__name__)

_pipeline_session_factory_override: Callable[[], Session] | None = None
_extract_fn_override: Callable[[Session, RawAnnouncementDTO], ExtractionResult] | None = None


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


def _call_extract(db: Session, raw_dto: RawAnnouncementDTO) -> ExtractionResult:
    if _extract_fn_override is not None:
        return _extract_fn_override(db, raw_dto)
    extract_fn = getattr(_extraction_service, "extract", None)
    if callable(extract_fn):
        return extract_fn(db, raw_dto)
    return ExtractionResult(
        raw_announcement_id=raw_dto.id,
        extraction_run_id=None,
        prompt_version=_extraction_service.current_prompt_version(),
        status=ExtractionStatus.FAILED,
        is_activity=False,
        detection_reason=None,
        activities=[],
        error_message_vi="Dịch vụ trích xuất AI hiện chưa sẵn sàng. Vui lòng thử lại sau.",
    )


def process_raw_announcement_in_session(
    db: Session,
    raw_announcement_id: UUID,
) -> None:
    """Execute pipeline logic for `raw_announcement_id` inside `db` with per-activity SAVEPOINTs."""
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

    for norm_activity in extraction_res.activities:
        try:
            with db.begin_nested():
                upsert_outcome = _catalog_service.upsert_from_extraction(
                    db,
                    row.id,
                    norm_activity,
                    row.submitted_by,
                    row.url,
                )
                task_specs, pipe_outcome = plan_outcome_tasks_and_pipeline_outcome(
                    upsert_outcome,
                    list(norm_activity.uncertain_fields),
                )
                if row.submitted_by is not None:
                    for spec in task_specs:
                        _verification_service.create_task(
                            db,
                            row.submitted_by,
                            spec.type,
                            upsert_outcome.activity_id,
                            spec.payload,
                            candidate_activity_id=spec.candidate_activity_id,
                            raw_announcement_id=row.id,
                        )
            outcomes.append(pipe_outcome)
            handled_count += 1
        except Exception:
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
