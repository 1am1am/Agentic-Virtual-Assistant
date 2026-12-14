"""submit_text, submit_url, submit_poster, refetch_activity_source, get_submission, get_raw_text, fetch_url, process_raw_announcement, ingest_facebook_push, import_facebook_post, process_ingest_queue, list_crawled_activities.

Owner: M9 | Layer: L5 | Status: implemented (T9.1, T9.2, T9.3, T9.6, T9.9; Plan 4B)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.2; docs/handoff/Module_IO_Rules.md §10.9
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.modules.catalog.service as _catalog_service
import app.modules.moderation.service as _moderation_service
from app.contracts.activity import ActivityDTO
from app.contracts.enums import (
    ActivityStatus,
    FetchStatus,
    InputType,
    PipelineOutcomeKind,
    RawStatus,
    TaskStatus,
    VerificationTaskType,
)
from app.contracts.ingestion import (
    FetchResult,
    PipelineOutcome,
    SubmissionDTO,
)
from app.core import timeutil
from app.core.errors import InvalidStateError
from app.models.ingestion import RawAnnouncement
from app.models.verification import VerificationTask
from app.modules.ingestion import facebook as _facebook_mod
from app.modules.ingestion import fetcher as _fetcher_mod
from app.modules.ingestion import pipeline as _pipeline_mod
from app.modules.ingestion import poster_images as _poster_images_mod
from app.modules.ingestion.content import (
    NotFoundError,
    ValidationError,
    compute_content_hash,
    current_utc_now,
    local_today_date,
    normalize_and_validate_text,
    parse_form_datetime,
    preserve_activity_form_values,
    raise_app_error,
    row_to_submission_dto,
    schedule_input,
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
    "preserve_activity_form_values",
    "schedule_input",
    "process_raw_announcement",
    "ingest_facebook_push",
    "import_facebook_post",
    "process_ingest_queue",
    "list_crawled_activities",
    "CrawledActivity",
    "IngestRejectedError",
]

IngestRejectedError = _facebook_mod.IngestRejectedError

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
    prompt_ver = _pipeline_mod._prompt_version_for_submitter(user_id)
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
    prompt_ver = _pipeline_mod._prompt_version_for_submitter(user_id)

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
    """[service, commits] Validate and transcribe a poster image via Gemini (P1), store transcription and schedule pipeline.

    The image itself goes to Gemini as a binary part (`poster_images.transcribe_images`,
    `poster/v2`); before this fix only a `[mime:N bytes]` text stood for it.
    """
    transcribed_text = _poster_images_mod.transcribe_images([(image, mime)])
    if transcribed_text is None:
        raise_app_error(
            ValidationError,
            "Không đọc được chữ trên ảnh poster. Vui lòng dán nội dung văn bản thông báo.",
        )
    assert transcribed_text is not None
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
    if activity.status == ActivityStatus.CANCELLED:
        raise InvalidStateError("Hoạt động đã hủy không thể kiểm tra cập nhật.")
    if activity.status != ActivityStatus.PUBLISHED:
        raise InvalidStateError("Chỉ có thể kiểm tra cập nhật cho hoạt động đã công bố.")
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


_CONFIRMATION_TASK_TYPES = frozenset(
    {
        VerificationTaskType.UNCERTAIN_FIELDS.value,
        VerificationTaskType.POSSIBLE_DUPLICATE.value,
        VerificationTaskType.CONFLICTING_UPDATE.value,
    }
)

_PENDING_OUTCOME_KINDS = frozenset(
    {
        PipelineOutcomeKind.NEEDS_CONFIRMATION,
        PipelineOutcomeKind.MERGED_NEEDS_CONFIRMATION,
    }
)


def _reconcile_pending_outcome(
    db: Session,
    user_id: UUID,
    out: PipelineOutcome,
) -> PipelineOutcome:
    """Reconcile a stale `needs_confirmation` / `merged_needs_confirmation` outcome from closed tasks."""
    if out.kind not in _PENDING_OUTCOME_KINDS or out.activity_id is None:
        return out

    stmt = (
        select(VerificationTask)
        .where(
            VerificationTask.user_id == user_id,
            VerificationTask.activity_id == out.activity_id,
        )
        .order_by(VerificationTask.created_at.desc())
    )
    rows = [r for r in db.scalars(stmt).all() if r.type in _CONFIRMATION_TASK_TYPES]
    if not rows or any(r.status == TaskStatus.OPEN.value for r in rows):
        return out

    closed_rows = [
        r for r in rows if r.status in (TaskStatus.ANSWERED.value, TaskStatus.EXPIRED.value)
    ]
    if not closed_rows:
        return out

    answered_rows = [r for r in closed_rows if r.status == TaskStatus.ANSWERED.value]
    if not answered_rows:
        if out.kind == PipelineOutcomeKind.MERGED_NEEDS_CONFIRMATION:
            return PipelineOutcome(
                kind=PipelineOutcomeKind.MERGED,
                activity_id=out.activity_id,
                message_vi="Yêu cầu xác nhận cập nhật đã hết hạn; giữ nguyên thông tin hoạt động hiện tại.",
            )
        return PipelineOutcome(
            kind=PipelineOutcomeKind.FAILED,
            activity_id=None,
            message_vi="Yêu cầu xác nhận đã hết hạn và bản nháp đã được đóng.",
        )

    answered_rows.sort(
        key=lambda r: (
            r.answered_at or r.created_at,
            r.candidate_activity_id is not None,
        ),
        reverse=True,
    )
    primary = answered_rows[0]
    answer_data = primary.answer if isinstance(primary.answer, dict) else {}
    candidate_id = next(
        (r.candidate_activity_id for r in answered_rows if r.candidate_activity_id is not None),
        None,
    )

    if answer_data.get("is_activity") is False:
        return PipelineOutcome(
            kind=PipelineOutcomeKind.NOT_ACTIVITY,
            activity_id=None,
            message_vi="Đã đánh dấu không phải hoạt động và loại khỏi danh mục.",
        )

    merged_into_raw = answer_data.get("merged_into_id")
    if answer_data.get("duplicate_choice") == "same" or merged_into_raw:
        target_id = candidate_id
        if target_id is None and merged_into_raw:
            with contextlib.suppress(ValueError):
                target_id = UUID(str(merged_into_raw))
        target_status: ActivityStatus | None = None
        if target_id is not None:
            with contextlib.suppress(Exception):
                target_status = _catalog_service.get_activity(
                    db, target_id, viewer_user_id=user_id
                ).status
        if target_status == ActivityStatus.PENDING_REVIEW:
            return PipelineOutcome(
                kind=PipelineOutcomeKind.PENDING_REVIEW,
                activity_id=target_id,
                message_vi="Đã gộp thông báo vào hoạt động đang chờ quản trị viên duyệt.",
            )
        return PipelineOutcome(
            kind=PipelineOutcomeKind.MERGED,
            activity_id=target_id,
            message_vi="Đã gộp thông báo vào hoạt động đã có trong danh mục.",
        )

    notice_action = answer_data.get("notice_action")
    if out.kind == PipelineOutcomeKind.MERGED_NEEDS_CONFIRMATION or notice_action in (
        "cancel",
        "postpone",
        "keep",
    ):
        target_id = out.activity_id
        raw_target = answer_data.get("notice_target_activity_id")
        if raw_target:
            with contextlib.suppress(ValueError):
                target_id = UUID(str(raw_target))
        msg_map = {
            "cancel": "Đã xác nhận hủy hoạt động theo thông báo cập nhật.",
            "postpone": "Đã xử lý thông báo tạm hoãn cho hoạt động.",
            "keep": "Đã ghi nhận thông báo không áp dụng cho hoạt động này; giữ nguyên thông tin hiện tại.",
        }
        return PipelineOutcome(
            kind=PipelineOutcomeKind.MERGED,
            activity_id=target_id,
            message_vi=msg_map.get(
                str(notice_action),
                "Đã cập nhật thông tin hoạt động theo lựa chọn của bạn.",
            ),
        )

    act_status: ActivityStatus | None = None
    with contextlib.suppress(Exception):
        act_status = _catalog_service.get_activity(
            db, out.activity_id, viewer_user_id=user_id
        ).status
    if act_status == ActivityStatus.PENDING_REVIEW:
        return PipelineOutcome(
            kind=PipelineOutcomeKind.PENDING_REVIEW,
            activity_id=out.activity_id,
            message_vi="Đã xác nhận thông tin. Hoạt động đã được chuyển sang hàng đợi quản trị viên duyệt.",
        )
    return PipelineOutcome(
        kind=PipelineOutcomeKind.CREATED_PUBLISHED,
        activity_id=out.activity_id,
        message_vi="Đã xác nhận và công bố hoạt động thành công.",
    )


_WITHDRAWN_PUBLISHED_MSG = (
    "Hoạt động này từng được công bố nhưng hiện không còn hiển thị trên CampusQuest."
)
_UNAVAILABLE_NEUTRAL_MSG = "Hoạt động này hiện không còn hiển thị trên CampusQuest."
_REJECTED_INITIAL_MSG = "Hoạt động này đã không được quản trị viên duyệt."


def _moderated_outcome(
    out: PipelineOutcome,
    post: _catalog_service.SubmissionPost | None,
) -> PipelineOutcome:
    """Translate a live catalog decision identically for the list and the result page."""
    if not out.activity_id:
        return out
    if post is None:
        return PipelineOutcome(kind=PipelineOutcomeKind.MERGED, message_vi=_UNAVAILABLE_NEUTRAL_MSG)
    if post.status == ActivityStatus.REJECTED:
        if post.ever_published:
            return PipelineOutcome(
                kind=PipelineOutcomeKind.MERGED, message_vi=_WITHDRAWN_PUBLISHED_MSG
            )
        if post.initial_rejected:
            return PipelineOutcome(
                kind=PipelineOutcomeKind.REUSED_PREVIOUS,
                message_vi=_REJECTED_INITIAL_MSG,
            )
        return PipelineOutcome(kind=PipelineOutcomeKind.MERGED, message_vi=_UNAVAILABLE_NEUTRAL_MSG)
    if (
        post.status == ActivityStatus.PENDING_REVIEW
        and out.kind != PipelineOutcomeKind.PENDING_REVIEW
    ):
        return PipelineOutcome(
            kind=PipelineOutcomeKind.PENDING_REVIEW,
            activity_id=out.activity_id,
            message_vi="Hoạt động đang chờ quản trị viên duyệt.",
        )
    if out.kind == PipelineOutcomeKind.PENDING_REVIEW and post.status in (
        ActivityStatus.PUBLISHED,
        ActivityStatus.CANCELLED,
    ):
        return PipelineOutcome(
            kind=PipelineOutcomeKind.CREATED_PUBLISHED,
            activity_id=out.activity_id,
            message_vi="Hoạt động đã được quản trị viên duyệt và công bố.",
        )
    return out


def _submission_history(
    db: Session,
    user_id: UUID,
    rows: list[RawAnnouncement],
) -> tuple[dict[UUID, SubmissionDTO], dict[UUID, _catalog_service.SubmissionPost]]:
    """Resolve outstanding tasks before the single viewer-scoped catalog lookup."""
    submissions = {}
    ids: set[UUID] = set()
    for row in rows:
        dto = row_to_submission_dto(row)
        if dto.status == RawStatus.DONE:
            outcomes = [_reconcile_pending_outcome(db, user_id, o) for o in dto.outcomes]
            ids.update(o.activity_id for o in outcomes if o.activity_id)
            dto = dto.model_copy(update={"outcomes": outcomes})
        submissions[row.id] = dto
    posts = {p.id: p for p in _catalog_service.submission_posts(db, user_id, linked_ids=ids)}
    for rid, dto in submissions.items():
        if dto.status == RawStatus.DONE:
            submissions[rid] = dto.model_copy(
                update={
                    "outcomes": [
                        _moderated_outcome(o, posts.get(o.activity_id) if o.activity_id else None)
                        for o in dto.outcomes
                    ]
                }
            )
    return submissions, posts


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
    submissions, _ = _submission_history(db, user_id, [row])
    return submissions[row.id]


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


def _store_pushed(db: Session, post: _facebook_mod.PushedPost) -> tuple[UUID, bool]:
    """Store a checked post and commit; a concurrent duplicate insert answers like a resend."""
    try:
        raw_id, created = _facebook_mod.store_post(db, post, today=local_today_date())
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = _facebook_mod.find_existing(db, _facebook_mod.SOURCE_FACEBOOK, post.meta.post_id)
        if existing is None:
            raise
        return existing, False
    return raw_id, created


def ingest_facebook_push(db: Session, content_type: str, body: bytes) -> tuple[UUID, bool]:
    """[service, commits] Store one signed crawler request (Plan 4B); `(raw_id, created)`.

    The caller has already checked the size and the HMAC signature. Raises `IngestRejectedError`
    (400/413) for a body that breaks the contract. No LLM call: the queue does that later.
    """
    return _store_pushed(db, _facebook_mod.parse_push(content_type, body))


def import_facebook_post(
    db: Session, meta: dict[str, object], images: list[bytes]
) -> tuple[UUID, bool]:
    """[service, commits] CLI 3b: store one post read from `posts.jsonl` and its image files.

    `images` are the files named by `meta.images`, in that order; they are checked exactly like
    the parts of a webhook request (SHA-256, magic bytes, limits).
    """
    post = _facebook_mod.parse_local_post(meta, images)
    return _store_pushed(db, post)


def process_ingest_queue(session_factory: Callable[[], Session]) -> int:
    """[background, LLM, commits] One run of the `process-ingest-queue` job (Plan 4B)."""
    return _facebook_mod.process_ingest_queue(session_factory)


def get_ingestion_analytics(db: Session, *, days: int = 14) -> dict[str, object]:
    """Return total fetched post counts and a daily VN-local count map."""
    today_vn = timeutil.to_local(timeutil.now()).date()
    start_day = today_vn - timedelta(days=days - 1)
    start_utc = datetime(
        start_day.year, start_day.month, start_day.day, tzinfo=timeutil.LOCAL_TZ
    ).astimezone(UTC)

    rows = list(db.execute(select(RawAnnouncement.status, RawAnnouncement.created_at)).all())
    daily_posts: dict = {}
    for _, created_at in rows:
        if created_at >= start_utc:
            d = timeutil.to_local(created_at).date()
            daily_posts[d] = daily_posts.get(d, 0) + 1

    return {
        "total_posts": len(rows),
        "done_posts": sum(1 for status, _ in rows if status == RawStatus.DONE.value),
        "failed_posts": sum(1 for status, _ in rows if status == RawStatus.FAILED.value),
        "daily_posts": daily_posts,
        "start_day": start_day,
    }


@dataclass(frozen=True)
class CrawledActivity:
    """A row of /admin/crawler: the activity as it is now and the post it came from."""

    activity: ActivityDTO
    page_id: str | None
    post_url: str | None
    received_at: datetime


def list_crawled_activities(db: Session, *, limit: int = 100) -> list[CrawledActivity]:
    """[service, admin] Activities made from crawled Facebook posts, newest first (Plan 4B).

    Only real activities: posts that were not an activity or were dropped never appear. The caller
    must be an admin (any status is shown, pending_review included).
    """
    items: list[CrawledActivity] = []
    for ref in _facebook_mod.crawled_activity_refs(db, limit=limit):
        try:
            activity = _catalog_service.get_activity_for_admin(db, ref.activity_id)
        except NotFoundError:
            continue  # deleted since
        items.append(CrawledActivity(activity, ref.page_id, ref.post_url, ref.received_at))
    return items
