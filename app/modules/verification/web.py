"""/confirm, /tasks, /reports, feedback routes and partials, submitter edit, refetch (T9.5–T9.8).

Owner: M9 | Layer: L5 (edge) | Status: implemented (T9.5, T9.6, T9.7, T9.8)
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request as StarletteRequest

import app.modules.catalog.service as _catalog_service
import app.modules.ingestion.service as _ingestion_service
from app.contracts.activity import ActivityDTO, FieldConflict
from app.contracts.common import CurrentUser, UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    FeedbackKind,
    NoticeAction,
    RawStatus,
    RevisionReason,
    TaskStatus,
    VerificationTaskType,
)
from app.contracts.verification import (
    ConfirmationAnswer,
    ConfirmationResult,
    ConfirmationView,
    ReportDecision,
    VerificationTaskDTO,
)
from app.core.deps import get_db, require_user
from app.core.templating import templates
from app.models.verification import VerificationTask
from app.modules.drl.regulation import get_active_regulation
from app.modules.verification import admin_web
from app.modules.verification import service as verification_service
from app.modules.verification.diff import (
    build_conflict_diffs,
    build_duplicate_comparison_diffs,
)
from app.modules.verification.forms import (
    build_single_field_edit,
    parse_activity_edit_from_form,
    validate_merge_conflict_choices,
)
from app.modules.verification.tasks import (
    InvalidStateError,
    NotFoundError,
    NotSubmitterError,
    TaskClosedError,
    ValidationError,
    load_activity_field_labels,
    load_reportable_fields,
    row_to_task_dto,
)
from app.web.filters import register_filters

router = APIRouter()
admin_router = admin_web.router
admin_web.active_regulation = get_active_regulation  # edge binding (IO-05, IO-14)

register_filters(templates.env)

get_db_dep = get_db
require_user_dep = require_user

_RESERVED_CONTEXT_KEYS = frozenset(
    {"request", "csrf_token", "csrf_field_name", "is_authenticated", "current_path"}
)


def _ensure_request(request_obj: Any) -> Request:
    if isinstance(request_obj, StarletteRequest) and "app" in request_obj.scope:
        return request_obj
    from types import SimpleNamespace

    path = request_obj.url.path if isinstance(request_obj, StarletteRequest) else "/"
    return StarletteRequest(
        {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [],
            "query_string": b"",
            "app": SimpleNamespace(state=SimpleNamespace(settings=None)),
        }
    )


def render_template(
    template_name: str,
    context: dict[str, Any],
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """Render a template through the shared `app.core.templating.templates` environment."""
    register_filters(templates.env)
    request = _ensure_request(context.get("request"))
    clean_context = {k: v for k, v in context.items() if k not in _RESERVED_CONTEXT_KEYS}
    return templates.TemplateResponse(
        request,
        template_name,
        clean_context,
        status_code=status_code,
        headers=headers,
    )


def _redirect_or_hx(request: Request, url: str) -> Response:
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=200, headers={"HX-Redirect": url})
    return RedirectResponse(url=url, status_code=303)


def _confirmation_raw_id(view: ConfirmationView) -> UUID | None:
    return next(
        (task.raw_announcement_id for task in view.tasks if task.raw_announcement_id is not None),
        None,
    )


def _post_confirmation_redirect_url(
    view: ConfirmationView,
    result: ConfirmationResult,
) -> str:
    """Return `/submissions/{raw_id}` when the confirmation came from a submission, else activity/tasks."""
    raw_id = _confirmation_raw_id(view)
    if raw_id is not None:
        return f"/submissions/{raw_id}"
    if result.status == ActivityStatus.REJECTED or result.activity_id is None:
        return "/tasks"
    return f"/activities/{result.activity_id}"


def _build_uncertain_map(view: ConfirmationView) -> dict[str, UncertainField]:
    mapping: dict[str, UncertainField] = {}
    for task in view.tasks:
        if task.type == VerificationTaskType.UNCERTAIN_FIELDS:
            for uf in task.payload.uncertain_fields:
                mapping[uf.field.value] = uf
    for uf in view.activity.uncertain_fields:
        mapping.setdefault(uf.field.value, uf)
    return mapping


def _is_conflict_only_view(view: ConfirmationView) -> bool:
    return view.activity.status != ActivityStatus.PENDING_CONFIRMATION and any(
        t.type == VerificationTaskType.CONFLICTING_UPDATE for t in view.tasks
    )


def _has_duplicate_task(view: ConfirmationView) -> bool:
    return any(t.type == VerificationTaskType.POSSIBLE_DUPLICATE for t in view.tasks)


def _all_task_conflicts(view: ConfirmationView) -> list[FieldConflict]:
    items: list[FieldConflict] = []
    for task in view.tasks:
        items.extend(task.payload.conflicts)
    return items


def _notice_targets(db: Session, view: ConfirmationView) -> dict[UUID, ActivityDTO]:
    """Load public details for targets on the user's open notice."""
    targets = {view.activity.id: view.activity}
    ids = {target_id for task in view.tasks for target_id in task.payload.notice_target_ids}
    if ids - targets.keys():
        for activity in _catalog_service.get_activities(db, list(ids - targets.keys())):
            targets[activity.id] = activity
    return targets


def _render_closed_confirmation(
    request: Request,
    user: CurrentUser,
    closed_state: verification_service.ClosedConfirmationState,
) -> HTMLResponse:
    return render_template(
        "verification/closed.html",
        {
            "request": request,
            "current_user": user,
            "closed_state": closed_state,
        },
        status_code=200,
    )


def _confirm_context(
    request: Request,
    user: CurrentUser,
    view: ConfirmationView,
    *,
    confirm_step: Literal["duplicate", "review"],
    form_values: dict[str, Any] | None = None,
    field_errors: dict[str, str] | None = None,
    error_message_vi: str | None = None,
) -> dict[str, Any]:
    comparison_diffs = (
        build_duplicate_comparison_diffs(view.candidate, view.activity)
        if view.candidate is not None
        else {}
    )
    return {
        "request": request,
        "current_user": user,
        "view": view,
        "confirm_step": confirm_step,
        "has_duplicate_task": _has_duplicate_task(view),
        "comparison_diffs": comparison_diffs,
        "uncertain_map": _build_uncertain_map(view),
        "field_labels": load_activity_field_labels(),
        "form_values": form_values or {},
        "field_errors": field_errors or {},
        "error_message_vi": error_message_vi,
    }


def _conflict_context(
    db: Session,
    request: Request,
    user: CurrentUser,
    view: ConfirmationView,
    *,
    merge_mode: bool = False,
    merge_conflicts: list[FieldConflict] | None = None,
    form_values: dict[str, Any] | None = None,
    field_errors: dict[str, str] | None = None,
    error_message_vi: str | None = None,
) -> dict[str, Any]:
    conflicts_for_diff = (
        merge_conflicts if merge_mode and merge_conflicts is not None else _all_task_conflicts(view)
    )
    return {
        "request": request,
        "current_user": user,
        "view": view,
        "merge_mode": merge_mode,
        "merge_conflicts": merge_conflicts or [],
        "conflict_diffs": build_conflict_diffs(conflicts_for_diff),
        "notice_targets": {} if merge_mode else _notice_targets(db, view),
        "uncertain_map": _build_uncertain_map(view),
        "field_labels": load_activity_field_labels(),
        "form_values": form_values or {},
        "field_errors": field_errors or {},
        "error_message_vi": error_message_vi,
    }


@router.get("/confirm/{activity_id}", response_class=HTMLResponse)
def get_confirm_page(
    request: Request,
    activity_id: UUID,
    choice: str | None = Query(default=None),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    try:
        view = verification_service.get_confirmation_view(db, user.id, activity_id)
    except (NotFoundError, TaskClosedError):
        closed_state = verification_service._get_closed_confirmation_state(db, user.id, activity_id)
        if closed_state is not None:
            return _render_closed_confirmation(request, user, closed_state)
        raise

    if _is_conflict_only_view(view):
        return render_template(
            "verification/conflict.html",
            _conflict_context(db, request, user, view, merge_mode=False),
        )

    if _has_duplicate_task(view) and view.candidate is not None:
        if choice == "same":
            merge_conflicts = verification_service._get_merge_conflicts(
                db, user.id, activity_id, view.candidate.id
            )
            if merge_conflicts:
                return render_template(
                    "verification/conflict.html",
                    _conflict_context(
                        db,
                        request,
                        user,
                        view,
                        merge_mode=True,
                        merge_conflicts=merge_conflicts,
                    ),
                )
        if choice == "different":
            return render_template(
                "verification/confirm.html",
                _confirm_context(
                    request,
                    user,
                    view,
                    confirm_step="review",
                    form_values={"duplicate_choice": "different"},
                ),
            )
        return render_template(
            "verification/confirm.html",
            _confirm_context(request, user, view, confirm_step="duplicate"),
        )

    return render_template(
        "verification/confirm.html",
        _confirm_context(request, user, view, confirm_step="review"),
    )


@router.post("/confirm/{activity_id}")
async def post_confirm_page(
    request: Request,
    activity_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    form = await request.form()
    try:
        view_before = verification_service.get_confirmation_view(db, user.id, activity_id)
    except (NotFoundError, TaskClosedError):
        closed_state = verification_service._get_closed_confirmation_state(db, user.id, activity_id)
        if closed_state is not None:
            return _render_closed_confirmation(request, user, closed_state)
        raise

    is_activity_raw = str(form.get("is_activity", "true")).lower()
    is_activity = is_activity_raw not in ("false", "0", "no")

    if not is_activity:
        result = verification_service.submit_confirmation(
            db, user.id, activity_id, ConfirmationAnswer(is_activity=False)
        )
        return _redirect_or_hx(request, _post_confirmation_redirect_url(view_before, result))

    confirm_step = str(form.get("confirm_step") or "").strip().lower()
    dup_raw = form.get("duplicate_choice")
    duplicate_choice: Literal["same", "different"] | None = (
        dup_raw if dup_raw in ("same", "different") else None  # type: ignore[assignment]
    )

    confirmed_fields: list[ActivityField] = []
    if hasattr(form, "getlist"):
        raw_confirmed = form.getlist("confirmed_fields")
    else:
        val = form.get("confirmed_fields")
        raw_confirmed = [val] if val else []
    for item in raw_confirmed:
        try:
            confirmed_fields.append(ActivityField(str(item)))
        except ValueError:
            continue

    field_choices: dict[ActivityField, Literal["existing", "new"]] = {}
    for k in form:
        if k.startswith("choice_"):
            f_name = k[len("choice_") :]
            choice_val = str(form.get(k) or "")
            if f_name != ActivityField.STATUS.value and choice_val in ("existing", "new"):
                try:
                    field_choices[ActivityField(f_name)] = choice_val  # type: ignore[assignment]
                except ValueError:
                    continue

    # Step 1: Decide "Cùng hoạt động" or "Khác hoạt động" before opening follow-up screens.
    if (
        confirm_step == "duplicate"
        and _has_duplicate_task(view_before)
        and view_before.candidate is not None
    ):
        if duplicate_choice not in ("same", "different"):
            return render_template(
                "verification/confirm.html",
                _confirm_context(
                    request,
                    user,
                    view_before,
                    confirm_step="duplicate",
                    field_errors={"duplicate_choice": "Vui lòng chọn một phương án."},
                    error_message_vi="Vui lòng chọn 'Cùng hoạt động' hoặc 'Khác hoạt động'.",
                ),
                status_code=422,
            )
        if duplicate_choice == "same":
            merge_conflicts = verification_service._get_merge_conflicts(
                db, user.id, activity_id, view_before.candidate.id
            )
            if merge_conflicts:
                return _redirect_or_hx(request, f"/confirm/{activity_id}?choice=same")
            result = verification_service.submit_confirmation(
                db,
                user.id,
                activity_id,
                ConfirmationAnswer(is_activity=True, duplicate_choice="same", field_choices={}),
            )
            return _redirect_or_hx(request, _post_confirmation_redirect_url(view_before, result))

        if _build_uncertain_map(view_before):
            return _redirect_or_hx(request, f"/confirm/{activity_id}?choice=different")
        result = verification_service.submit_confirmation(
            db,
            user.id,
            activity_id,
            ConfirmationAnswer(is_activity=True, duplicate_choice="different"),
        )
        return _redirect_or_hx(request, _post_confirmation_redirect_url(view_before, result))

    # Step 2a: Resolve M6 merge conflicts after choosing "Cùng hoạt động".
    if (
        confirm_step == "merge_conflicts"
        and _has_duplicate_task(view_before)
        and view_before.candidate is not None
    ):
        merge_conflicts = verification_service._get_merge_conflicts(
            db, user.id, activity_id, view_before.candidate.id
        )
        uncertain_items = list(_build_uncertain_map(view_before).values())
        try:
            validate_merge_conflict_choices(
                merge_conflicts,
                field_choices,
                uncertain_items,
                confirmed_fields,
            )
            result = verification_service.submit_confirmation(
                db,
                user.id,
                activity_id,
                ConfirmationAnswer(
                    is_activity=True,
                    duplicate_choice="same",
                    field_choices=field_choices,
                    confirmed_fields=confirmed_fields,
                ),
            )
        except ValidationError as exc:
            return render_template(
                "verification/conflict.html",
                _conflict_context(
                    db,
                    request,
                    user,
                    view_before,
                    merge_mode=True,
                    merge_conflicts=merge_conflicts,
                    form_values={
                        **{
                            f"choice_{field.value}": value for field, value in field_choices.items()
                        },
                        "confirmed_fields": [f.value for f in confirmed_fields],
                    },
                    field_errors=exc.details or {},
                    error_message_vi=getattr(exc, "message_vi", str(exc)),
                ),
                status_code=422,
            )
        return _redirect_or_hx(request, _post_confirmation_redirect_url(view_before, result))

    # Build ActivityEdit from form values that actually differ from view_before.activity
    form_dict: dict[str, Any] = {}
    act = view_before.activity
    for key, attr in (
        ("title", act.title),
        ("summary", act.summary),
        ("organizer", act.organizer),
        ("location_text", act.location_text),
        ("campus_code", act.campus_code),
        ("online_platform", act.online_platform),
        ("registration_url", act.registration_url),
    ):
        if key in form:
            submitted_val = str(form.get(key) or "").strip() or None
            if submitted_val != attr:
                form_dict[key] = submitted_val or ""

    if "format" in form:
        submitted_fmt = str(form.get("format") or "").strip() or None
        cur_fmt = act.format.value if act.format else None
        if submitted_fmt != cur_fmt:
            form_dict["format"] = submitted_fmt or ""

    for key in ("start_at", "end_at", "registration_deadline"):
        if key in form:
            form_dict[key] = form.get(key)
        if f"{key}_time" in form:
            form_dict[f"{key}_time"] = form.get(f"{key}_time")

    notice_action_raw = str(form.get("notice_action") or "").strip().lower()
    notice_target_raw = str(form.get("notice_target_activity_id") or "").strip()

    try:
        try:
            notice_action = NoticeAction(notice_action_raw) if notice_action_raw else None
            notice_target_activity_id = UUID(notice_target_raw) if notice_target_raw else None
        except ValueError as exc:
            raise ValidationError("Lựa chọn hủy hoặc hoãn không hợp lệ.") from exc
        if notice_target_activity_id and notice_action not in (
            NoticeAction.CANCEL,
            NoticeAction.POSTPONE,
        ):
            raise ValidationError(
                "Chỉ chọn hoạt động đích khi xác nhận hủy hoặc hoãn.",
                details={"notice_target_activity_id": "Bỏ lựa chọn đích để giữ nguyên hoạt động."},
            )
        if notice_action is not None and not _is_conflict_only_view(view_before):
            raise ValidationError("Yêu cầu này không có thông báo hủy hoặc hoãn.")
        edit = parse_activity_edit_from_form(form_dict, existing=act) if form_dict else None
        answer = ConfirmationAnswer(
            is_activity=is_activity,
            duplicate_choice=duplicate_choice,
            edit=edit if edit is not None and edit.model_fields_set else None,
            confirmed_fields=confirmed_fields,
            field_choices=field_choices,
            notice_action=notice_action,
            notice_target_activity_id=notice_target_activity_id,
        )
        result = verification_service.submit_confirmation(db, user.id, activity_id, answer)
    except ValidationError as exc:
        submitted_values = {
            **{
                key: value
                for key in (
                    "title",
                    "summary",
                    "organizer",
                    "start_at",
                    "start_at_time",
                    "end_at",
                    "end_at_time",
                    "registration_deadline",
                    "registration_deadline_time",
                    "location_text",
                    "campus_code",
                    "online_platform",
                    "format",
                    "registration_url",
                    "duplicate_choice",
                    "notice_action",
                    "notice_target_activity_id",
                )
                if isinstance(value := form.get(key), str)
            },
            **{f"choice_{field.value}": value for field, value in field_choices.items()},
            "confirmed_fields": [f.value for f in confirmed_fields],
        }
        if _is_conflict_only_view(view_before):
            return render_template(
                "verification/conflict.html",
                _conflict_context(
                    db,
                    request,
                    user,
                    view_before,
                    merge_mode=False,
                    form_values=submitted_values,
                    field_errors=exc.details or {},
                    error_message_vi=getattr(exc, "message_vi", str(exc)),
                ),
                status_code=422,
            )
        return render_template(
            "verification/confirm.html",
            _confirm_context(
                request,
                user,
                view_before,
                confirm_step="review",
                form_values=submitted_values,
                field_errors=exc.details or {},
                error_message_vi=getattr(exc, "message_vi", str(exc)),
            ),
            status_code=422,
        )

    return _redirect_or_hx(request, _post_confirmation_redirect_url(view_before, result))


@router.get("/activities/{id}/edit", response_class=HTMLResponse)
def get_submitter_edit_page(
    request: Request,
    id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    activity = _catalog_service.get_activity(db, id, viewer_user_id=user.id)
    if activity.created_by != user.id:
        raise NotSubmitterError("Chỉ người đăng hoạt động mới có quyền chỉnh sửa.")
    if activity.status == ActivityStatus.PENDING_CONFIRMATION:
        return _redirect_or_hx(request, f"/confirm/{id}")
    if activity.status == ActivityStatus.PENDING_REVIEW:
        raise InvalidStateError(
            "Hoạt động đang chờ quản trị viên duyệt nên không thể chỉnh sửa trực tiếp."
        )
    if activity.status == ActivityStatus.CANCELLED:
        raise InvalidStateError("Hoạt động đã hủy không thể chỉnh sửa.")
    return render_template(
        "ingestion/manual_form.html",
        {
            "request": request,
            "current_user": user,
            "raw_id": None,
            "edit_action_url": f"/activities/{id}/edit",
            "source_text": None,
            "activity": activity,
            "field_errors": {},
            "error_message_vi": None,
        },
    )


@router.post("/activities/{id}/edit")
async def post_submitter_edit_page(
    request: Request,
    id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    activity = _catalog_service.get_activity(db, id, viewer_user_id=user.id)
    if activity.created_by != user.id:
        raise NotSubmitterError("Chỉ người đăng hoạt động mới có quyền chỉnh sửa.")
    if activity.status == ActivityStatus.PENDING_CONFIRMATION:
        return _redirect_or_hx(request, f"/confirm/{id}")
    if activity.status == ActivityStatus.PENDING_REVIEW:
        raise InvalidStateError(
            "Hoạt động đang chờ quản trị viên duyệt nên không thể chỉnh sửa trực tiếp."
        )
    if activity.status == ActivityStatus.CANCELLED:
        raise InvalidStateError("Hoạt động đã hủy không thể chỉnh sửa.")

    form = await request.form()
    form_dict = {k: form.get(k) for k in form}
    try:
        edit = parse_activity_edit_from_form(form_dict, existing=activity)
        _catalog_service.apply_user_changes(
            db,
            user.id,
            id,
            edit,
            RevisionReason.SUBMITTER_EDIT,
        )
    except ValidationError as exc:
        return render_template(
            "ingestion/manual_form.html",
            {
                "request": request,
                "current_user": user,
                "raw_id": None,
                "edit_action_url": f"/activities/{id}/edit",
                "source_text": None,
                "activity": _ingestion_service.preserve_activity_form_values(
                    form_dict, existing=activity
                ),
                "field_errors": getattr(exc, "details", None) or {},
                "error_message_vi": getattr(exc, "message_vi", str(exc)),
            },
            status_code=422,
        )
    return _redirect_or_hx(request, f"/activities/{id}")


@router.post("/activities/{id}/refetch")
def post_refetch_activity(
    request: Request,
    id: UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    submission = _ingestion_service.refetch_activity_source(db, user.id, id)

    if submission.status == RawStatus.RECEIVED:
        background_tasks.add_task(
            _ingestion_service.process_raw_announcement,
            submission.raw_announcement_id,
        )
    return _redirect_or_hx(request, f"/submissions/{submission.raw_announcement_id}")


TASKS_PAGE_SIZE = 20


@router.get("/tasks", response_class=HTMLResponse)
def get_tasks_page(
    request: Request,
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    all_tasks = verification_service.list_open_tasks(db, user.id)
    total_tasks = len(all_tasks)
    total_pages = max(1, (total_tasks + TASKS_PAGE_SIZE - 1) // TASKS_PAGE_SIZE)
    current_page = min(page, total_pages)
    start = (current_page - 1) * TASKS_PAGE_SIZE
    tasks = all_tasks[start : start + TASKS_PAGE_SIZE]
    activity_ids = list(dict.fromkeys(task.activity_id for task in tasks))
    activity_titles: dict[UUID, str] = {}
    if activity_ids:
        activity_titles = {
            activity.id: activity.title
            for activity in _catalog_service.get_activities(db, activity_ids)
        }
    for activity_id in activity_ids:
        if activity_id not in activity_titles:
            try:
                activity = _catalog_service.get_activity(db, activity_id, viewer_user_id=user.id)
            except NotFoundError:
                continue
            activity_titles[activity.id] = activity.title
    return render_template(
        "verification/tasks.html",
        {
            "request": request,
            "current_user": user,
            "tasks": tasks,
            "activity_titles": activity_titles,
            "tasks_page": {
                "total": total_tasks,
                "page": current_page,
                "page_size": TASKS_PAGE_SIZE,
            },
        },
    )


@router.get("/partials/open-tasks", response_class=HTMLResponse)
def get_open_tasks_partial(
    request: Request,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    tasks = verification_service.list_open_tasks(db, user.id)
    return render_template(
        "components/open_tasks.html",
        {
            "request": request,
            "current_user": user,
            "tasks": tasks,
        },
    )


@router.get("/partials/feedback/{activity_id}", response_class=HTMLResponse)
def get_feedback_partial(
    request: Request,
    activity_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    summary = verification_service.get_feedback_summary(db, activity_id, user.id)

    return render_template(
        "components/feedback_panel.html",
        {
            "request": request,
            "current_user": user,
            "feedback": summary,
            "reportable_fields": load_reportable_fields(),
            "field_labels": load_activity_field_labels(),
        },
    )


@router.post("/activities/{id}/feedback")
def post_activity_feedback(
    request: Request,
    id: UUID,
    kind: str = Form(...),
    field: str | None = Form(default=None),
    suggested_value: str | None = Form(default=None),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    try:
        try:
            fb_kind = FeedbackKind(kind)
            fb_field = ActivityField(field) if field else None
        except ValueError as exc:
            raise ValidationError(
                "Loại phản hồi hoặc mục thông tin không hợp lệ.",
                details={"field": "Vui lòng chọn mục thông tin hợp lệ."},
            ) from exc
        summary = verification_service.submit_feedback(
            db, user.id, id, fb_kind, field=fb_field, suggested_value=suggested_value
        )
    except NotSubmitterError:
        raise
    except ValidationError as exc:
        summary = verification_service.get_feedback_summary(db, id, user.id)
        return render_template(
            "components/feedback_panel.html",
            {
                "request": request,
                "current_user": user,
                "feedback": summary,
                "reportable_fields": load_reportable_fields(),
                "field_labels": load_activity_field_labels(),
                "error_message_vi": exc.message_vi,
                "field_errors": exc.details or {},
                "feedback_field": field,
                "suggested_value": suggested_value,
            },
            status_code=422,
        )
    # Bug #42: a report that reaches `escalate_after_reports` hides the post (back to
    # PENDING_REVIEW, Plan 4A), so the reporter can no longer read it. Answer with a final panel and
    # no `feedbackSent` trigger: the panel would otherwise reload itself and get a 404.
    try:
        verification_service.get_feedback_summary(db, id, user.id)
    except NotFoundError:
        return render_template(
            "components/feedback_panel.html",
            {
                "request": request,
                "current_user": user,
                "feedback": summary,
                "reportable_fields": load_reportable_fields(),
                "field_labels": load_activity_field_labels(),
                "activity_hidden": True,
            },
        )
    return render_template(
        "components/feedback_panel.html",
        {
            "request": request,
            "current_user": user,
            "feedback": summary,
            "reportable_fields": load_reportable_fields(),
            "field_labels": load_activity_field_labels(),
        },
        headers={"HX-Trigger": "feedbackSent"},
    )


def _load_report_task(db: Session, user_id: UUID, task_id: UUID) -> VerificationTaskDTO:
    """Look up the user's report task and reject requests after it closes."""
    row = db.scalars(
        select(VerificationTask).where(
            VerificationTask.id == task_id,
            VerificationTask.user_id == user_id,
            VerificationTask.type == VerificationTaskType.REPORT_RESOLUTION.value,
        )
    ).first()
    if row is None:
        raise NotFoundError("Không tìm thấy trang xử lý báo sai thông tin.")
    if row.status != TaskStatus.OPEN.value:
        raise TaskClosedError("Yêu cầu xử lý báo sai thông tin đã đóng.")
    return row_to_task_dto(row)


@router.get("/reports/{task_id}", response_class=HTMLResponse)
def get_report_resolution_page(
    request: Request,
    task_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    task_dto = _load_report_task(db, user.id, task_id)
    activity = _catalog_service.get_activity(db, task_dto.activity_id, viewer_user_id=user.id)

    return render_template(
        "verification/report_resolution.html",
        {
            "request": request,
            "current_user": user,
            "task": task_dto,
            "activity": activity,
            "field_labels": load_activity_field_labels(),
        },
    )


@router.post("/reports/{task_id}")
def post_report_resolution_page(
    request: Request,
    task_id: UUID,
    decision: str = Form(...),
    corrected_value: str | None = Form(default=None),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    task_dto = _load_report_task(db, user.id, task_id)

    try:
        if decision not in ("accept", "keep"):
            raise ValidationError("Quyết định không hợp lệ.")
        edit = None
        if decision == "accept" and corrected_value and task_dto.payload.report_field is not None:
            try:
                if cleaned := corrected_value.strip():
                    edit = build_single_field_edit(task_dto.payload.report_field, cleaned)
            except ValueError as exc:
                raise ValidationError(
                    "Giá trị đính chính không hợp lệ.",
                    details={"corrected_value": "Vui lòng kiểm tra định dạng giá trị."},
                ) from exc
        result = verification_service.answer_report(
            db, user.id, task_id, ReportDecision(decision=decision, edit=edit)
        )
    except ValidationError as exc:
        activity = _catalog_service.get_activity(db, task_dto.activity_id, viewer_user_id=user.id)
        return render_template(
            "verification/report_resolution.html",
            {
                "request": request,
                "current_user": user,
                "task": task_dto,
                "activity": activity,
                "field_labels": load_activity_field_labels(),
                "error_message_vi": exc.message_vi,
                "field_errors": exc.details or {},
                "corrected_value": corrected_value,
            },
            status_code=422,
        )

    return _redirect_or_hx(request, f"/activities/{result.activity_id}")
