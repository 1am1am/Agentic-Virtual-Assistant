"""Verification tasks, confirmation, feedback, report resolution and list_reported_activity_ids.

Owner: M9 | Layer: L5 | Status: implemented (T9.5, T9.6, T9.7, T9.8)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.5; docs/handoff/Module_IO_Rules.md §10.9
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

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
    raise_app_error,
    row_to_task_dto,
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
            VerificationTask.type.in_(
                (
                    VerificationTaskType.UNCERTAIN_FIELDS.value,
                    VerificationTaskType.POSSIBLE_DUPLICATE.value,
                    VerificationTaskType.CONFLICTING_UPDATE.value,
                )
            ),
        )
        .order_by(VerificationTask.created_at.asc())
    )
    return list(db.scalars(stmt).all())


def get_confirmation_view(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
) -> ConfirmationView:
    """[service] Load `ConfirmationView` for `/confirm/{activity_id}` (submitter / task owner only)."""
    activity = _catalog_service.get_activity(db, activity_id, viewer_user_id=user_id)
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
    rows: list[VerificationTask],
    answer: ConfirmationAnswer,
    now_dt: datetime,
) -> None:
    dumped = answer.model_dump(mode="json")
    for row in rows:
        row.status = TaskStatus.ANSWERED.value
        row.answer = dumped
        row.answered_at = now_dt


def submit_confirmation(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
    answer: ConfirmationAnswer,
) -> ConfirmationResult:
    """[service] Apply the submitter's confirmation or conflict-resolution decision (M09 §7)."""
    open_rows = _load_open_activity_tasks_for_user(db, user_id, activity_id)

    if not open_rows:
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
    now_dt = current_utc_now()

    # Case 1: Submitter says "Không phải hoạt động"
    if not answer.is_activity:
        _catalog_service.reject_activity(db, user_id, activity_id, RejectReason.NOT_ACTIVITY)
        _mark_tasks_answered(open_rows, answer, now_dt)
        db.flush()
        return ConfirmationResult(
            activity_id=activity_id,
            status=ActivityStatus.REJECTED,
            message_vi="Đã đánh dấu không phải hoạt động và loại khỏi danh mục.",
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
            _mark_tasks_answered(open_rows, answer, now_dt)
            db.flush()
            return ConfirmationResult(
                activity_id=activity_id,
                status=activity.status,
                message_vi="Đã ghi nhận thông báo không áp dụng cho hoạt động này; giữ nguyên thông tin hiện tại.",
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
            _mark_tasks_answered(open_rows, answer, now_dt)
            db.flush()
            return ConfirmationResult(
                activity_id=target_activity_id,
                status=ActivityStatus.CANCELLED,
                message_vi="Đã xác nhận hủy hoạt động theo thông báo cập nhật.",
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
                _mark_tasks_answered(open_rows, answer, now_dt)
                db.flush()
                updated = _catalog_service.get_activity(
                    db, target_activity_id, viewer_user_id=user_id
                )
                return ConfirmationResult(
                    activity_id=target_activity_id,
                    status=updated.status,
                    message_vi="Đã xác nhận tạm hoãn và cập nhật lịch mới cho hoạt động.",
                )
            _mark_tasks_answered(open_rows, answer, now_dt)
            db.flush()
            return ConfirmationResult(
                activity_id=target_activity_id,
                status=target.status,
                message_vi="Đã ghi nhận thông báo tạm hoãn; giữ nguyên lịch hiện tại cho đến khi có lịch mới.",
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
        _mark_tasks_answered(open_rows, answer, now_dt)
        db.flush()
        updated = _catalog_service.get_activity(db, activity_id, viewer_user_id=user_id)
        return ConfirmationResult(
            activity_id=activity_id,
            status=updated.status,
            message_vi="Đã cập nhật thông tin hoạt động theo lựa chọn của bạn.",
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
        _mark_tasks_answered(open_rows, answer, now_dt)
        db.flush()
        if callable(getattr(_catalog_service, "get_activity_for_admin", None)) and callable(
            getattr(_catalog_service, "moderate_activity_status", None)
        ):
            _moderation_service.evaluate_submission_moderation(
                db, target_id, is_new_submission=False
            )
        merged_target = _catalog_service.get_activity(db, target_id, viewer_user_id=user_id)
        return ConfirmationResult(
            activity_id=target_id,
            status=merged_target.status,
            message_vi="Đã gộp thông báo vào hoạt động đã có trong danh mục.",
        )

    published = _catalog_service.publish_activity(
        db,
        user_id,
        activity_id,
        answer.edit,
        confirmed_fields,
    )
    _mark_tasks_answered(open_rows, answer, now_dt)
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
        return ConfirmationResult(
            activity_id=published.id,
            status=ActivityStatus.PENDING_REVIEW,
            message_vi="Đã xác nhận thông tin. Hoạt động đã được chuyển sang hàng đợi quản trị viên duyệt.",
        )
    return ConfirmationResult(
        activity_id=published.id,
        status=published.status,
        message_vi="Đã xác nhận và công bố hoạt động thành công.",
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
