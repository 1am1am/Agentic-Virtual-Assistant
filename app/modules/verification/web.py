"""/confirm, /tasks, /reports, feedback routes and partials, submitter edit, refetch (T9.5–T9.8).

Owner: M9 | Layer: L5 (edge) | Status: implemented (T9.5, T9.6, T9.7, T9.8)
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import jinja2
from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.core.deps as _core_deps
import app.modules.catalog.service as _catalog_service
import app.modules.ingestion.service as _ingestion_service
from app.contracts.common import CurrentUser, UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    FeedbackKind,
    NoticeAction,
    RawStatus,
    RevisionReason,
    VerificationTaskType,
)
from app.contracts.verification import (
    ConfirmationAnswer,
    ConfirmationView,
    ReportDecision,
)
from app.db import get_session_factory
from app.models.verification import VerificationTask
from app.modules.verification import service as verification_service
from app.modules.verification.forms import (
    build_single_field_edit,
    parse_activity_edit_from_form,
)
from app.modules.verification.tasks import (
    DuplicateFeedbackError,
    NotFoundError,
    NotSubmitterError,
    TaskClosedError,
    ValidationError,
    load_activity_field_labels,
    load_reportable_fields,
    row_to_task_dto,
)

router = APIRouter()

_TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "web" / "templates"
_FALLBACK_BASE_HTML = (
    '<!doctype html><html lang="vi"><head><meta charset="utf-8">'
    "<title>{% block title %}CampusQuest{% endblock %}</title></head>"
    "<body>{% block content %}{% endblock %}</body></html>"
)


class _TemplateLoaderWithBaseFallback(jinja2.BaseLoader):
    """Loads templates from `app/web/templates`, supplying a minimal `base.html` while M1's is a skeleton."""

    def __init__(self, searchpath: Path) -> None:
        self._fs_loader = jinja2.FileSystemLoader(str(searchpath), encoding="utf-8")
        self._searchpath = searchpath

    def get_source(
        self, environment: jinja2.Environment, template: str
    ) -> tuple[str, str | None, Any]:
        if template == "base.html":
            base_path = self._searchpath / "base.html"
            if base_path.exists():
                content = base_path.read_text(encoding="utf-8")
                if "{% block content %}" in content:
                    return content, str(base_path), lambda: True
            return _FALLBACK_BASE_HTML, "fallback:base.html", lambda: True
        return self._fs_loader.get_source(environment, template)


def get_jinja_env() -> jinja2.Environment:
    """Return an autoescaped Jinja2 environment for M9 verification templates."""
    env = jinja2.Environment(
        loader=_TemplateLoaderWithBaseFallback(_TEMPLATES_DIR),
        autoescape=jinja2.select_autoescape(["html", "xml"]),
    )
    env.filters.setdefault("campus_label", lambda c: str(c or ""))
    env.filters.setdefault("tag_label", lambda t: str(t or ""))
    env.filters.setdefault("field_label", lambda f: str(f or ""))
    env.filters.setdefault("vn_datetime", lambda dt: dt.isoformat() if dt else "")
    env.filters.setdefault("vn_date", lambda d: d.isoformat() if d else "")
    return env


def render_template(
    template_name: str,
    context: dict[str, Any],
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """Render a Jinja2 template with `autoescape=True` and return an `HTMLResponse`."""
    env = get_jinja_env()
    tmpl = env.get_template(template_name)
    html = tmpl.render(**context)
    return HTMLResponse(content=html, status_code=status_code, headers=headers)


def _fallback_get_db() -> Iterator[Session]:
    with get_session_factory()() as db:
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise


def _fallback_require_user(request: Request) -> CurrentUser:
    user = getattr(request.state, "current_user", None)
    if isinstance(user, CurrentUser):
        return user
    return CurrentUser(
        id=UUID("00000000-0000-4000-8000-000000000001"),
        email="student@hcmus.edu.vn",
        display_name="Sinh viên HCMUS",
    )


def get_db_dep() -> Iterator[Session]:
    fn = getattr(_core_deps, "get_db", None)
    if callable(fn):
        yield from fn()
    else:
        yield from _fallback_get_db()


def require_user_dep(request: Request) -> CurrentUser:
    fn = getattr(_core_deps, "require_user", None)
    if callable(fn):
        res = fn(request)
        if isinstance(res, CurrentUser):
            return res
    return _fallback_require_user(request)


def _redirect_or_hx(request: Request, url: str) -> Response:
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=200, headers={"HX-Redirect": url})
    return RedirectResponse(url=url, status_code=303)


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


@router.get("/confirm/{activity_id}", response_class=HTMLResponse)
def get_confirm_page(
    request: Request,
    activity_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    try:
        view = verification_service.get_confirmation_view(db, user.id, activity_id)
    except NotFoundError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không tìm thấy trang xác nhận."),
            status_code=404,
        )
    except TaskClosedError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Yêu cầu xác nhận đã đóng."),
            status_code=409,
        )

    template_name = (
        "verification/conflict.html"
        if _is_conflict_only_view(view)
        else "verification/confirm.html"
    )
    return render_template(
        template_name,
        {
            "request": request,
            "current_user": user,
            "view": view,
            "uncertain_map": _build_uncertain_map(view),
            "field_labels": load_activity_field_labels(),
            "error_message_vi": None,
        },
    )


@router.post("/confirm/{activity_id}")
async def post_confirm_page(
    request: Request,
    activity_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    form = await request.form()
    is_activity_raw = str(form.get("is_activity", "true")).lower()
    is_activity = is_activity_raw not in ("false", "0", "no")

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
            if choice_val in ("existing", "new"):
                try:
                    field_choices[ActivityField(f_name)] = choice_val  # type: ignore[assignment]
                except ValueError:
                    continue

    try:
        view_before = verification_service.get_confirmation_view(db, user.id, activity_id)
    except NotFoundError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không tìm thấy trang xác nhận."),
            status_code=404,
        )
    except TaskClosedError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Yêu cầu xác nhận đã đóng."),
            status_code=409,
        )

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

    if "start_at" in form:
        submitted_start = str(form.get("start_at") or "").strip() or None
        cur_start = act.start_at.isoformat() if act.start_at else None
        if submitted_start != cur_start:
            form_dict["start_at"] = submitted_start or ""

    if "end_at" in form:
        submitted_end = str(form.get("end_at") or "").strip() or None
        cur_end = act.end_at.isoformat() if act.end_at else None
        if submitted_end != cur_end:
            form_dict["end_at"] = submitted_end or ""

    notice_action_raw = str(form.get("notice_action") or "").strip().lower()
    notice_action: NoticeAction | None = None
    if notice_action_raw in ("keep", "cancel", "postpone"):
        notice_action = NoticeAction(notice_action_raw)

    notice_target_raw = str(form.get("notice_target_activity_id") or "").strip()
    notice_target_activity_id: UUID | None = None
    if notice_target_raw:
        try:
            notice_target_activity_id = UUID(notice_target_raw)
        except ValueError:
            notice_target_activity_id = None

    try:
        edit = parse_activity_edit_from_form(form_dict, existing=act) if form_dict else None
        answer = ConfirmationAnswer(
            is_activity=is_activity,
            duplicate_choice=duplicate_choice,
            edit=edit,
            confirmed_fields=confirmed_fields,
            field_choices=field_choices,
            notice_action=notice_action,
            notice_target_activity_id=notice_target_activity_id,
        )
        result = verification_service.submit_confirmation(db, user.id, activity_id, answer)
    except ValidationError as exc:
        template_name = (
            "verification/conflict.html"
            if _is_conflict_only_view(view_before)
            else "verification/confirm.html"
        )
        return render_template(
            template_name,
            {
                "request": request,
                "current_user": user,
                "view": view_before,
                "uncertain_map": _build_uncertain_map(view_before),
                "field_labels": load_activity_field_labels(),
                "error_message_vi": getattr(exc, "message_vi", str(exc)),
            },
            status_code=422,
        )
    except TaskClosedError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Yêu cầu xác nhận đã đóng."),
            status_code=409,
        )

    if result.status == ActivityStatus.REJECTED or result.activity_id is None:
        return _redirect_or_hx(request, "/tasks")
    return _redirect_or_hx(request, f"/activities/{result.activity_id}")


@router.get("/activities/{id}/edit", response_class=HTMLResponse)
def get_submitter_edit_page(
    request: Request,
    id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    try:
        activity = _catalog_service.get_activity(db, id, viewer_user_id=user.id)
    except NotFoundError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không tìm thấy hoạt động."),
            status_code=404,
        )
    if activity.created_by != user.id:
        return HTMLResponse(
            content="Chỉ người đăng hoạt động mới có quyền chỉnh sửa.",
            status_code=403,
        )
    return render_template(
        "ingestion/manual_form.html",
        {
            "request": request,
            "current_user": user,
            "raw_id": None,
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
    try:
        activity = _catalog_service.get_activity(db, id, viewer_user_id=user.id)
    except NotFoundError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không tìm thấy hoạt động."),
            status_code=404,
        )
    if activity.created_by != user.id:
        return HTMLResponse(
            content="Chỉ người đăng hoạt động mới có quyền chỉnh sửa.",
            status_code=403,
        )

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
                "source_text": None,
                "activity": activity,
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
    try:
        submission = _ingestion_service.refetch_activity_source(db, user.id, id)
    except NotFoundError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không tìm thấy hoạt động."),
            status_code=404,
        )
    except ValidationError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", str(exc)),
            status_code=422,
        )

    if submission.status == RawStatus.RECEIVED:
        background_tasks.add_task(
            _ingestion_service.process_raw_announcement,
            submission.raw_announcement_id,
        )
    return _redirect_or_hx(request, f"/submissions/{submission.raw_announcement_id}")


@router.get("/tasks", response_class=HTMLResponse)
def get_tasks_page(
    request: Request,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    tasks = verification_service.list_open_tasks(db, user.id)
    return render_template(
        "verification/tasks.html",
        {
            "request": request,
            "current_user": user,
            "tasks": tasks,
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
    try:
        summary = verification_service.get_feedback_summary(db, activity_id, user.id)
    except NotFoundError:
        return HTMLResponse(content="Không tải được phần này", status_code=404)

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
        fb_kind = FeedbackKind(kind)
        fb_field = ActivityField(field) if field else None
        summary = verification_service.submit_feedback(
            db,
            user.id,
            id,
            fb_kind,
            field=fb_field,
            suggested_value=suggested_value,
        )
    except DuplicateFeedbackError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Bạn đã gửi phản hồi cho mục này rồi."),
            status_code=409,
        )
    except NotSubmitterError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không thể gửi phản hồi trên bài của mình."),
            status_code=403,
        )
    except (ValueError, ValidationError) as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", str(exc)),
            status_code=422,
        )
    except NotFoundError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không tìm thấy hoạt động."),
            status_code=404,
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


@router.get("/reports/{task_id}", response_class=HTMLResponse)
def get_report_resolution_page(
    request: Request,
    task_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    task_row = db.scalars(select(VerificationTask).where(VerificationTask.id == task_id)).first()
    if (
        task_row is None
        or task_row.user_id != user.id
        or task_row.type != VerificationTaskType.REPORT_RESOLUTION.value
    ):
        return HTMLResponse(
            content="Không tìm thấy trang xử lý báo sai thông tin.",
            status_code=404,
        )
    task_dto = row_to_task_dto(task_row)
    try:
        activity = _catalog_service.get_activity(db, task_dto.activity_id, viewer_user_id=user.id)
    except NotFoundError:
        return HTMLResponse(
            content="Không tìm thấy hoạt động liên quan.",
            status_code=404,
        )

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
    task_row = db.scalars(select(VerificationTask).where(VerificationTask.id == task_id)).first()
    if (
        task_row is None
        or task_row.user_id != user.id
        or task_row.type != VerificationTaskType.REPORT_RESOLUTION.value
    ):
        return HTMLResponse(
            content="Không tìm thấy trang xử lý báo sai thông tin.",
            status_code=404,
        )
    task_dto = row_to_task_dto(task_row)

    if decision not in ("accept", "keep"):
        return HTMLResponse(content="Quyết định không hợp lệ.", status_code=422)

    edit = None
    if (
        decision == "accept"
        and corrected_value is not None
        and corrected_value.strip()
        and task_dto.payload.report_field is not None
    ):
        edit = build_single_field_edit(task_dto.payload.report_field, corrected_value.strip())

    try:
        result = verification_service.answer_report(
            db,
            user.id,
            task_id,
            ReportDecision(decision=decision, edit=edit),  # type: ignore[arg-type]
        )
    except TaskClosedError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Báo cáo đã đóng."),
            status_code=409,
        )
    except ValidationError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", str(exc)),
            status_code=422,
        )

    return _redirect_or_hx(request, f"/activities/{result.activity_id}")
