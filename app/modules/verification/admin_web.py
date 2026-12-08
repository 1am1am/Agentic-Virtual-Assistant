"""Admin activity and report review (M9 edge). Every route requires an administrator."""

from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO, ActivityEdit
from app.contracts.common import CurrentUser
from app.contracts.enums import ActivityField, ActivityStatus
from app.core.deps import get_db, require_admin
from app.core.errors import InvalidStateError, ValidationError
from app.core.templating import templates
from app.core.urls import canonicalize_url
from app.modules.catalog import service as catalog
from app.modules.verification import feedback
from app.modules.verification.forms import parse_activity_edit_from_form
from app.web.filters import vn_input_datetime

router = APIRouter(tags=["admin"], dependencies=[Depends(require_admin)])
_PAGE_SIZE = 12
_PAGE_SIZE_OPTIONS: tuple[int, ...] = (12, 24, 50)
_STATUSES = {
    ActivityStatus.PUBLISHED: "Đã công bố",
    ActivityStatus.PENDING_REVIEW: "Chờ duyệt",
    ActivityStatus.CANCELLED: "Đã hủy",
    ActivityStatus.REJECTED: "Đã từ chối",
}
_EDITABLE = {ActivityStatus.PUBLISHED, ActivityStatus.PENDING_REVIEW}
_EDIT_FIELDS = (
    ("title", "Tên hoạt động"),
    ("organizer", "Đơn vị tổ chức"),
    ("location_text", "Địa điểm"),
    ("summary", "Tóm tắt"),
    ("start_at", "Bắt đầu"),
    ("end_at", "Kết thúc"),
    ("registration_deadline", "Hạn đăng ký"),
    ("registration_url", "Liên kết đăng ký"),
)
_NOTICES = {
    "saved": "Đã lưu chỉnh sửa cho hoạt động.",
    "unchanged": "Các thông tin đang lưu đã khớp với biểu mẫu.",
    "hold": "Đã gỡ hoạt động và đưa về hàng đợi duyệt.",
    "postpone": "Đã ghi nhận hoạt động tạm hoãn. Người theo dõi sẽ nhận thông báo.",
    "cancel": "Đã ghi nhận hoạt động bị hủy. Người theo dõi sẽ nhận thông báo.",
    "kept": "Đã xử lý báo sai và giữ thông tin hiện tại.",
}
Db = Annotated[Session, Depends(get_db)]
Admin = Annotated[CurrentUser, Depends(require_admin)]


class _EditForm(BaseModel):
    version: datetime
    intent: Literal["preview", "save"]
    title: str = ""
    organizer: str = ""
    summary: str = ""
    location_text: str = ""
    start_at: str = ""
    end_at: str = ""
    registration_deadline: str = ""
    registration_url: str = ""


def _flash(done: str | None) -> list[dict[str, str]]:
    message = _NOTICES.get(done or "")
    return [{"level": "success", "text": message}] if message else []


def _activity_url(activity_id: UUID, *, done: str) -> RedirectResponse:
    return RedirectResponse(f"/admin/activities/{activity_id}?{urlencode({'done': done})}", 303)


@router.get("/admin/summary", response_class=HTMLResponse)
def summary(request: Request, db: Db) -> HTMLResponse:
    pending = catalog.admin_catalog.page(db, statuses=(ActivityStatus.PENDING_REVIEW,), page_size=1)
    return templates.TemplateResponse(
        request,
        "admin/summary.html",
        {
            "pending_total": pending.total,
            "reported_total": len(feedback.get_open_report_counts(db)),
        },
    )


@router.get("/admin/activities", response_class=HTMLResponse)
def activities_page(
    request: Request,
    db: Db,
    q: Annotated[str, Query(max_length=160)] = "",
    status: Literal["all", "published", "pending_review", "cancelled", "rejected"] = "all",
    reported: bool = False,
    view: Literal["detail", "compact"] = "detail",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query()] = _PAGE_SIZE,
) -> HTMLResponse:
    query = q.strip()
    normalized_size = page_size if page_size in _PAGE_SIZE_OPTIONS else _PAGE_SIZE
    counts = feedback.get_open_report_counts(db)
    results = catalog.admin_catalog.page(
        db,
        statuses=tuple(_STATUSES) if status == "all" else (ActivityStatus(status),),
        title=query,
        activity_ids=list(counts) if reported else None,
        page=page,
        page_size=normalized_size,
    )
    return templates.TemplateResponse(
        request,
        "admin/activities.html",
        {
            "results": results,
            "query": query,
            "status": status,
            "status_labels": _STATUSES,
            "editable_statuses": _EDITABLE,
            "reported": reported,
            "view_mode": view,
            "page_size": normalized_size,
            "page_size_options": _PAGE_SIZE_OPTIONS,
            "report_counts": counts,
        },
    )


@router.get("/admin/activities/{activity_id}", response_class=HTMLResponse)
def activity_page(
    request: Request,
    activity_id: UUID,
    db: Db,
    done: str | None = None,
) -> HTMLResponse:
    activity = catalog.get_activity_for_admin(db, activity_id)
    return templates.TemplateResponse(
        request,
        "admin/activity.html",
        {
            "activity": activity,
            "editable": activity.status in _EDITABLE,
            "feedback": feedback.get_admin_feedback_summary(db, activity),
            "history": catalog.admin_catalog.revisions(db, activity_id),
            "status_labels": _STATUSES,
            "flash_messages": _flash(done),
        },
    )


def _stored_values(activity: ActivityDTO) -> dict[str, str]:
    values = {key: str(getattr(activity, key) or "") for key, _ in _EDIT_FIELDS}
    values["start_at"] = vn_input_datetime(activity.start_at, activity.start_has_time).replace(
        "T", " "
    )
    values["end_at"] = vn_input_datetime(activity.end_at).replace("T", " ")
    values["registration_deadline"] = vn_input_datetime(activity.registration_deadline).replace(
        "T", " "
    )
    return values


def _edit_page(
    request: Request,
    activity: ActivityDTO,
    *,
    values: dict[str, str],
    version: datetime,
    error: str | None = None,
    preview: list[tuple[str, str, str]] | None = None,
    status: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "admin/activity_edit.html",
        {
            "activity": activity,
            "fields": _EDIT_FIELDS,
            "values": values,
            "error": error,
            "preview": preview,
            "version": version.isoformat(),
        },
        status_code=status,
    )


def _check_editable(activity: ActivityDTO) -> None:
    if activity.status not in _EDITABLE:
        raise InvalidStateError("Chỉ có thể sửa hoạt động đã công bố hoặc đang chờ duyệt.")


@router.get("/admin/activities/{activity_id}/edit", response_class=HTMLResponse)
def edit_page(request: Request, activity_id: UUID, db: Db) -> HTMLResponse:
    activity = catalog.get_activity_for_admin(db, activity_id)
    _check_editable(activity)
    return _edit_page(
        request,
        activity,
        values=_stored_values(activity),
        version=activity.updated_at,
    )


def _validated_edit(activity: ActivityDTO, values: dict[str, str]) -> ActivityEdit:
    if not values["title"].strip() or len(values["title"].strip()) > 300:
        raise ValidationError("Tên hoạt động cần có từ 1 đến 300 ký tự.")
    if any(
        len(values[key]) > maximum
        for key, maximum in {
            "summary": 4000,
            "organizer": 300,
            "location_text": 500,
            "registration_url": 2048,
        }.items()
    ):
        raise ValidationError("Nội dung nhập vượt quá độ dài cho phép.")
    old = _stored_values(activity)
    url = values["registration_url"].strip()
    if url and url != old["registration_url"]:
        canonicalize_url(url)
        if urlsplit(url).username is not None:
            raise ValidationError("Liên kết đăng ký không được chứa thông tin đăng nhập.")
    edit = parse_activity_edit_from_form(values, existing=activity)
    start = edit.start_at if "start_at" in edit.model_fields_set else activity.start_at
    end = edit.end_at if "end_at" in edit.model_fields_set else activity.end_at
    if {"start_at", "end_at"} & edit.model_fields_set and start and end and end < start:
        raise ValidationError("Thời gian kết thúc phải sau hoặc bằng thời gian bắt đầu.")
    return edit


@router.post("/admin/activities/{activity_id}/edit", response_model=None)
def edit_activity(
    request: Request,
    activity_id: UUID,
    form: Annotated[_EditForm, Form()],
    db: Db,
    admin: Admin,
) -> Response:
    activity = catalog.get_activity_for_admin(db, activity_id)
    _check_editable(activity)
    values = {key: getattr(form, key) for key, _ in _EDIT_FIELDS}
    try:
        if activity.updated_at != form.version:
            raise InvalidStateError("Hoạt động đã thay đổi. Hãy tải lại và kiểm tra trước khi lưu.")
        edit = _validated_edit(activity, values)
        if form.intent == "preview":
            stored = _stored_values(activity)
            changed = [
                (label, stored[key], values[key])
                for key, label in _EDIT_FIELDS
                if key in edit.model_fields_set and stored[key].strip() != values[key].strip()
            ]
            return _edit_page(
                request, activity, values=values, version=form.version, preview=changed
            )
        with db.begin_nested():
            revision = catalog.admin_catalog.apply_changes(
                db,
                admin.id,
                activity_id,
                edit,
                expected_updated_at=form.version,
            )
            if revision is not None:
                feedback.resolve_admin_reports(
                    db,
                    activity_id,
                    [change.field for change in revision.changes],
                    "accept",
                )
    except (InvalidStateError, ValidationError) as exc:
        return _edit_page(
            request,
            activity,
            values=values,
            version=form.version,
            error=exc.message_vi,
            status=exc.status,
        )
    return _activity_url(activity_id, done="saved" if revision else "unchanged")


@router.post("/admin/activities/{activity_id}/status", response_model=None)
def update_status(
    activity_id: UUID,
    action: Annotated[Literal["hold", "cancel", "postpone"], Form()],
    version: Annotated[datetime, Form()],
    db: Db,
    admin: Admin,
    reason: Annotated[str, Form(max_length=300)] = "",
    official_notice: Annotated[bool, Form()] = False,
) -> RedirectResponse:
    catalog.admin_catalog.lock_version(db, activity_id, version)
    activity = catalog.get_activity_for_admin(db, activity_id)
    if activity.status != ActivityStatus.PUBLISHED:
        raise InvalidStateError("Thao tác này chỉ áp dụng cho hoạt động đang công bố.")
    if action == "hold":
        if not reason.strip():
            raise ValidationError("Vui lòng nhập lý do gỡ hoạt động.")
        catalog.moderate_activity_status(
            db,
            admin.id,
            activity_id,
            ActivityStatus.PENDING_REVIEW,
            note_vi=reason.strip(),
        )
    else:
        if not official_notice:
            raise ValidationError("Hãy xác nhận đã đối chiếu với thông báo chính thức.")
        if action == "cancel":
            catalog.set_cancelled(db, admin.id, activity_id, None)
        else:
            if activity.schedule_postponed:
                raise InvalidStateError("Hoạt động đã được ghi nhận tạm hoãn.")
            catalog.set_postponed(db, admin.id, activity_id, None)
    return _activity_url(activity_id, done=action)


@router.post("/admin/activities/{activity_id}/reports/keep", response_model=None)
def keep_report(
    activity_id: UUID,
    field: Annotated[ActivityField, Form()],
    version: Annotated[datetime, Form()],
    db: Db,
) -> RedirectResponse:
    catalog.admin_catalog.lock_version(db, activity_id, version)
    activity = catalog.get_activity_for_admin(db, activity_id)
    summary = feedback.get_admin_feedback_summary(db, activity)
    if not any(report.field == field and report.status == "open" for report in summary.reports):
        raise InvalidStateError("Báo sai này đã được xử lý.")
    feedback.resolve_admin_reports(db, activity_id, [field], "keep")
    return _activity_url(activity_id, done="kept")
