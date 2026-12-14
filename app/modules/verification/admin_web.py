"""Admin activity and report review (M9 edge). Every route requires an administrator."""

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO, ActivityEdit, SessionDTO, SessionEdit
from app.contracts.common import CurrentUser
from app.contracts.drl import RegulationDTO
from app.contracts.enums import ActivityField, ActivityStatus
from app.contracts.extraction import ExplicitDRLClaim
from app.core.deps import get_db, require_admin
from app.core.errors import InvalidStateError, ValidationError
from app.core.templating import templates
from app.core.urls import canonicalize_url
from app.modules.catalog import service as catalog
from app.modules.ingestion import service as ingestion
from app.modules.moderation import service as moderation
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
    ("format", "Hình thức"),
    ("online_platform", "Nền tảng trực tuyến"),
    ("required_evidence", "Minh chứng cần nộp"),
)
# Fields added after the first admin form: absent from a POST means "leave unchanged".
_OPTIONAL_FIELDS = frozenset({"format", "online_platform", "required_evidence"})
_FORMAT_LABELS = {
    "": "Chưa rõ",
    "offline": "Trực tiếp",
    "online": "Trực tuyến",
    "hybrid": "Kết hợp",
}
_DRL_KEYS = ("drl_category", "drl_points_min", "drl_points_max")
_DRL_LABEL = "Nhóm và điểm ĐRL"
# The ĐRL module shows this excerpt as the evidence of an explicit claim set by an administrator.
ADMIN_DRL_EXCERPT_PREFIX = "Quản trị viên đặt theo quy chế:"
_NOTICES = {
    "saved": "Đã lưu chỉnh sửa cho hoạt động.",
    "unchanged": "Các thông tin đang lưu đã khớp với biểu mẫu.",
    "hold": "Đã gỡ hoạt động và đưa về hàng đợi duyệt.",
    "postpone": "Đã ghi nhận hoạt động tạm hoãn. Người theo dõi sẽ nhận thông báo.",
    "cancel": "Đã ghi nhận hoạt động bị hủy. Người theo dõi sẽ nhận thông báo.",
    "resume": "Đã gỡ hoãn và dùng lại lịch đang lưu.",
    "reschedule": "Đã công bố lịch mới và gỡ hoãn.",
    "approved": "Đã duyệt và công bố hoạt động.",
    "deleted": "Đã xóa bài khỏi danh mục.",
    "kept": "Đã xử lý báo sai và giữ thông tin hiện tại.",
}


# Bound by the edge file verification/web.py to drl.regulation.get_active_regulation: this file
# belongs to the verification unit, which may not import drl.regulation itself (IO-05).
def _no_regulation(db: Session) -> RegulationDTO | None:
    return None


active_regulation: Callable[[Session], RegulationDTO | None] = _no_regulation
Db = Annotated[Session, Depends(get_db)]
Admin = Annotated[CurrentUser, Depends(require_admin)]


class _EditForm(BaseModel):
    version: datetime
    intent: Literal["preview", "save"]
    from_public: bool = False
    title: str = ""
    organizer: str = ""
    summary: str = ""
    location_text: str = ""
    start_at: str = ""
    end_at: str = ""
    registration_deadline: str = ""
    registration_url: str = ""
    format: str | None = None
    online_platform: str | None = None
    required_evidence: str | None = None
    drl_category: str | None = None
    drl_points_min: str | None = None
    drl_points_max: str | None = None


class _StatusForm(BaseModel):
    version: datetime
    action: Literal["approve", "hold", "cancel", "postpone", "resume", "reschedule"]
    from_public: bool = False
    reason: str = ""
    official_notice: bool = False
    start_at: str = ""
    end_at: str = ""
    session_start: list[str] = []
    session_end: list[str] = []


class _DeleteForm(BaseModel):
    version: datetime
    reason: str = ""
    from_public: bool = False


def _flash(done: str | None) -> list[dict[str, str]]:
    message = _NOTICES.get(done or "")
    return [{"level": "success", "text": message}] if message else []


def _activity_url(activity_id: UUID, *, done: str, from_public: bool = False) -> RedirectResponse:
    if from_public and done != "hold":
        return RedirectResponse(f"/activities/{activity_id}?{urlencode({'admin_done': done})}", 303)
    return RedirectResponse(f"/admin/activities/{activity_id}?{urlencode({'done': done})}", 303)


@router.get("/admin/summary", response_class=HTMLResponse)
def summary(request: Request, db: Db) -> HTMLResponse:
    pending = catalog.admin_catalog.page(db, statuses=(ActivityStatus.PENDING_REVIEW,), page_size=4)
    return templates.TemplateResponse(
        request,
        "admin/summary.html",
        {
            "pending_total": pending.total,
            "pending_items": pending.items,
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
    done: Literal["deleted"] | None = None,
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
            "flash_messages": _flash(done),
        },
    )


@router.get("/admin/activities/{activity_id}", response_class=HTMLResponse)
def activity_page(
    request: Request,
    activity_id: UUID,
    db: Db,
    done: str | None = None,
) -> HTMLResponse:
    return _activity_page(request, db, catalog.get_activity_for_admin(db, activity_id), done=done)


def _activity_page(
    request: Request,
    db: Session,
    activity: ActivityDTO,
    *,
    done: str | None = None,
    form: _StatusForm | None = None,
    deletion: _DeleteForm | None = None,
    from_public: bool = False,
    error: InvalidStateError | ValidationError | None = None,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "admin/activity.html",
        {
            "activity": activity,
            "feedback": feedback.get_admin_feedback_summary(db, activity),
            "history": catalog.admin_catalog.revisions(db, activity.id),
            "from_public": from_public,
            "delete_form": deletion if isinstance(error, ValidationError) else None,
            "state_form": form if isinstance(error, ValidationError) else None,
            "state_error": error.message_vi if error else None,
            "state_errors": (error.details or {}) if error else {},
            "flash_messages": _flash(done),
        },
        status_code=error.status if error else 200,
    )


def _points_text(value: float | None) -> str:
    """Form text of a point value: ``5.0 -> "5"``, ``2.5 -> "2.5"``, ``None -> ""``."""
    if value is None:
        return ""
    return f"{value:g}"


def _stored_drl(activity: ActivityDTO, regulation: RegulationDTO | None) -> dict[str, str]:
    """Prefill the ĐRL inputs from the single explicit claim, if it maps to a category.

    Several claims (or an unmapped one) leave the inputs empty: saving new values then replaces
    every claim, and leaving them empty changes nothing.
    """
    empty = dict.fromkeys(_DRL_KEYS, "")
    if regulation is None or len(activity.explicit_drl) != 1:
        return empty
    claim = activity.explicit_drl[0]
    text = (claim.category_text or "").strip().casefold()
    code = next(
        (c.code for c in regulation.categories if text in (c.code.casefold(), c.name.casefold())),
        None,
    )
    if code is None:
        return empty
    return {
        "drl_category": code,
        "drl_points_min": _points_text(claim.points_min),
        "drl_points_max": _points_text(claim.points_max),
    }


def _drl_label(values: dict[str, str], regulation: RegulationDTO | None) -> str:
    """Preview text such as ``"C2 – Học tập: 3–5 điểm"``; empty when nothing is set."""
    code = values.get("drl_category", "").strip()
    if not code:
        return ""
    names = {c.code: c.name for c in regulation.categories} if regulation else {}
    low = values.get("drl_points_min", "").strip()
    high = values.get("drl_points_max", "").strip() or low
    points = low if low == high else f"{low}–{high}"
    return f"{code} – {names.get(code, code)}: {points} điểm"


def _parse_points(text: str, label: str) -> float:
    try:
        value = float(text.strip().replace(",", "."))
    except ValueError as exc:
        raise ValidationError(f"{label} phải là một số.") from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise ValidationError(f"{label} phải là một số.")
    return round(value, 2)


def validated_drl_claims(
    values: dict[str, str],
    stored: dict[str, str],
    regulation: RegulationDTO | None,
) -> list[ExplicitDRLClaim] | None:
    """Turn the admin's ĐRL inputs into explicit claims checked against the official regulation.

    Returns ``None`` when the inputs were not sent or match the stored values, ``[]`` when the admin
    cleared them, else one claim whose category is a regulation code and whose points stay within
    ``0 ≤ min ≤ max ≤ category.max_points`` (AGENTS.md §4.2: never a category or cap of our own).

    >>> # values {"drl_category": "C3", "drl_points_min": "5", "drl_points_max": ""}
    >>> # -> [ExplicitDRLClaim(category_text="C3", points_min=5.0, points_max=5.0, ...)]
    """
    sent = {key: values[key].strip() for key in _DRL_KEYS if values.get(key) is not None}
    if not sent or all(sent[key] == stored.get(key, "").strip() for key in sent):
        return None
    code = sent.get("drl_category", "")
    low_text = sent.get("drl_points_min", "")
    high_text = sent.get("drl_points_max", "")
    if not code and not low_text and not high_text:
        return []
    if regulation is None:
        raise ValidationError("Chưa có quy chế ĐRL đang áp dụng nên chưa thể đặt nhóm và điểm.")
    category = next((c for c in regulation.categories if c.code == code), None)
    if category is None:
        raise ValidationError("Chọn nhóm ĐRL có trong quy chế đang áp dụng.")
    if not low_text:
        raise ValidationError("Nhập số điểm ĐRL được cộng.")
    low = _parse_points(low_text, "Điểm ĐRL")
    high = _parse_points(high_text, "Điểm ĐRL tối đa") if high_text else low
    if not 0 <= low <= high <= category.max_points:
        raise ValidationError(
            f"Điểm ĐRL phải từ 0 đến {category.max_points:g} (mức tối đa của nhóm {category.code})"
            " và điểm tối thiểu không lớn hơn điểm tối đa."
        )
    points_text = f"{low:g} điểm" if low == high else f"{low:g}–{high:g} điểm"
    return [
        ExplicitDRLClaim(
            category_text=category.code,
            points_text=points_text,
            points_min=low,
            points_max=high,
            applies_to_role=None,
            combination_hint=None,
            excerpt=f"{ADMIN_DRL_EXCERPT_PREFIX} {category.code} – {category.name}, {points_text}",
        )
    ]


def _stored_values(
    activity: ActivityDTO, regulation: RegulationDTO | None = None
) -> dict[str, str]:
    values = {key: str(getattr(activity, key) or "") for key, _ in _EDIT_FIELDS}
    values["format"] = activity.format.value if activity.format else ""
    values.update(_stored_drl(activity, regulation))
    values["start_at"] = vn_input_datetime(activity.start_at, activity.start_has_time).replace(
        "T", " "
    )
    values["end_at"] = vn_input_datetime(activity.end_at).replace("T", " ")
    values["registration_deadline"] = vn_input_datetime(activity.registration_deadline).replace(
        "T", " "
    )
    return values


def _source_texts(db: Session, activity_id: UUID) -> list[str]:
    """Load non-empty original announcement texts linked to an activity for admin cross-checking."""
    texts: list[str] = []
    seen: set[str] = set()
    raw_ids = catalog.list_activity_source_raw_ids(db, [activity_id]).get(activity_id, [])
    for raw_id in raw_ids:
        raw_text = ingestion.get_raw_text(db, raw_id)
        cleaned = (raw_text or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            texts.append(cleaned)
    return texts


def _edit_page(
    request: Request,
    activity: ActivityDTO,
    *,
    values: dict[str, str],
    version: datetime,
    from_public: bool = False,
    regulation: RegulationDTO | None = None,
    source_texts: list[str] | None = None,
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
            "values": {**_stored_values(activity, regulation), **values},
            "format_labels": _FORMAT_LABELS,
            "drl_regulation": regulation,
            "drl_prefilled": bool(_stored_drl(activity, regulation)["drl_category"]),
            "source_texts": source_texts or [],
            "error": error,
            "preview": preview,
            "version": version.isoformat(),
            "from_public": from_public,
        },
        status_code=status,
    )


def _preview_row(key: str, label: str, old: str, new: str) -> tuple[str, str, str]:
    if key == "format":
        return label, _FORMAT_LABELS.get(old, old), _FORMAT_LABELS.get(new, new)
    return label, old, new


def _check_editable(activity: ActivityDTO) -> None:
    if activity.status not in _EDITABLE:
        raise InvalidStateError("Chỉ có thể sửa hoạt động đã công bố hoặc đang chờ duyệt.")


@router.get("/admin/activities/{activity_id}/edit", response_class=HTMLResponse)
def edit_page(
    request: Request, activity_id: UUID, db: Db, from_public: bool = False
) -> HTMLResponse:
    activity = catalog.get_activity_for_admin(db, activity_id)
    _check_editable(activity)
    regulation = active_regulation(db)
    return _edit_page(
        request,
        activity,
        values=_stored_values(activity, regulation),
        version=activity.updated_at,
        from_public=from_public,
        regulation=regulation,
        source_texts=_source_texts(db, activity_id),
    )


def _validated_edit(
    activity: ActivityDTO, values: dict[str, str], regulation: RegulationDTO | None = None
) -> ActivityEdit:
    if not values["title"].strip() or len(values["title"].strip()) > 300:
        raise ValidationError("Tên hoạt động cần có từ 1 đến 300 ký tự.")
    if any(
        len(values[key]) > maximum
        for key, maximum in {
            "summary": 4000,
            "organizer": 300,
            "location_text": 500,
            "registration_url": 2048,
            "online_platform": 300,
            "required_evidence": 1000,
        }.items()
        if values.get(key) is not None
    ):
        raise ValidationError("Nội dung nhập vượt quá độ dài cho phép.")
    old = _stored_values(activity, regulation)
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
    claims = validated_drl_claims(values, old, regulation)
    if claims is not None:
        edit.explicit_drl = claims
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
    regulation = active_regulation(db)
    values = {
        key: value
        for key in (*(k for k, _ in _EDIT_FIELDS), *_DRL_KEYS)
        if (value := getattr(form, key)) is not None
    }
    try:
        if activity.updated_at != form.version:
            raise InvalidStateError("Hoạt động đã thay đổi. Hãy tải lại và kiểm tra trước khi lưu.")
        edit = _validated_edit(activity, values, regulation)
        if form.intent == "preview":
            stored = _stored_values(activity, regulation)
            changed = [
                _preview_row(key, label, stored[key], values[key])
                for key, label in _EDIT_FIELDS
                if key in edit.model_fields_set
                and key in values
                and stored[key].strip() != values[key].strip()
            ]
            if "explicit_drl" in edit.model_fields_set:
                old_drl = _drl_label(stored, regulation) or (
                    f"{len(activity.explicit_drl)} mục từ thông báo"
                    if activity.explicit_drl
                    else ""
                )
                changed.append((_DRL_LABEL, old_drl, _drl_label(values, regulation)))
            return _edit_page(
                request,
                activity,
                values=values,
                version=form.version,
                from_public=form.from_public,
                regulation=regulation,
                source_texts=_source_texts(db, activity_id),
                preview=changed,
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
            from_public=form.from_public,
            regulation=regulation,
            source_texts=_source_texts(db, activity_id),
            error=exc.message_vi,
            status=exc.status,
        )
    return _activity_url(
        activity_id, done="saved" if revision else "unchanged", from_public=form.from_public
    )


def _parse_schedule(
    item: ActivityDTO | SessionDTO,
    start_text: str,
    end_text: str,
    *,
    field_prefix: str = "",
) -> tuple[datetime | None, bool, datetime | None]:
    """Parse Vietnam-local schedule inputs and retain precision on untouched timestamps."""
    parsed = []
    for field, value, current, timed in (
        (ActivityField.START, start_text, item.start_at, item.start_has_time),
        (ActivityField.END, end_text, item.end_at, True),
    ):
        value = value.strip()
        try:
            date_time, has_time = ingestion.parse_form_datetime(value, field)
        except ValidationError as exc:
            raise ValidationError(
                exc.message_vi, details={f"{field_prefix}{field.value}": exc.message_vi}
            ) from exc
        if value == vn_input_datetime(current, timed).replace("T", " "):
            date_time, has_time = current, timed and current is not None
        parsed.append((date_time, has_time))
    (start, has_time), (end, _) = parsed
    if end is not None and (start is None or end < start):
        message = "Nhập thời gian bắt đầu và chọn thời gian kết thúc từ mốc đó trở đi."
        raise ValidationError(message, details={f"{field_prefix}end": message})
    return start, has_time, end


def _reschedule_edit(activity: ActivityDTO, form: _StatusForm) -> ActivityEdit:
    if len(form.session_start) != len(activity.sessions) or len(form.session_end) != len(
        activity.sessions
    ):
        raise InvalidStateError("Danh sách buổi đã thay đổi. Hãy tải lại hoạt động.")
    start, has_time, end = _parse_schedule(activity, form.start_at, form.end_at)
    edit = ActivityEdit(start_at=start, start_has_time=has_time, end_at=end)
    sessions = []
    for index, (session, start_text, end_text) in enumerate(
        zip(activity.sessions, form.session_start, form.session_end, strict=True)
    ):
        prefix = f"session_{index}_"
        session_start, session_has_time, session_end = _parse_schedule(
            session, start_text, end_text, field_prefix=prefix
        )
        if session_start is not None and (
            (start is not None and session_start < start)
            or (end is not None and (session_end or session_start) > end)
        ):
            message = "Lịch buổi phải nằm trong khoảng thời gian của hoạt động."
            raise ValidationError(message, details={f"{prefix}start": message})
        sessions.append(
            SessionEdit(
                id=session.id,
                label=session.label,
                location_text=session.location_text,
                start_at=session_start,
                start_has_time=session_has_time,
                end_at=session_end,
            )
        )
    if sessions:
        edit.sessions = sessions
    if not any(item.start_at is not None for item in (edit, *sessions)):
        message = "Nhập thời gian bắt đầu của hoạt động hoặc ít nhất một buổi."
        raise ValidationError(message, details={"start": message})
    return edit


@router.post("/admin/activities/{activity_id}/status", response_model=None)
def update_status(
    request: Request,
    activity_id: UUID,
    form: Annotated[_StatusForm, Form()],
    db: Db,
    admin: Admin,
) -> Response:
    action = form.action
    try:
        with db.begin_nested():
            catalog.admin_catalog.lock_version(db, activity_id, form.version)
            activity = catalog.get_activity_for_admin(db, activity_id)
            if action == "approve":
                moderation.approve_activity(db, admin.id, activity_id)
                return _activity_url(activity_id, done="approved", from_public=form.from_public)
            if activity.status != ActivityStatus.PUBLISHED:
                raise InvalidStateError("Thao tác này chỉ áp dụng cho hoạt động đang công bố.")
            if action == "hold":
                reason = form.reason.strip()
                if not reason or len(reason) > 300:
                    message = "Nhập lý do gỡ hoạt động, tối đa 300 ký tự."
                    raise ValidationError(message, details={"reason": message})
                catalog.moderate_activity_status(
                    db, admin.id, activity_id, ActivityStatus.PENDING_REVIEW, note_vi=reason
                )
            elif action == "resume":
                catalog.admin_catalog.resume_schedule(
                    db, admin.id, activity_id, ActivityEdit(), expected_updated_at=form.version
                )
            else:
                if not form.official_notice:
                    message = "Hãy xác nhận đã đối chiếu với thông báo chính thức."
                    raise ValidationError(message, details={"official_notice": message})
                if action == "cancel":
                    catalog.set_cancelled(db, admin.id, activity_id, None)
                elif action == "postpone":
                    if activity.schedule_postponed:
                        raise InvalidStateError("Hoạt động đã được ghi nhận tạm hoãn.")
                    catalog.set_postponed(db, admin.id, activity_id, None)
                else:
                    if not activity.schedule_postponed:
                        raise InvalidStateError("Hoạt động này hiện không bị hoãn.")
                    catalog.admin_catalog.resume_schedule(
                        db,
                        admin.id,
                        activity_id,
                        _reschedule_edit(activity, form),
                        expected_updated_at=form.version,
                    )
    except (InvalidStateError, ValidationError) as exc:
        current = catalog.get_activity_for_admin(db, activity_id)
        return _activity_page(
            request, db, current, form=form, from_public=form.from_public, error=exc
        )
    return _activity_url(activity_id, done=action, from_public=form.from_public)


@router.post("/admin/activities/{activity_id}/delete", response_model=None)
def delete_activity(
    request: Request,
    activity_id: UUID,
    form: Annotated[_DeleteForm, Form()],
    db: Db,
    admin: Admin,
) -> Response:
    reason = form.reason.strip()
    try:
        with db.begin_nested():
            if not reason or len(reason) > 300:
                message = "Nhập lý do xóa bài, tối đa 300 ký tự."
                raise ValidationError(message, details={"delete_reason": message})
            catalog.admin_catalog.remove_from_catalog(
                db, admin.id, activity_id, expected_updated_at=form.version, reason=reason
            )
    except (InvalidStateError, ValidationError) as exc:
        return _activity_page(
            request,
            db,
            catalog.get_activity_for_admin(db, activity_id),
            deletion=form,
            from_public=form.from_public,
            error=exc,
        )
    return RedirectResponse("/admin/activities?done=deleted", 303)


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
