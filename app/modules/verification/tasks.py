"""Task creation, configuration loading and outcome -> task mapping (T9.3, T9.5).

Owner: M9 | Layer: L5 | Status: implemented (T9.3, T9.5)
Private to this module: other modules must not import it (public entry: `service.create_task`).
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.core.errors as _core_errors
import app.modules.notifications.service as _notifications_service
from app.contracts.activity import ActivityEdit, SessionEdit, UpsertOutcome
from app.contracts.common import UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    DuplicateDecision,
    NoticeKind,
    NotificationType,
    PipelineOutcomeKind,
    TaskStatus,
    VerificationTaskType,
)
from app.contracts.extraction import NormalizedActivity
from app.contracts.ingestion import PipelineOutcome
from app.contracts.notifications import NotificationPayload
from app.contracts.verification import VerificationPayload, VerificationTaskDTO
from app.core.timeutil import now as _timeutil_now
from app.core.timeutil import to_local as _timeutil_to_local
from app.models.ingestion import RawAnnouncement
from app.models.verification import VerificationTask

_REPO_ROOT = Path(__file__).resolve().parents[3]
_VERIFICATION_CONFIG_PATH = _REPO_ROOT / "data" / "config" / "verification.yaml"
_REPORT_FIELDS_PATH = _REPO_ROOT / "data" / "vocab" / "report_fields.yaml"
_ACTIVITY_FIELDS_PATH = _REPO_ROOT / "data" / "vocab" / "activity_fields.yaml"


class _FallbackAppError(Exception):
    """Fallback AppError when app.core.errors is not bound."""

    code: str = "INTERNAL"
    default_status: int = 500

    def __init__(
        self,
        message_vi: str,
        *,
        code: str | None = None,
        status: int | None = None,
        details: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message_vi)
        self.code = code or self.__class__.code
        self.message_vi = message_vi
        self.status = status if status is not None else self.__class__.default_status
        self.details = details


class _FallbackValidationError(_FallbackAppError):
    code = "VALIDATION_ERROR"
    default_status = 422


class _FallbackNotFoundError(_FallbackAppError):
    code = "NOT_FOUND"
    default_status = 404


class _FallbackTaskClosedError(_FallbackAppError):
    code = "TASK_CLOSED"
    default_status = 409


class _FallbackNotSubmitterError(_FallbackAppError):
    code = "NOT_SUBMITTER"
    default_status = 403


class _FallbackDuplicateFeedbackError(_FallbackAppError):
    code = "DUPLICATE_FEEDBACK"
    default_status = 409


class _FallbackInvalidStateError(_FallbackAppError):
    code = "INVALID_STATE"
    default_status = 409


ValidationError: type[Exception] = getattr(
    _core_errors, "ValidationError", _FallbackValidationError
)
NotFoundError: type[Exception] = getattr(_core_errors, "NotFoundError", _FallbackNotFoundError)
TaskClosedError: type[Exception] = getattr(
    _core_errors, "TaskClosedError", _FallbackTaskClosedError
)
NotSubmitterError: type[Exception] = getattr(
    _core_errors, "NotSubmitterError", _FallbackNotSubmitterError
)
DuplicateFeedbackError: type[Exception] = getattr(
    _core_errors, "DuplicateFeedbackError", _FallbackDuplicateFeedbackError
)
InvalidStateError: type[Exception] = getattr(
    _core_errors, "InvalidStateError", _FallbackInvalidStateError
)


def raise_app_error(
    err_cls: type[Exception],
    message_vi: str,
    *,
    details: dict[str, str] | None = None,
) -> Any:
    """Instantiate and raise an AppError subclass across skeleton/real M1 implementations."""
    try:
        if details is not None:
            raise err_cls(message_vi=message_vi, details=details)
        raise err_cls(message_vi=message_vi)
    except TypeError:
        try:
            if details is not None:
                raise err_cls(message_vi, details=details)
            raise err_cls(message_vi)
        except TypeError:
            raise err_cls(message_vi) from None


def current_utc_now() -> datetime:
    """Return timezone-aware UTC `now()` from `app.core.timeutil.now()`."""
    return _timeutil_now()


def local_today_date() -> Any:
    """Return current local date in `Asia/Ho_Chi_Minh`."""
    return _timeutil_to_local(_timeutil_now()).date()


@dataclass(frozen=True)
class VerificationConfig:
    """Parsed configuration from `data/config/verification.yaml`."""

    task_expiry_days: int = 14
    report_threshold_users: int = 2
    report_threshold_users_no_submitter: int = 20
    auto_apply_when_submitter_deleted: bool = True
    auto_apply_fields: tuple[ActivityField, ...] = (
        ActivityField.TITLE,
        ActivityField.ORGANIZER,
        ActivityField.LOCATION,
        ActivityField.REGISTRATION_URL,
    )


def report_threshold_for(cfg: VerificationConfig, submitter_user_id: UUID | None) -> int:
    """[pure] Distinct reporters of one field needed for the banner: higher without a submitter.

    >>> report_threshold_for(VerificationConfig(), None)
    20
    >>> from uuid import uuid4
    >>> report_threshold_for(VerificationConfig(), uuid4())
    2
    """
    if submitter_user_id is None:
        return cfg.report_threshold_users_no_submitter
    return cfg.report_threshold_users


@lru_cache(maxsize=1)
def load_verification_config(path: Path | None = None) -> VerificationConfig:
    """Load verification config from `data/config/verification.yaml`."""
    target = path or _VERIFICATION_CONFIG_PATH
    with target.open("r", encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f) or {}
    auto_fields = tuple(
        ActivityField(str(f)) for f in (raw.get("auto_apply_fields") or []) if str(f)
    )
    return VerificationConfig(
        task_expiry_days=int(raw.get("task_expiry_days", 14)),
        report_threshold_users=int(raw.get("report_threshold_users", 2)),
        report_threshold_users_no_submitter=int(raw.get("report_threshold_users_no_submitter", 20)),
        auto_apply_when_submitter_deleted=bool(raw.get("auto_apply_when_submitter_deleted", True)),
        auto_apply_fields=auto_fields,
    )


@lru_cache(maxsize=1)
def load_reportable_fields(path: Path | None = None) -> tuple[ActivityField, ...]:
    """Load reportable `ActivityField` values from `data/vocab/report_fields.yaml` (IO-27)."""
    target = path or _REPORT_FIELDS_PATH
    with target.open("r", encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f) or {}
    fields_raw = raw.get("fields") or []
    return tuple(ActivityField(str(item)) for item in fields_raw)


@lru_cache(maxsize=1)
def load_activity_field_labels(path: Path | None = None) -> dict[ActivityField, str]:
    """Load Vietnamese labels for each `ActivityField` from `data/vocab/activity_fields.yaml`."""
    target = path or _ACTIVITY_FIELDS_PATH
    with target.open("r", encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f) or {}
    result: dict[ActivityField, str] = {}
    for key, val in raw.items():
        try:
            field_enum = ActivityField(str(key))
        except ValueError:
            continue
        if isinstance(val, dict):
            result[field_enum] = str(val.get("label_vi") or val.get("label") or key)
        else:
            result[field_enum] = str(val)
    return result


def row_to_task_dto(row: VerificationTask) -> VerificationTaskDTO:
    """Convert a `VerificationTask` ORM row to `VerificationTaskDTO`."""
    payload = (
        row.payload
        if isinstance(row.payload, VerificationPayload)
        else VerificationPayload.model_validate(row.payload or {})
    )
    created_at = row.created_at if row.created_at is not None else current_utc_now()
    return VerificationTaskDTO(
        id=row.id,
        type=VerificationTaskType(row.type),
        user_id=row.user_id,
        activity_id=row.activity_id,
        candidate_activity_id=row.candidate_activity_id,
        raw_announcement_id=row.raw_announcement_id,
        payload=payload,
        status=TaskStatus(row.status),
        created_at=created_at,
        expires_at=row.expires_at,
    )


def _safe_notify(
    db: Session,
    *,
    user_id: UUID,
    notif_type: NotificationType,
    activity_id: UUID | None,
    title_vi: str,
    message_vi: str,
    payload: NotificationPayload,
) -> None:
    """Call M4 `notifications.service.notify` if implemented; no-op when M4 is still a skeleton."""
    notify_fn = getattr(_notifications_service, "notify", None)
    if callable(notify_fn):
        notify_fn(
            db,
            user_id,
            notif_type,
            activity_id,
            title_vi,
            message_vi,
            payload=payload,
            due_at=None,
        )


def _safe_dismiss_verification_notifications(
    db: Session,
    user_id: UUID,
    task_ids: Sequence[UUID],
) -> int:
    """Call M4 `notifications.service.dismiss_verification_notifications` if implemented."""
    unique_ids = list(dict.fromkeys(task_ids))
    if not unique_ids:
        return 0
    dismiss_fn = getattr(_notifications_service, "dismiss_verification_notifications", None)
    if not callable(dismiss_fn) or not hasattr(db, "execute"):
        return 0
    return int(dismiss_fn(db, user_id, unique_ids) or 0)


def dismiss_notifications_for_tasks(
    db: Session,
    rows: Sequence[VerificationTask],
) -> int:
    """Dismiss `verification_needed` notifications for every closed task row, grouped by user."""
    by_user: dict[UUID, list[UUID]] = {}
    for row in rows:
        by_user.setdefault(row.user_id, []).append(row.id)
    total = 0
    for uid, tids in by_user.items():
        total += _safe_dismiss_verification_notifications(db, uid, tids)
    return total


def create_or_reuse_open_task(
    db: Session,
    user_id: UUID,
    type: VerificationTaskType,
    activity_id: UUID,
    payload: VerificationPayload,
    candidate_activity_id: UUID | None = None,
    raw_announcement_id: UUID | None = None,
    *,
    send_notification: bool = True,
) -> VerificationTaskDTO:
    """Create or supersede an open verification task (idempotent per INV-12).

    Matches `(user_id, type, activity_id, coalesce(payload.report_field, ''))` where `status='open'`.
    Sends a `VERIFICATION_NEEDED` notification (unless `send_notification=False`).
    """
    cfg = load_verification_config()
    now_dt = current_utc_now()
    expires_at = now_dt + timedelta(days=cfg.task_expiry_days)
    target_report_field = payload.report_field.value if payload.report_field is not None else ""

    stmt = select(VerificationTask).where(
        VerificationTask.user_id == user_id,
        VerificationTask.type == type.value,
        VerificationTask.activity_id == activity_id,
        VerificationTask.status == TaskStatus.OPEN.value,
    )
    open_rows = list(db.scalars(stmt).all())
    existing: VerificationTask | None = None
    for row in open_rows:
        row_payload = (
            row.payload
            if isinstance(row.payload, dict)
            else (
                row.payload.model_dump(mode="json")
                if isinstance(row.payload, VerificationPayload)
                else {}
            )
        )
        row_rf = str(row_payload.get("report_field") or "")
        if row_rf == target_report_field:
            existing = row
            break

    payload_json = payload.model_dump(mode="json")
    if existing is not None:
        existing.payload = payload_json
        if candidate_activity_id is not None:
            existing.candidate_activity_id = candidate_activity_id
        if raw_announcement_id is not None:
            existing.raw_announcement_id = raw_announcement_id
        db.flush()
        dto = row_to_task_dto(existing)
    else:
        new_row = VerificationTask(
            id=uuid4(),
            type=type.value,
            user_id=user_id,
            activity_id=activity_id,
            candidate_activity_id=candidate_activity_id,
            raw_announcement_id=raw_announcement_id,
            payload=payload_json,
            status=TaskStatus.OPEN.value,
            answer=None,
            answered_at=None,
            created_at=now_dt,
            expires_at=expires_at,
        )
        db.add(new_row)
        db.flush()
        dto = row_to_task_dto(new_row)

    if send_notification:
        link = (
            f"/reports/{dto.id}"
            if type == VerificationTaskType.REPORT_RESOLUTION
            else f"/confirm/{activity_id}"
        )
        _safe_notify(
            db,
            user_id=user_id,
            notif_type=NotificationType.VERIFICATION_NEEDED,
            activity_id=activity_id,
            title_vi="Hoạt động cần bạn kiểm tra và xác nhận",
            message_vi="Vui lòng kiểm tra các thông tin được tô sáng trước khi công bố hoạt động.",
            payload=NotificationPayload(
                link=link,
                task_id=dto.id,
                field=payload.report_field,
            ),
        )
    return dto


@dataclass(frozen=True)
class PlannedTaskSpec:
    """Pure specification of a verification task to create from an `UpsertOutcome`."""

    type: VerificationTaskType
    payload: VerificationPayload
    candidate_activity_id: UUID | None = None


def build_notice_edit_from_normalized(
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
    """[pure] Map a catalog `UpsertOutcome` and extracted `uncertain_fields` to tasks and `PipelineOutcome`.

    Follows the table in `docs/modules/M09_Ingestion_and_User_Verification.md` §7 and
    `docs/handoff/Module_IO_Rules.md` §10.9:
    - created, published -> no task, `created_published`
    - created, pending (uncertain), no candidate -> `uncertain_fields` task, `needs_confirmation`
    - POSSIBLE (candidate present) -> `possible_duplicate` (+ `uncertain_fields` if any), `needs_confirmation`
    - SAME (`created=False`), no conflicts -> no task, `merged` ("Hoạt động này đã có")
    - SAME (`created=False`) with conflicts / cancellation_conflict -> `conflicting_update`, `merged_needs_confirmation`
    - Targetless notice (`created=False` and `activity_id=None` / `notice_target_missing=True`) -> no task, `notice_target_not_found`
    """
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

        return (
            specs,
            PipelineOutcome(
                kind=PipelineOutcomeKind.CREATED_PUBLISHED,
                activity_id=outcome.activity_id,
                message_vi="Đã tạo và công bố hoạt động thành công.",
            ),
        )

    # Not created -> merged into an existing activity (SAME)
    if outcome.conflicts or outcome.cancellation_conflict or outcome.needs_user_confirmation:
        if outcome.cancellation_conflict:
            extracted_kind = (
                norm_activity.notice.kind
                if norm_activity is not None and norm_activity.notice.kind != NoticeKind.NONE
                else NoticeKind.UNCLEAR
            )
            notice_target_ids = list(getattr(outcome, "notice_target_ids", []) or [])
            notice_edit = build_notice_edit_from_normalized(norm_activity, extracted_kind)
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


_PENDING_SUBMISSION_OUTCOME_KINDS = frozenset(
    {
        PipelineOutcomeKind.NEEDS_CONFIRMATION.value,
        PipelineOutcomeKind.MERGED_NEEDS_CONFIRMATION.value,
    }
)


def sync_submission_outcomes_for_activity(
    db: Session,
    *,
    raw_ids: Sequence[UUID | None],
    source_activity_id: UUID,
    new_kind: PipelineOutcomeKind,
    result_activity_id: UUID | None,
    message_vi: str,
) -> int:
    """Update stale `needs_confirmation` / `merged_needs_confirmation` entries on linked submissions.

    Replaces only the outcome entry whose `activity_id == source_activity_id` and whose kind is
    still awaiting confirmation, preserving other activities in multi-activity announcements.
    Assigns a new list to `RawAnnouncement.outcome` so SQLAlchemy marks the JSONB column dirty.
    """
    unique_raw_ids = list(dict.fromkeys(rid for rid in raw_ids if rid is not None))
    if not unique_raw_ids:
        return 0

    target_str = str(source_activity_id)
    replacement = PipelineOutcome(
        kind=new_kind,
        activity_id=result_activity_id,
        message_vi=message_vi,
    ).model_dump(mode="json")

    updated_rows = 0
    for rid in unique_raw_ids:
        row = db.scalars(select(RawAnnouncement).where(RawAnnouncement.id == rid)).first()
        if row is None or not row.outcome:
            continue
        changed = False
        new_outcomes: list[Any] = []
        for item in row.outcome:
            data = item.model_dump(mode="json") if isinstance(item, PipelineOutcome) else item
            if (
                isinstance(data, dict)
                and str(data.get("activity_id") or "") == target_str
                and str(data.get("kind") or "") in _PENDING_SUBMISSION_OUTCOME_KINDS
            ):
                new_outcomes.append(dict(replacement))
                changed = True
            else:
                new_outcomes.append(item)
        if changed:
            row.outcome = new_outcomes
            updated_rows += 1
    if updated_rows:
        db.flush()
    return updated_rows
