"""Report threshold, feedback summary and report resolution (T9.7, CAT-05).

Owner: M9 | Layer: L5 | Status: implemented (T9.7)
Private to this module: other modules must not import it (public entries in `service.py`).
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §7
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

import app.modules.catalog.service as _catalog_service
import app.modules.moderation.service as _moderation_service
from app.contracts.activity import ActivityDTO
from app.contracts.common import Suggestion
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    FeedbackKind,
    FeedbackStatus,
    NotificationType,
    RevisionReason,
    TaskStatus,
    VerificationTaskType,
)
from app.contracts.notifications import NotificationPayload
from app.contracts.verification import (
    ConfirmationResult,
    FeedbackSummary,
    FieldReportSummary,
    ReportDecision,
    VerificationPayload,
)
from app.models.verification import (
    FEEDBACK_FIELD_ALL,
    ActivityFeedback,
    VerificationTask,
)
from app.modules.verification.forms import build_single_field_edit
from app.modules.verification.tasks import (
    DuplicateFeedbackError,
    NotFoundError,
    NotSubmitterError,
    TaskClosedError,
    ValidationError,
    _safe_notify,
    create_or_reuse_open_task,
    current_utc_now,
    dismiss_notifications_for_tasks,
    load_reportable_fields,
    load_verification_config,
    raise_app_error,
    report_threshold_for,
)


class _SubmitterFeedbackError(NotSubmitterError, ValidationError):
    """Raised when the activity submitter attempts to send feedback on their own activity."""

    code = "NOT_SUBMITTER"
    default_status = 403


class _UnauthorizedTaskOwnerError(NotFoundError, NotSubmitterError):
    """Raised when a user accesses or answers another user's verification/report task."""

    code = "NOT_FOUND"
    default_status = 404


def normalize_suggested_value(value: str | None) -> str | None:
    """[pure] Normalize a user's suggested correction value (NFC, collapse whitespace, trim).

    Returns `None` for blank strings (IO-08).

    >>> normalize_suggested_value("  Hội   trường   I  ")
    'Hội trường I'
    >>> normalize_suggested_value("   ") is None
    True
    """
    if value is None:
        return None
    norm = " ".join(unicodedata.normalize("NFC", value).split()).strip()
    return norm if norm else None


def aggregate_field_suggestions(
    entries: Sequence[tuple[UUID, str | None]],
) -> list[Suggestion]:
    """[pure] Group non-empty suggestions by normalized value and count distinct users.

    >>> u1, u2 = UUID(int=1), UUID(int=2)
    >>> res = aggregate_field_suggestions([(u1, "Phòng I.23"), (u2, "  Phòng   I.23 ")])
    >>> len(res) == 1 and res[0].value == "Phòng I.23" and res[0].users == 2
    True
    """
    users_by_val: dict[str, set[UUID]] = {}
    for uid, raw_val in entries:
        norm = normalize_suggested_value(raw_val)
        if norm is None:
            continue
        users_by_val.setdefault(norm, set()).add(uid)

    grouped = [Suggestion(value=val, users=len(uids)) for val, uids in users_by_val.items()]
    grouped.sort(key=lambda s: (-s.users, s.value))
    return grouped


def submit_feedback(
    db: Session,
    user_id: UUID,
    activity_id: UUID,
    kind: FeedbackKind,
    field: ActivityField | None = None,
    suggested_value: str | None = None,
) -> FeedbackSummary:
    """Record a student's feedback ("Báo sai thông tin" or "Thông tin đúng") on an activity."""
    activity = _catalog_service.get_activity(db, activity_id, viewer_user_id=user_id)
    if activity.status not in (ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED):
        raise_app_error(
            NotFoundError,
            "Không tìm thấy hoạt động đã công bố để gửi phản hồi.",
        )

    if activity.created_by is not None and activity.created_by == user_id:
        raise_app_error(
            _SubmitterFeedbackError,
            "Người đăng hoạt động không thể tự gửi báo sai hoặc xác nhận trên bài của mình.",
        )

    clean_suggestion: str | None = None
    if kind == FeedbackKind.CORRECT:
        db_field = FEEDBACK_FIELD_ALL
    elif kind == FeedbackKind.WRONG:
        reportable = load_reportable_fields()
        if field is None or field not in reportable:
            raise_app_error(
                ValidationError,
                "Vui lòng chọn mục thông tin cần báo sai hợp lệ.",
                details={"field": "Mục báo sai không hợp lệ."},
            )
        db_field = field.value
        clean_suggestion = normalize_suggested_value(suggested_value)
        if clean_suggestion is not None and len(clean_suggestion) > 300:
            raise_app_error(
                ValidationError,
                "Giá trị đề xuất không được vượt quá 300 ký tự.",
                details={field.value: "Tối đa 300 ký tự."},
            )
    else:
        raise_app_error(ValidationError, "Loại phản hồi không hợp lệ.")
        db_field = FEEDBACK_FIELD_ALL

    dup_stmt = select(ActivityFeedback).where(
        ActivityFeedback.user_id == user_id,
        ActivityFeedback.activity_id == activity_id,
        ActivityFeedback.field == db_field,
        ActivityFeedback.kind == kind.value,
    )
    if db.scalars(dup_stmt).first() is not None:
        raise_app_error(
            DuplicateFeedbackError,
            "Bạn đã gửi phản hồi cho mục này của hoạt động rồi.",
        )

    feedback_row = ActivityFeedback(
        id=uuid4(),
        user_id=user_id,
        activity_id=activity_id,
        kind=kind.value,
        field=db_field,
        suggested_value=clean_suggestion,
        status=FeedbackStatus.OPEN.value,
        created_at=current_utc_now(),
    )
    db.add(feedback_row)
    db.flush()

    if kind == FeedbackKind.WRONG and field is not None:
        _evaluate_report_threshold(
            db,
            activity_id=activity_id,
            submitter_user_id=activity.created_by,
            activity_title=activity.title,
            activity_status=activity.status,
            field=field,
        )

    return _build_feedback_summary(db, activity, user_id)


def _evaluate_report_threshold(
    db: Session,
    *,
    activity_id: UUID,
    submitter_user_id: UUID | None,
    activity_title: str,
    activity_status: ActivityStatus,
    field: ActivityField,
) -> None:
    """Check if open wrong reports for `field` reached the threshold (2 distinct users; 20 when the
    activity has no submitter, `report_threshold_for`) and apply Plan 4A moderation escalation."""
    cfg = load_verification_config()
    threshold = report_threshold_for(cfg, submitter_user_id)
    stmt = select(ActivityFeedback).where(
        ActivityFeedback.activity_id == activity_id,
        ActivityFeedback.kind == FeedbackKind.WRONG.value,
        ActivityFeedback.field == field.value,
        ActivityFeedback.status == FeedbackStatus.OPEN.value,
    )
    open_rows = list(db.scalars(stmt).all())
    distinct_users = {row.user_id for row in open_rows}

    # Plan 4A report escalation: applies only to PUBLISHED activities.
    if (
        activity_status == ActivityStatus.PUBLISHED
        and callable(getattr(_catalog_service, "get_activity_for_admin", None))
        and callable(getattr(_catalog_service, "moderate_activity_status", None))
    ):
        all_open_wrong = list(
            db.scalars(
                select(ActivityFeedback).where(
                    ActivityFeedback.activity_id == activity_id,
                    ActivityFeedback.kind == FeedbackKind.WRONG.value,
                    ActivityFeedback.status == FeedbackStatus.OPEN.value,
                )
            ).all()
        )
        total_distinct_reporters = len({row.user_id for row in all_open_wrong})
        _moderation_service.evaluate_report_escalation(db, activity_id, total_distinct_reporters)

    if len(distinct_users) < threshold:
        return

    suggestions = aggregate_field_suggestions(
        [(row.user_id, row.suggested_value) for row in open_rows]
    )

    if submitter_user_id is not None:
        # Check if an open REPORT_RESOLUTION task for this field already existed before this report
        existing_tasks = list(
            db.scalars(
                select(VerificationTask).where(
                    VerificationTask.user_id == submitter_user_id,
                    VerificationTask.type == VerificationTaskType.REPORT_RESOLUTION.value,
                    VerificationTask.activity_id == activity_id,
                    VerificationTask.status == TaskStatus.OPEN.value,
                )
            ).all()
        )
        already_open_for_field = False
        for t in existing_tasks:
            p = t.payload if isinstance(t.payload, dict) else {}
            if p.get("report_field") == field.value:
                already_open_for_field = True
                break

        task_dto = create_or_reuse_open_task(
            db,
            user_id=submitter_user_id,
            type=VerificationTaskType.REPORT_RESOLUTION,
            activity_id=activity_id,
            payload=VerificationPayload(
                report_field=field,
                suggestions=suggestions,
            ),
            send_notification=False,
        )
        if not already_open_for_field:
            _safe_notify(
                db,
                user_id=submitter_user_id,
                notif_type=NotificationType.REPORT_RECEIVED,
                activity_id=activity_id,
                title_vi=f"Có người báo sai thông tin: {activity_title}",
                message_vi="Có từ 2 sinh viên báo thông tin chưa chính xác. Vui lòng kiểm tra và phản hồi.",
                payload=NotificationPayload(
                    link=f"/reports/{task_dto.id}",
                    task_id=task_dto.id,
                    field=field,
                ),
            )
        return

    # Submitter account was deleted: check auto-apply policy (M09 §7)
    if (
        cfg.auto_apply_when_submitter_deleted
        and field in cfg.auto_apply_fields
        and suggestions
        and suggestions[0].users >= threshold
    ):
        winning_value = suggestions[0].value
        edit = build_single_field_edit(field, winning_value)
        _catalog_service.apply_user_changes(
            db,
            None,
            activity_id,
            edit,
            RevisionReason.REPORT_CORRECTION,
        )
        for row in open_rows:
            row.status = FeedbackStatus.APPLIED.value
        db.flush()


def get_feedback_summary(
    db: Session,
    activity_id: UUID,
    viewer_user_id: UUID | None,
) -> FeedbackSummary:
    """Build `FeedbackSummary` for an activity (`docs/03 §3.5, §4.5`)."""
    activity = _catalog_service.get_activity(db, activity_id, viewer_user_id=viewer_user_id)
    return _build_feedback_summary(db, activity, viewer_user_id)


def _build_feedback_summary(
    db: Session,
    activity: ActivityDTO,
    viewer_user_id: UUID | None,
) -> FeedbackSummary:
    activity_id = activity.id
    cfg = load_verification_config()

    rows = list(
        db.scalars(
            select(ActivityFeedback).where(ActivityFeedback.activity_id == activity_id)
        ).all()
    )

    correct_users: set[UUID] = set()
    viewer_said_correct = False
    viewer_reported_fields: list[ActivityField] = []
    by_field: dict[ActivityField, list[ActivityFeedback]] = {}

    for row in rows:
        if row.kind == FeedbackKind.CORRECT.value:
            correct_users.add(row.user_id)
            if viewer_user_id is not None and row.user_id == viewer_user_id:
                viewer_said_correct = True
        elif row.kind == FeedbackKind.WRONG.value:
            try:
                f_enum = ActivityField(row.field)
            except ValueError:
                continue
            if (
                viewer_user_id is not None
                and row.user_id == viewer_user_id
                and f_enum not in viewer_reported_fields
            ):
                viewer_reported_fields.append(f_enum)
            if row.status in (FeedbackStatus.OPEN.value, FeedbackStatus.KEPT.value):
                by_field.setdefault(f_enum, []).append(row)

    report_summaries: list[FieldReportSummary] = []
    show_banner = False
    threshold = report_threshold_for(cfg, activity.created_by)

    for f_enum in load_reportable_fields():
        f_rows = by_field.get(f_enum)
        if not f_rows:
            continue
        distinct_uids = {r.user_id for r in f_rows}
        user_count = len(distinct_uids)
        suggestions = aggregate_field_suggestions([(r.user_id, r.suggested_value) for r in f_rows])
        field_status: Literal["open", "kept"] = (
            "open" if any(r.status == FeedbackStatus.OPEN.value for r in f_rows) else "kept"
        )
        if user_count >= threshold:
            show_banner = True
        report_summaries.append(
            FieldReportSummary(
                field=f_enum,
                users=user_count,
                suggestions=suggestions,
                status=field_status,
            )
        )

    viewer_is_submitter = (
        viewer_user_id is not None
        and activity.created_by is not None
        and activity.created_by == viewer_user_id
    )

    return FeedbackSummary(
        activity_id=activity_id,
        correct_count=len(correct_users),
        reports=report_summaries,
        show_banner=show_banner,
        viewer_reported_fields=viewer_reported_fields,
        viewer_said_correct=viewer_said_correct,
        viewer_is_submitter=viewer_is_submitter,
    )


def get_admin_feedback_summary(db: Session, activity: ActivityDTO) -> FeedbackSummary:
    return _build_feedback_summary(db, activity, viewer_user_id=None)


def get_open_report_counts(db: Session) -> dict[UUID, int]:
    rows = db.execute(
        select(ActivityFeedback.activity_id, func.count())
        .where(
            ActivityFeedback.kind == FeedbackKind.WRONG.value,
            ActivityFeedback.status == FeedbackStatus.OPEN.value,
        )
        .group_by(ActivityFeedback.activity_id)
    ).all()
    return {activity_id: count for activity_id, count in rows}


def resolve_admin_reports(
    db: Session,
    activity_id: UUID,
    fields: list[ActivityField],
    decision: Literal["accept", "keep"],
) -> None:
    """Resolve open reports for exactly the reviewed fields, in the caller's transaction."""
    if not fields:
        return
    field_codes = {field.value for field in fields}
    report_status = FeedbackStatus.APPLIED if decision == "accept" else FeedbackStatus.KEPT
    reports = db.scalars(
        select(ActivityFeedback)
        .where(
            ActivityFeedback.activity_id == activity_id,
            ActivityFeedback.kind == FeedbackKind.WRONG.value,
            ActivityFeedback.status == FeedbackStatus.OPEN.value,
            ActivityFeedback.field.in_(field_codes),
        )
        .with_for_update()
    ).all()
    for report in reports:
        report.status = report_status.value

    tasks = db.scalars(
        select(VerificationTask)
        .where(
            VerificationTask.activity_id == activity_id,
            VerificationTask.type == VerificationTaskType.REPORT_RESOLUTION.value,
            VerificationTask.status == TaskStatus.OPEN.value,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    closed = [task for task in tasks if (task.payload or {}).get("report_field") in field_codes]
    if closed:
        timestamp = current_utc_now()
        for task in closed:
            task.status = TaskStatus.ANSWERED.value
            task.answer = {"decision": decision}
            task.answered_at = timestamp
        dismiss_notifications_for_tasks(db, closed)


def list_reported_activity_ids(
    db: Session,
    activity_ids: list[UUID],
) -> list[UUID]:
    """Return subset of `activity_ids` currently showing the report warning banner (for M7 warnings)."""
    if not activity_ids:
        return []
    cfg = load_verification_config()
    stmt = select(ActivityFeedback).where(
        ActivityFeedback.activity_id.in_(activity_ids),
        ActivityFeedback.kind == FeedbackKind.WRONG.value,
        ActivityFeedback.status.in_((FeedbackStatus.OPEN.value, FeedbackStatus.KEPT.value)),
    )
    rows = list(db.scalars(stmt).all())
    users_per_activity_field: dict[tuple[UUID, str], set[UUID]] = {}
    for row in rows:
        users_per_activity_field.setdefault((row.activity_id, row.field), set()).add(row.user_id)

    most_reporters: dict[UUID, int] = {}
    for (act_id, _field), uids in users_per_activity_field.items():
        most_reporters[act_id] = max(most_reporters.get(act_id, 0), len(uids))

    flagged: set[UUID] = set()
    for act_id, users in most_reporters.items():
        if users < cfg.report_threshold_users:
            continue
        if users < cfg.report_threshold_users_no_submitter:
            # Between the two thresholds the submitter decides: no submitter, no banner yet.
            try:
                created_by = _catalog_service.get_activity(
                    db, act_id, viewer_user_id=None
                ).created_by
            except Exception:
                continue
            if users < report_threshold_for(cfg, created_by):
                continue
        flagged.add(act_id)
    return [aid for aid in activity_ids if aid in flagged]


def answer_report(
    db: Session,
    user_id: UUID,
    task_id: UUID,
    decision: ReportDecision,
) -> ConfirmationResult:
    """Resolve a `REPORT_RESOLUTION` task as the activity submitter (`accept` or `keep`)."""
    task_row = db.scalars(select(VerificationTask).where(VerificationTask.id == task_id)).first()
    if task_row is None or task_row.type != VerificationTaskType.REPORT_RESOLUTION.value:
        raise_app_error(NotFoundError, "Không tìm thấy yêu cầu xử lý báo sai thông tin.")

    assert task_row is not None
    if task_row.user_id != user_id:
        raise_app_error(
            _UnauthorizedTaskOwnerError,
            "Chỉ người đăng hoạt động mới có quyền xử lý báo cáo này.",
        )

    if task_row.status != TaskStatus.OPEN.value:
        raise_app_error(
            TaskClosedError,
            "Báo cáo này đã được xử lý hoặc đã hết hạn.",
        )

    activity = _catalog_service.get_activity(db, task_row.activity_id, viewer_user_id=user_id)
    if activity.created_by != user_id:
        raise_app_error(
            _UnauthorizedTaskOwnerError,
            "Chỉ người đăng hoạt động mới có quyền xử lý báo cáo này.",
        )

    # Match the admin lock order (activity first, task second) and recheck a task
    # that may have closed while this request waited for the activity lock.
    _catalog_service.admin_catalog.lock_version(db, activity.id, activity.updated_at)
    task_row = db.scalars(
        select(VerificationTask)
        .where(VerificationTask.id == task_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if task_row is None or task_row.status != TaskStatus.OPEN.value:
        raise_app_error(TaskClosedError, "Báo cáo này đã được xử lý hoặc đã hết hạn.")
    assert task_row is not None

    payload = (
        task_row.payload
        if isinstance(task_row.payload, VerificationPayload)
        else VerificationPayload.model_validate(task_row.payload or {})
    )
    report_field = payload.report_field
    if report_field is None:
        raise_app_error(ValidationError, "Báo cáo thiếu thông tin trường cần đính chính.")
    assert report_field is not None

    fb_rows = list(
        db.scalars(
            select(ActivityFeedback).where(
                ActivityFeedback.activity_id == task_row.activity_id,
                ActivityFeedback.kind == FeedbackKind.WRONG.value,
                ActivityFeedback.field == report_field.value,
                ActivityFeedback.status.in_((FeedbackStatus.OPEN.value, FeedbackStatus.KEPT.value)),
            )
        ).all()
    )

    if decision.decision == "accept":
        edit = decision.edit
        if edit is None or not edit.model_fields_set:
            if payload.suggestions:
                edit = build_single_field_edit(report_field, payload.suggestions[0].value)
            else:
                raise_app_error(
                    ValidationError,
                    "Vui lòng nhập giá trị đính chính cho mục được báo sai.",
                    details={report_field.value: "Vui lòng nhập giá trị mới."},
                )
        assert edit is not None
        _catalog_service.apply_user_changes(
            db,
            user_id,
            task_row.activity_id,
            edit,
            RevisionReason.REPORT_CORRECTION,
        )
        for row in fb_rows:
            row.status = FeedbackStatus.APPLIED.value
        message_vi = "Đã cập nhật thông tin hoạt động theo phản hồi."
    else:
        for row in fb_rows:
            if row.status == FeedbackStatus.OPEN.value:
                row.status = FeedbackStatus.KEPT.value
        message_vi = "Người đăng đã kiểm tra và giữ nguyên"

    task_row.status = TaskStatus.ANSWERED.value
    task_row.answer = decision.model_dump(mode="json")
    task_row.answered_at = current_utc_now()
    db.flush()

    updated_activity = _catalog_service.get_activity(
        db, task_row.activity_id, viewer_user_id=user_id
    )
    return ConfirmationResult(
        activity_id=task_row.activity_id,
        status=updated_activity.status,
        message_vi=message_vi,
    )
