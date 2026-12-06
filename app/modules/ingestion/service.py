"""submit_text, submit_url, submit_poster, refetch_activity_source, get_submission, get_raw_text, fetch_url, process_raw_announcement.

Owner: M9 | Layer: L5 | Status: implemented (T9.1, T9.2, T9.3, T9.6, T9.9)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.2; docs/handoff/Module_IO_Rules.md §10.9
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

import app.modules.catalog.service as _catalog_service
import app.modules.extraction.service as _extraction_service
import app.modules.moderation.service as _moderation_service
from app.contracts.enums import (
    ActivityStatus,
    FetchStatus,
    InputType,
    PipelineOutcomeKind,
    RawStatus,
)
from app.contracts.ingestion import (
    FetchResult,
    PipelineOutcome,
    SubmissionDTO,
)
from app.models.ingestion import RawAnnouncement
from app.modules.ingestion import fetcher as _fetcher_mod
from app.modules.ingestion import pipeline as _pipeline_mod
from app.modules.ingestion import poster as _poster_mod
from app.modules.ingestion.content import (
    NotFoundError,
    ValidationError,
    compute_content_hash,
    current_utc_now,
    local_today_date,
    normalize_and_validate_text,
    parse_form_datetime,
    raise_app_error,
    row_to_submission_dto,
)
from app.modules.ingestion.ssrf import canonicalize_input_url

__all__ = [
    "submit_text",
    "submit_url",
    "submit_poster",
    "refetch_activity_source",
    "get_submission",
    "get_raw_text",
    "fetch_url",
    "parse_form_datetime",
    "process_raw_announcement",
]

_pipeline_scheduler: Callable[[UUID], None] | None = None


def _bind_pipeline_scheduler(scheduler: Callable[[UUID], None] | None) -> None:
    """Bind an optional post-commit callback to schedule `process_raw_announcement`."""
    global _pipeline_scheduler
    _pipeline_scheduler = scheduler


def _schedule_pipeline(raw_id: UUID) -> None:
    if _pipeline_scheduler is not None:
        _pipeline_scheduler(raw_id)


def _find_reusable_done_raw(
    db: Session,
    content_hash: str,
    current_prompt_ver: str,
) -> list[UUID] | None:
    """Check if an identical `content_hash` was already processed (`status=done`) with `current_prompt_ver`."""
    stmt = (
        select(RawAnnouncement)
        .where(
            RawAnnouncement.content_hash == content_hash,
            RawAnnouncement.status == RawStatus.DONE.value,
            RawAnnouncement.extraction_prompt_version == current_prompt_ver,
        )
        .order_by(RawAnnouncement.created_at.desc())
    )
    prev_rows = list(db.scalars(stmt).all())
    for prev in prev_rows:
        linked_ids: list[UUID] = []
        for item in prev.outcome or []:
            data = item.model_dump(mode="json") if isinstance(item, PipelineOutcome) else item
            if isinstance(data, dict) and data.get("activity_id"):
                try:
                    linked_ids.append(UUID(str(data["activity_id"])))
                except ValueError:
                    continue
        if linked_ids:
            return linked_ids
    return None


def _create_reused_previous_submission(
    db: Session,
    *,
    input_type: InputType,
    user_id: UUID,
    canonical_url: str | None,
    normalized_text: str,
    content_hash: str,
    reference_date: object,
    fetch_status: FetchStatus,
    prompt_version: str,
    linked_activity_ids: list[UUID],
) -> SubmissionDTO:
    outcomes = [
        PipelineOutcome(
            kind=PipelineOutcomeKind.REUSED_PREVIOUS,
            activity_id=aid,
            message_vi="Đã tái sử dụng kết quả trích xuất từ thông báo trùng nội dung trước đó.",
        )
        for aid in linked_activity_ids
    ]
    new_row = RawAnnouncement(
        id=uuid4(),
        input_type=input_type.value,
        submitted_by=user_id,
        url=canonical_url,
        raw_text=normalized_text,
        content_hash=content_hash,
        reference_date=reference_date,  # type: ignore[arg-type]
        extraction_prompt_version=prompt_version,
        fetch_status=fetch_status.value,
        fetch_error=None,
        status=RawStatus.DONE.value,
        outcome=[o.model_dump(mode="json") for o in outcomes],
        created_at=current_utc_now(),
    )
    db.add(new_row)
    db.flush()

    updated_outcomes: list[PipelineOutcome] = []
    for aid in linked_activity_ids:
        with contextlib.suppress(Exception):
            _catalog_service.link_source(db, aid, new_row.id, canonical_url)
        final_status: ActivityStatus | None = None
        is_owner = False
        can_check_visibility = callable(
            getattr(_catalog_service, "get_activity_for_admin", None)
        ) and callable(getattr(_catalog_service, "moderate_activity_status", None))
        status_verified = not can_check_visibility
        if can_check_visibility:
            with contextlib.suppress(Exception):
                act_dto = _catalog_service.get_activity_for_admin(db, aid)
                is_owner = act_dto.created_by == user_id
                final_status = act_dto.status
                status_verified = True
                if act_dto.status == ActivityStatus.PENDING_REVIEW:
                    final_status = _moderation_service.evaluate_submission_moderation(
                        db,
                        aid,
                        source_kind=input_type.value,
                        is_new_submission=False,
                    )
        if not status_verified:
            updated_outcomes.append(
                PipelineOutcome(
                    kind=PipelineOutcomeKind.PENDING_REVIEW,
                    activity_id=None,
                    message_vi="Thông báo này đã được tiếp nhận và đang trong quá trình kiểm tra.",
                )
            )
        elif final_status == ActivityStatus.PENDING_REVIEW:
            updated_outcomes.append(
                PipelineOutcome(
                    kind=PipelineOutcomeKind.PENDING_REVIEW,
                    activity_id=aid if is_owner else None,
                    message_vi="Đã ghi nhận thông báo bổ sung cho hoạt động đang chờ quản trị viên duyệt.",
                )
            )
        elif final_status == ActivityStatus.PENDING_CONFIRMATION and not is_owner:
            updated_outcomes.append(
                PipelineOutcome(
                    kind=PipelineOutcomeKind.PENDING_REVIEW,
                    activity_id=None,
                    message_vi="Thông báo này đã được tiếp nhận và đang trong quá trình kiểm tra.",
                )
            )
        elif final_status == ActivityStatus.REJECTED:
            updated_outcomes.append(
                PipelineOutcome(
                    kind=PipelineOutcomeKind.REUSED_PREVIOUS,
                    activity_id=None,
                    message_vi="Thông báo trùng nội dung này trước đó đã không được duyệt.",
                )
            )
        else:
            updated_outcomes.append(
                PipelineOutcome(
                    kind=PipelineOutcomeKind.REUSED_PREVIOUS,
                    activity_id=aid,
                    message_vi="Đã tái sử dụng kết quả trích xuất từ thông báo trùng nội dung trước đó.",
                )
            )
    new_row.outcome = [o.model_dump(mode="json") for o in updated_outcomes]

    db.commit()
    return row_to_submission_dto(new_row)


def submit_text(
    db: Session,
    user_id: UUID,
    text: str,
    source_url: str | None = None,
) -> SubmissionDTO:
    """[service, commits] Validate and store pasted announcement text, reuse identical hash or schedule pipeline."""
    normalized_text, content_hash = normalize_and_validate_text(text)
    canonical_url: str | None = None
    if source_url is not None and source_url.strip():
        canonical_url = canonicalize_input_url(source_url)

    ref_date = local_today_date()
    prompt_ver = _extraction_service.current_prompt_version()
    reused_ids = _find_reusable_done_raw(db, content_hash, prompt_ver)
    if reused_ids is not None:
        return _create_reused_previous_submission(
            db,
            input_type=InputType.TEXT,
            user_id=user_id,
            canonical_url=canonical_url,
            normalized_text=normalized_text,
            content_hash=content_hash,
            reference_date=ref_date,
            fetch_status=FetchStatus.NOT_APPLICABLE,
            prompt_version=prompt_ver,
            linked_activity_ids=reused_ids,
        )

    row = RawAnnouncement(
        id=uuid4(),
        input_type=InputType.TEXT.value,
        submitted_by=user_id,
        url=canonical_url,
        raw_text=normalized_text,
        content_hash=content_hash,
        reference_date=ref_date,
        extraction_prompt_version=None,
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
        created_at=current_utc_now(),
    )
    db.add(row)
    db.commit()
    _schedule_pipeline(row.id)
    return row_to_submission_dto(row)


def _submit_fetched_url(
    db: Session,
    *,
    user_id: UUID,
    raw_url: str,
    allow_existing_url_shortcut: bool,
) -> SubmissionDTO:
    ref_date = local_today_date()

    # Check if the canonical URL is already in the catalog (M09 §7: show existing + "Kiểm tra cập nhật")
    if allow_existing_url_shortcut:
        try:
            prelim_canonical = canonicalize_input_url(raw_url)
            existing_aid = _catalog_service.find_by_canonical_url(
                db, prelim_canonical, viewer_user_id=user_id
            )
        except Exception:
            existing_aid = None

        if existing_aid is not None:
            outcome = PipelineOutcome(
                kind=PipelineOutcomeKind.MERGED,
                activity_id=existing_aid,
                message_vi="Hoạt động từ đường dẫn này đã có trong danh mục.",
            )
            row = RawAnnouncement(
                id=uuid4(),
                input_type=InputType.URL.value,
                submitted_by=user_id,
                url=prelim_canonical,
                raw_text=None,
                content_hash=None,
                reference_date=ref_date,
                extraction_prompt_version=None,
                fetch_status=FetchStatus.OK.value,
                fetch_error=None,
                status=RawStatus.DONE.value,
                outcome=[outcome.model_dump(mode="json")],
                created_at=current_utc_now(),
            )
            db.add(row)
            db.commit()
            return row_to_submission_dto(row)

    fetch_res = fetch_url(raw_url)
    final_url = fetch_res.final_url
    if final_url is None:
        try:
            final_url = canonicalize_input_url(raw_url)
        except Exception:
            final_url = raw_url.strip() or None

    if fetch_res.status != FetchStatus.OK or not fetch_res.text:
        err_msg = fetch_res.error_vi or "Không thể tải nội dung từ đường dẫn này."
        failed_outcome = PipelineOutcome(
            kind=PipelineOutcomeKind.FAILED,
            activity_id=None,
            message_vi=err_msg,
        )
        row = RawAnnouncement(
            id=uuid4(),
            input_type=InputType.URL.value,
            submitted_by=user_id,
            url=final_url,
            raw_text=None,
            content_hash=None,
            reference_date=ref_date,
            extraction_prompt_version=None,
            fetch_status=fetch_res.status.value,
            fetch_error=err_msg,
            status=RawStatus.FAILED.value,
            outcome=[failed_outcome.model_dump(mode="json")],
            created_at=current_utc_now(),
        )
        db.add(row)
        db.commit()
        return row_to_submission_dto(row)

    content_hash = compute_content_hash(fetch_res.text)
    effective_ref_date = fetch_res.published_date or ref_date
    prompt_ver = _extraction_service.current_prompt_version()

    if allow_existing_url_shortcut:
        reused_ids = _find_reusable_done_raw(db, content_hash, prompt_ver)
        if reused_ids is not None:
            return _create_reused_previous_submission(
                db,
                input_type=InputType.URL,
                user_id=user_id,
                canonical_url=final_url,
                normalized_text=fetch_res.text,
                content_hash=content_hash,
                reference_date=effective_ref_date,
                fetch_status=FetchStatus.OK,
                prompt_version=prompt_ver,
                linked_activity_ids=reused_ids,
            )

    row = RawAnnouncement(
        id=uuid4(),
        input_type=InputType.URL.value,
        submitted_by=user_id,
        url=final_url,
        raw_text=fetch_res.text,
        content_hash=content_hash,
        reference_date=effective_ref_date,
        extraction_prompt_version=None,
        fetch_status=FetchStatus.OK.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
        created_at=current_utc_now(),
    )
    db.add(row)
    db.commit()
    _schedule_pipeline(row.id)
    return row_to_submission_dto(row)


def submit_url(
    db: Session,
    user_id: UUID,
    url: str,
) -> SubmissionDTO:
    """[service, commits] Fetch a public URL with SSRF protection, store raw announcement and schedule pipeline."""
    return _submit_fetched_url(
        db,
        user_id=user_id,
        raw_url=url,
        allow_existing_url_shortcut=True,
    )


def submit_poster(
    db: Session,
    user_id: UUID,
    image: bytes,
    mime: str,
) -> SubmissionDTO:
    """[service, commits] Validate and transcribe a poster image via Gemini (P1), store transcription and schedule pipeline."""
    transcribed_text = _poster_mod.transcribe_poster_image(image, mime)
    normalized_text, content_hash = normalize_and_validate_text(transcribed_text)
    ref_date = local_today_date()

    row = RawAnnouncement(
        id=uuid4(),
        input_type=InputType.POSTER.value,
        submitted_by=user_id,
        url=None,
        raw_text=normalized_text,
        content_hash=content_hash,
        reference_date=ref_date,
        extraction_prompt_version=None,
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
        created_at=current_utc_now(),
    )
    db.add(row)
    db.commit()
    _schedule_pipeline(row.id)
    return row_to_submission_dto(row)


def refetch_activity_source(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
) -> SubmissionDTO:
    """[service, commits] Re-fetch an activity's source URL ("Kiểm tra cập nhật", M09 §7-§8)."""
    activity = _catalog_service.get_activity(db, activity_id, viewer_user_id=user_id)
    target_url = activity.canonical_url or (
        activity.source_urls[0] if activity.source_urls else None
    )
    if not target_url:
        raise_app_error(
            ValidationError,
            "Hoạt động này không có đường dẫn nguồn để kiểm tra cập nhật.",
        )
    assert target_url is not None
    return _submit_fetched_url(
        db,
        user_id=user_id,
        raw_url=target_url,
        allow_existing_url_shortcut=False,
    )


def get_submission(
    db: Session,
    user_id: UUID,
    raw_announcement_id: UUID,
) -> SubmissionDTO:
    """[service] Load `SubmissionDTO` for `raw_announcement_id` (visible only to its submitter)."""
    row = db.scalars(
        select(RawAnnouncement).where(RawAnnouncement.id == raw_announcement_id)
    ).first()
    if row is None or (row.submitted_by is not None and row.submitted_by != user_id):
        raise_app_error(NotFoundError, "Không tìm thấy thông báo đã gửi.")
    assert row is not None
    return row_to_submission_dto(row)


def get_raw_text(
    db: Session,
    raw_announcement_id: UUID,
) -> str | None:
    """[service] Return public `raw_text` of `raw_announcement_id` for the confirmation screen."""
    row = db.scalars(
        select(RawAnnouncement).where(RawAnnouncement.id == raw_announcement_id)
    ).first()
    if row is None:
        return None
    return row.raw_text


def fetch_url(url: str) -> FetchResult:
    """[service] Fetch and extract main content from `url` with SSRF guard (no `db`)."""
    return _fetcher_mod.fetch_url(url)


def process_raw_announcement(raw_announcement_id: UUID) -> None:
    """[background] Run extraction -> catalog upsert -> verification task pipeline in its own session."""
    _pipeline_mod.process_raw_announcement(raw_announcement_id)
