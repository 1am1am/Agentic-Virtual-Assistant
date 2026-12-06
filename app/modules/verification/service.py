"""Verification tasks, confirmation, feedback, report resolution and list_reported_activity_ids.

Owner: M9 | Layer: L5 | Status: implemented (T9.5, T9.6, T9.7, T9.8)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.5; docs/handoff/Module_IO_Rules.md §10.9
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

import app.modules.catalog.service as _catalog_service
import app.modules.ingestion.service as _ingestion_service
import app.modules.moderation.service as _moderation_service
from app.contracts.activity import ActivityDTO, FieldConflict
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    FeedbackKind,
    NoticeKind,
    PipelineOutcomeKind,
    RejectReason,
    RevisionReason,
    TaskStatus,
    VerificationTaskType,
)
from app.contracts.verification import (
    ConfirmationAnswer,
    ConfirmationResult,
    ConfirmationView,
    FeedbackSummary,
    ReportDecision,
    VerificationPayload,
    VerificationTaskDTO,
)
from app.models.verification import VerificationTask
from app.modules.verification import feedback as _feedback_mod
from app.modules.verification.forms import (
    build_conflict_resolution_edit,
    build_postponement_schedule_edit,
    resolve_conflict_notice_decision,
    sanitize_field_choices_for_catalog,
    validate_confirmation_answer,
)
from app.modules.verification.jobs import expire_tasks
from app.modules.verification.tasks import (
    NotFoundError,
    TaskClosedError,
    ValidationError,
    create_or_reuse_open_task,
    current_utc_now,
    dismiss_notifications_for_tasks,
    raise_app_error,
    row_to_task_dto,
    sync_submission_outcomes_for_activity,
)

__all__ = [
    "create_task",
    "list_open_tasks",
    "get_confirmation_view",
    "submit_confirmation",
    "submit_feedback",
    "get_feedback_summary",
    "list_reported_activity_ids",
    "answer_report",
    "expire_tasks",
]

_CONFIRMATION_TASK_TYPES = (
    VerificationTaskType.UNCERTAIN_FIELDS.value,
    VerificationTaskType.POSSIBLE_DUPLICATE.value,
    VerificationTaskType.CONFLICTING_UPDATE.value,
)


@dataclass(frozen=True)
class ClosedConfirmationState:
    """Summary shown when the task owner revisits or resubmits a closed `/confirm/{id}` link."""

    activity_id: UUID
    status: TaskStatus
    status_label_vi: str
    message_vi: str
    result_activity_id: UUID | None = None
    result_activity_title: str | None = None
    raw_announcement_id: UUID | None = None


def create_task(
    db: Session,
    user_id: UUID,
    type: VerificationTaskType,
    activity_id: UUID,
    payload: VerificationPayload,
    candidate_activity_id: UUID | None = None,
    raw_announcement_id: UUID | None = None,
) -> VerificationTaskDTO:
    """[service] Create or update an open verification task (idempotent per (user, type, activity) while open).

    Sends a `verification_needed` notification via M4.
    """
    return create_or_reuse_open_task(
        db,
        user_id=user_id,
        type=type,
        activity_id=activity_id,
        payload=payload,
        candidate_activity_id=candidate_activity_id,
        raw_announcement_id=raw_announcement_id,
        send_notification=True,
    )


def list_open_tasks(
    db: Session,
    user_id: UUID,
) -> list[VerificationTaskDTO]:
    """[service] List all currently open verification tasks owned by `user_id`, newest first."""
    stmt = (
        select(VerificationTask)
        .where(
            VerificationTask.user_id == user_id,
            VerificationTask.status == TaskStatus.OPEN.value,
        )
        .order_by(VerificationTask.created_at.desc())
    )
    rows = list(db.scalars(stmt).all())
    return [row_to_task_dto(row) for row in rows]


def _load_open_activity_tasks_for_user(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
) -> list[VerificationTask]:
    stmt = (
        select(VerificationTask)
        .where(
            VerificationTask.user_id == user_id,
            VerificationTask.activity_id == activity_id,
            VerificationTask.status == TaskStatus.OPEN.value,
            VerificationTask.type.in_(_CONFIRMATION_TASK_TYPES),
        )
        .order_by(VerificationTask.created_at.asc())
    )
    return list(db.scalars(stmt).all())


def _load_user_confirmation_tasks(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
) -> list[VerificationTask]:
    stmt = (
        select(VerificationTask)
        .where(
            VerificationTask.user_id == user_id,
            VerificationTask.activity_id == activity_id,
            VerificationTask.type.in_(_CONFIRMATION_TASK_TYPES),
        )
        .order_by(VerificationTask.created_at.desc())
    )
    return list(db.scalars(stmt).all())


def _try_visible_activity(
    db: Session,
    user_id: UUID,
    target_id: UUID | None,
) -> ActivityDTO | None:
    if target_id is None:
        return None
    try:
        return _catalog_service.get_activity(db, target_id, viewer_user_id=user_id)
    except Exception:
        return None


def _get_closed_confirmation_state(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
) -> ClosedConfirmationState | None:
    """Return closed state (`Đã xử lý` / `Đã hết hạn`) for the owner's closed confirmation task, or `None`."""
    rows = _load_user_confirmation_tasks(db, user_id, activity_id)
    if not rows:
        return None
    if any(r.status == TaskStatus.OPEN.value for r in rows):
        return None

    closed_rows = [
        r for r in rows if r.status in (TaskStatus.ANSWERED.value, TaskStatus.EXPIRED.value)
    ]
    if not closed_rows:
        return None

    raw_announcement_id = next(
        (r.raw_announcement_id for r in closed_rows if r.raw_announcement_id is not None),
        None,
    )
    answered_rows = [r for r in closed_rows if r.status == TaskStatus.ANSWERED.value]
    if not answered_rows:
        return ClosedConfirmationState(
            activity_id=activity_id,
            status=TaskStatus.EXPIRED,
            status_label_vi="Đã hết hạn",
            message_vi="Yêu cầu xác nhận này đã hết hạn và bản nháp đã được đóng.",
            raw_announcement_id=raw_announcement_id,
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
        return ClosedConfirmationState(
            activity_id=activity_id,
            status=TaskStatus.ANSWERED,
            status_label_vi="Đã xử lý",
            message_vi="Bạn đã đánh dấu thông báo này không phải hoạt động và loại bỏ bản nháp.",
            raw_announcement_id=raw_announcement_id,
        )

    merged_into_raw = answer_data.get("merged_into_id")
    if answer_data.get("duplicate_choice") == "same" or merged_into_raw:
        target_id = candidate_id
        if target_id is None and merged_into_raw:
            try:
                target_id = UUID(str(merged_into_raw))
            except ValueError:
                target_id = None
        visible = _try_visible_activity(db, user_id, target_id)
        return ClosedConfirmationState(
            activity_id=activity_id,
            status=TaskStatus.ANSWERED,
            status_label_vi="Đã xử lý",
            message_vi="Bạn đã xác nhận cùng hoạt động và gộp nguồn vào hoạt động đã có.",
            result_activity_id=visible.id if visible is not None else None,
            result_activity_title=visible.title if visible is not None else None,
            raw_announcement_id=raw_announcement_id,
        )

    notice_action = answer_data.get("notice_action")
    if notice_action in ("cancel", "postpone", "keep"):
        target_id = activity_id
        raw_target = answer_data.get("notice_target_activity_id")
        if raw_target:
            try:
                target_id = UUID(str(raw_target))
            except ValueError:
                target_id = activity_id
        visible = _try_visible_activity(db, user_id, target_id)
        msg_map = {
            "cancel": "Bạn đã xác nhận hủy hoạt động theo thông báo cập nhật.",
            "postpone": "Bạn đã xử lý thông báo tạm hoãn cho hoạt động này.",
            "keep": "Bạn đã giữ nguyên thông tin hoạt động hiện tại.",
        }
        return ClosedConfirmationState(
            activity_id=activity_id,
            status=TaskStatus.ANSWERED,
            status_label_vi="Đã xử lý",
            message_vi=msg_map[str(notice_action)],
            result_activity_id=visible.id if visible is not None else None,
            result_activity_title=visible.title if visible is not None else None,
            raw_announcement_id=raw_announcement_id,
        )

    visible = _try_visible_activity(db, user_id, activity_id)
    return ClosedConfirmationState(
        activity_id=activity_id,
        status=TaskStatus.ANSWERED,
        status_label_vi="Đã xử lý",
        message_vi="Yêu cầu xác nhận này đã được xử lý xong.",
        result_activity_id=visible.id if visible is not None else None,
        result_activity_title=visible.title if visible is not None else None,
        raw_announcement_id=raw_announcement_id,
    )


def _get_merge_conflicts(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
    target_activity_id: UUID,
) -> list[FieldConflict]:
    """Ask M6 which fields differ between pending `activity_id` and `target_activity_id`."""
    return _catalog_service.compare_for_merge(db, user_id, activity_id, target_activity_id)


def get_confirmation_view(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
) -> ConfirmationView:
    """[service] Load `ConfirmationView` for `/confirm/{activity_id}` (submitter / task owner only)."""
    try:
        activity = _catalog_service.get_activity(db, activity_id, viewer_user_id=user_id)
    except NotFoundError:
        if _get_closed_confirmation_state(db, user_id, activity_id) is not None:
            raise_app_error(
                TaskClosedError,
                "Yêu cầu xác nhận cho hoạt động này đã được xử lý hoặc đã hết hạn.",
            )
        raise
    open_rows = _load_open_activity_tasks_for_user(db, user_id, activity_id)

    if not open_rows and activity.created_by != user_id:
        raise_app_error(
            NotFoundError,
            "Không tìm thấy trang xác nhận hoạt động này.",
        )

    if not open_rows and activity.status != ActivityStatus.PENDING_CONFIRMATION:
        # Check if there were already closed tasks for this user & activity
        closed_stmt = select(VerificationTask).where(
            VerificationTask.user_id == user_id,
            VerificationTask.activity_id == activity_id,
        )
        if db.scalars(closed_stmt).first() is not None:
            raise_app_error(
                TaskClosedError,
                "Yêu cầu xác nhận cho hoạt động này đã được xử lý hoặc đã hết hạn.",
            )
        raise_app_error(
            NotFoundError,
            "Không có yêu cầu xác nhận nào đang mở cho hoạt động này.",
        )

    task_dtos = [row_to_task_dto(r) for r in open_rows]

    raw_id: UUID | None = None
    candidate_id: UUID | None = None
    for t in task_dtos:
        if raw_id is None and t.raw_announcement_id is not None:
            raw_id = t.raw_announcement_id
        if candidate_id is None and t.candidate_activity_id is not None:
            candidate_id = t.candidate_activity_id

    source_text: str | None = None
    if raw_id is not None:
        source_text = _ingestion_service.get_raw_text(db, raw_id)

    source_url: str | None = activity.canonical_url or (
        activity.source_urls[0] if activity.source_urls else None
    )

    candidate: ActivityDTO | None = None
    if candidate_id is not None:
        try:
            candidate = _catalog_service.get_activity(db, candidate_id, viewer_user_id=user_id)
        except Exception:
            candidate = None

    return ConfirmationView(
        activity=activity,
        source_text=source_text,
        source_url=source_url,
        tasks=task_dtos,
        candidate=candidate,
    )


def _mark_tasks_answered(
    db: Session,
    rows: list[VerificationTask],
    answer: ConfirmationAnswer,
    now_dt: datetime,
) -> None:
    dumped = answer.model_dump(mode="json")
    for row in rows:
        row.status = TaskStatus.ANSWERED.value
        row.answer = dumped
        row.answered_at = now_dt
    db.flush()
    if rows:
        dismiss_notifications_for_tasks(db, rows)


def submit_confirmation(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
    answer: ConfirmationAnswer,
) -> ConfirmationResult:
    """[service] Apply the submitter's confirmation or conflict-resolution decision (M09 §7)."""
    open_rows = _load_open_activity_tasks_for_user(db, user_id, activity_id)

    if not open_rows:
        if _get_closed_confirmation_state(db, user_id, activity_id) is not None:
            raise_app_error(
                TaskClosedError,
                "Yêu cầu xác nhận này đã được trả lời hoặc đã hết hạn.",
            )
        any_task = db.scalars(
            select(VerificationTask).where(VerificationTask.activity_id == activity_id)
        ).first()
        if any_task is not None and any_task.user_id != user_id:
            raise_app_error(
                NotFoundError,
                "Không tìm thấy hoạt động cần xác nhận.",
            )
        if any_task is not None and any_task.status != TaskStatus.OPEN.value:
            raise_app_error(
                TaskClosedError,
                "Yêu cầu xác nhận này đã được trả lời hoặc đã hết hạn.",
            )

    activity = _catalog_service.get_activity(db, activity_id, viewer_user_id=user_id)
    if not open_rows and activity.created_by != user_id:
        raise_app_error(
            NotFoundError,
            "Không tìm thấy hoạt động cần xác nhận.",
        )
    if not open_rows and activity.status != ActivityStatus.PENDING_CONFIRMATION:
        raise_app_error(
            TaskClosedError,
            "Hoạt động này không còn ở trạng thái chờ xác nhận.",
        )

    task_dtos = [row_to_task_dto(r) for r in open_rows]
    raw_ids = [r.raw_announcement_id for r in open_rows if r.raw_announcement_id is not None]
    now_dt = current_utc_now()

    # Case 1: Submitter says "Không phải hoạt động"
    if not answer.is_activity:
        _catalog_service.reject_activity(db, user_id, activity_id, RejectReason.NOT_ACTIVITY)
        _mark_tasks_answered(db, open_rows, answer, now_dt)
        msg_vi = "Đã đánh dấu không phải hoạt động và loại khỏi danh mục."
        sync_submission_outcomes_for_activity(
            db,
            raw_ids=raw_ids,
            source_activity_id=activity_id,
            new_kind=PipelineOutcomeKind.NOT_ACTIVITY,
            result_activity_id=None,
            message_vi=msg_vi,
        )
        return ConfirmationResult(
            activity_id=activity_id,
            status=ActivityStatus.REJECTED,
            message_vi=msg_vi,
        )

    # Case 2: Conflicting update on an already published activity
    conflict_tasks = [t for t in task_dtos if t.type == VerificationTaskType.CONFLICTING_UPDATE]
    if conflict_tasks and activity.status != ActivityStatus.PENDING_CONFIRMATION:
        all_conflicts: list[FieldConflict] = []
        raw_id_for_cancel: UUID | None = None
        for ct in conflict_tasks:
            all_conflicts.extend(ct.payload.conflicts)
            if ct.payload.cancellation or raw_id_for_cancel is None:
                raw_id_for_cancel = ct.raw_announcement_id

        notice_decision = resolve_conflict_notice_decision(
            answer,
            conflict_tasks,
        )
        if notice_decision == "ignore_target":
            _mark_tasks_answered(db, open_rows, answer, now_dt)
            msg_vi = "Đã ghi nhận thông báo không áp dụng cho hoạt động này; giữ nguyên thông tin hiện tại."
            sync_submission_outcomes_for_activity(
                db,
                raw_ids=raw_ids,
                source_activity_id=activity_id,
                new_kind=PipelineOutcomeKind.MERGED,
                result_activity_id=activity_id,
                message_vi=msg_vi,
            )
            return ConfirmationResult(
                activity_id=activity_id,
                status=activity.status,
                message_vi=msg_vi,
            )

        notice_task = next((task for task in conflict_tasks if task.payload.notice_kind), None)
        target_activity_id = activity_id
        target = activity
        if notice_task is not None:
            targets = notice_task.payload.notice_target_ids or [activity_id]
            target_activity_id = answer.notice_target_activity_id or targets[0]
            if target_activity_id != activity_id:
                target = _catalog_service.get_activity(
                    db, target_activity_id, viewer_user_id=user_id
                )
            if target.status != ActivityStatus.PUBLISHED and not (
                notice_decision == "cancel" and target.status == ActivityStatus.CANCELLED
            ):
                raise ValidationError("Hoạt động đích không còn đủ điều kiện để cập nhật.")

        if notice_decision == "cancel":
            if target.status != ActivityStatus.CANCELLED:
                _catalog_service.set_cancelled(db, user_id, target_activity_id, raw_id_for_cancel)
            _mark_tasks_answered(db, open_rows, answer, now_dt)
            msg_vi = "Đã xác nhận hủy hoạt động theo thông báo cập nhật."
            sync_submission_outcomes_for_activity(
                db,
                raw_ids=raw_ids,
                source_activity_id=activity_id,
                new_kind=PipelineOutcomeKind.MERGED,
                result_activity_id=target_activity_id,
                message_vi=msg_vi,
            )
            return ConfirmationResult(
                activity_id=target_activity_id,
                status=ActivityStatus.CANCELLED,
                message_vi=msg_vi,
            )

        if notice_decision == "postpone" and notice_task is not None:
            postpone_edit = notice_task.payload.notice_edit
            if postpone_edit is None and notice_task.payload.notice_kind == NoticeKind.UNCLEAR:
                postpone_edit = build_postponement_schedule_edit(
                    notice_task.payload.conflicts, answer.field_choices
                )

            if postpone_edit is not None and postpone_edit.model_fields_set:
                _catalog_service.apply_user_changes(
                    db,
                    user_id,
                    target_activity_id,
                    postpone_edit,
                    RevisionReason.CONFLICT_RESOLUTION,
                )
                _mark_tasks_answered(db, open_rows, answer, now_dt)
                updated = _catalog_service.get_activity(
                    db, target_activity_id, viewer_user_id=user_id
                )
                msg_vi = "Đã xác nhận tạm hoãn và cập nhật lịch mới cho hoạt động."
                sync_submission_outcomes_for_activity(
                    db,
                    raw_ids=raw_ids,
                    source_activity_id=activity_id,
                    new_kind=PipelineOutcomeKind.MERGED,
                    result_activity_id=target_activity_id,
                    message_vi=msg_vi,
                )
                return ConfirmationResult(
                    activity_id=target_activity_id,
                    status=updated.status,
                    message_vi=msg_vi,
                )
            if callable(getattr(_catalog_service, "set_postponed", None)):
                _catalog_service.set_postponed(
                    db,
                    user_id,
                    target_activity_id,
                    notice_task.raw_announcement_id or raw_id_for_cancel,
                )
            _mark_tasks_answered(db, open_rows, answer, now_dt)
            msg_vi = (
                "Đã ghi nhận thông báo tạm hoãn (chưa công bố thời gian mới); "
                "giữ lịch cũ để đối chiếu."
            )
            sync_submission_outcomes_for_activity(
                db,
                raw_ids=raw_ids,
                source_activity_id=activity_id,
                new_kind=PipelineOutcomeKind.MERGED,
                result_activity_id=target_activity_id,
                message_vi=msg_vi,
            )
            return ConfirmationResult(
                activity_id=target_activity_id,
                status=target.status,
                message_vi=msg_vi,
            )

        edit = build_conflict_resolution_edit(
            all_conflicts,
            answer.field_choices,
            user_override_edit=answer.edit,
        )
        if edit.model_fields_set:
            _catalog_service.apply_user_changes(
                db,
                user_id,
                activity_id,
                edit,
                RevisionReason.CONFLICT_RESOLUTION,
            )
        _mark_tasks_answered(db, open_rows, answer, now_dt)
        updated = _catalog_service.get_activity(db, activity_id, viewer_user_id=user_id)
        msg_vi = "Đã cập nhật thông tin hoạt động theo lựa chọn của bạn."
        sync_submission_outcomes_for_activity(
            db,
            raw_ids=raw_ids,
            source_activity_id=activity_id,
            new_kind=PipelineOutcomeKind.MERGED,
            result_activity_id=activity_id,
            message_vi=msg_vi,
        )
        return ConfirmationResult(
            activity_id=activity_id,
            status=updated.status,
            message_vi=msg_vi,
        )

    # Case 3: Pending activity confirmation (duplicate choice + uncertain fields)
    confirmed_fields = validate_confirmation_answer(
        answer,
        task_dtos,
        activity.uncertain_fields,
    )

    dup_task = next(
        (t for t in task_dtos if t.type == VerificationTaskType.POSSIBLE_DUPLICATE),
        None,
    )
    if answer.duplicate_choice == "same":
        if dup_task is None or dup_task.candidate_activity_id is None:
            raise_app_error(
                ValidationError,
                "Không tìm thấy hoạt động ứng viên để gộp.",
            )
        assert dup_task is not None and dup_task.candidate_activity_id is not None
        target_id = dup_task.candidate_activity_id
        _catalog_service.merge_into(
            db,
            user_id,
            activity_id,
            target_id,
            sanitize_field_choices_for_catalog(answer.field_choices),
        )
        _mark_tasks_answered(db, open_rows, answer, now_dt)
        db.flush()
        if callable(getattr(_catalog_service, "get_activity_for_admin", None)) and callable(
            getattr(_catalog_service, "moderate_activity_status", None)
        ):
            _moderation_service.evaluate_submission_moderation(
                db, target_id, is_new_submission=False
            )
        merged_target = _catalog_service.get_activity(db, target_id, viewer_user_id=user_id)
        if merged_target.status == ActivityStatus.PENDING_REVIEW:
            merged_msg = "Đã gộp thông báo vào hoạt động đang chờ quản trị viên duyệt."
            sync_submission_outcomes_for_activity(
                db,
                raw_ids=raw_ids,
                source_activity_id=activity_id,
                new_kind=PipelineOutcomeKind.PENDING_REVIEW,
                result_activity_id=target_id,
                message_vi=merged_msg,
            )
            return ConfirmationResult(
                activity_id=target_id,
                status=merged_target.status,
                message_vi=merged_msg,
            )
        merged_msg = "Đã gộp thông báo vào hoạt động đã có trong danh mục."
        sync_submission_outcomes_for_activity(
            db,
            raw_ids=raw_ids,
            source_activity_id=activity_id,
            new_kind=PipelineOutcomeKind.MERGED,
            result_activity_id=target_id,
            message_vi=merged_msg,
        )
        return ConfirmationResult(
            activity_id=target_id,
            status=merged_target.status,
            message_vi=merged_msg,
        )

    published = _catalog_service.publish_activity(
        db,
        user_id,
        activity_id,
        answer.edit,
        confirmed_fields,
    )
    _mark_tasks_answered(db, open_rows, answer, now_dt)
    db.flush()
    final_status = published.status
    if (
        final_status == ActivityStatus.PUBLISHED
        and callable(getattr(_catalog_service, "get_activity_for_admin", None))
        and callable(getattr(_catalog_service, "moderate_activity_status", None))
        and (
            getattr(_catalog_service, "_is_moderation_ready", None) is None
            or not _catalog_service._is_moderation_ready()
        )
    ):
        final_status = _moderation_service.evaluate_submission_moderation(
            db, published.id, is_new_submission=True
        )
    if final_status == ActivityStatus.PENDING_REVIEW:
        review_msg = (
            "Đã xác nhận thông tin. Hoạt động đã được chuyển sang hàng đợi quản trị viên duyệt."
        )
        sync_submission_outcomes_for_activity(
            db,
            raw_ids=raw_ids,
            source_activity_id=activity_id,
            new_kind=PipelineOutcomeKind.PENDING_REVIEW,
            result_activity_id=published.id,
            message_vi=review_msg,
        )
        return ConfirmationResult(
            activity_id=published.id,
            status=ActivityStatus.PENDING_REVIEW,
            message_vi=review_msg,
        )
    published_msg = "Đã xác nhận và công bố hoạt động thành công."
    sync_submission_outcomes_for_activity(
        db,
        raw_ids=raw_ids,
        source_activity_id=activity_id,
        new_kind=PipelineOutcomeKind.CREATED_PUBLISHED,
        result_activity_id=published.id,
        message_vi=published_msg,
    )
    return ConfirmationResult(
        activity_id=published.id,
        status=final_status,
        message_vi=published_msg,
    )


def submit_feedback(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
    kind: FeedbackKind,
    field: ActivityField | None = None,
    suggested_value: str | None = None,
) -> FeedbackSummary:
    """[service] Submit "Báo sai thông tin" or "Thông tin đúng" feedback on an activity."""
    return _feedback_mod.submit_feedback(
        db,
        user_id,
        activity_id,
        kind,
        field=field,
        suggested_value=suggested_value,
    )


def get_feedback_summary(
    db: Session,
    activity_id: UUID,
    viewer_user_id: UUID | None,
) -> FeedbackSummary:
    """[service] Return `FeedbackSummary` for an activity."""
    return _feedback_mod.get_feedback_summary(db, activity_id, viewer_user_id)


def list_reported_activity_ids(
    db: Session,
    activity_ids: list[UUID],
) -> list[UUID]:
    """[service] Return subset of `activity_ids` showing the report warning banner (for M7 warnings)."""
    return _feedback_mod.list_reported_activity_ids(db, activity_ids)


def answer_report(
    db: Session,
    user_id: UUID,
    task_id: UUID,
    decision: ReportDecision,
) -> ConfirmationResult:
    """[service] Resolve a `report_resolution` task (`accept` or `keep`)."""
    return _feedback_mod.answer_report(db, user_id, task_id, decision)
