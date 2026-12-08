"""Admin moderation queue routes (/admin/moderation) protected by require_admin (Plan 4A).

Owner: M9, M6 | Layer: edge | Status: implemented (Plan 4A)
Routes and partials of this module. Edge layer: may call any module's service.py.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.contracts.common import CurrentUser
from app.core.deps import get_db, require_admin
from app.core.errors import InvalidStateError, ValidationError
from app.core.templating import templates
from app.modules.catalog.service import admin_catalog
from app.modules.moderation import service as moderation_service

router = APIRouter(tags=["admin"], dependencies=[Depends(require_admin)])

_SOURCE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("all", "Tất cả nguồn"),
    ("text", "Văn bản dán"),
    ("url", "Đường dẫn"),
    ("poster", "Ảnh poster"),
    ("facebook", "Facebook"),
)

_SOURCE_LABELS_VI: dict[str, str] = {
    "text": "Văn bản",
    "url": "Đường dẫn",
    "poster": "Poster",
    "facebook": "Facebook",
}

_MODE_LABELS_VI: dict[str, str] = {
    "open": "Mở (tự đăng)",
    "admin_review": "Duyệt thủ công (admin_review)",
    "hybrid": "Kết hợp (hybrid)",
}

_DONE_MESSAGES_VI: dict[str, str] = {
    "approved": "Đã duyệt và công bố hoạt động lên danh mục. Người gửi đã được thông báo.",
    "rejected": "Đã từ chối hoạt động và gửi lý do cho người đăng.",
}

_REJECT_REASON_PRESETS: tuple[tuple[str, str], ...] = (
    ("not_student_activity", "Không phải hoạt động dành cho sinh viên."),
    ("missing_info", "Thiếu thông tin quan trọng (thời gian, địa điểm hoặc đơn vị tổ chức)."),
    ("expired", "Hoạt động đã hết hạn đăng ký hoặc đã diễn ra."),
    ("duplicate", "Trùng với hoạt động đã có trên hệ thống."),
    ("unverified_source", "Nguồn thông tin chưa đủ căn cứ để xác thực."),
    ("other", "Lý do khác (nhập chi tiết bên dưới)"),
)

_REJECT_PRESET_TEXT: dict[str, str] = {
    code: label for code, label in _REJECT_REASON_PRESETS if code != "other"
}
_MIN_CUSTOM_REJECT_REASON_LEN = 10


def _resolve_reject_reason(reason_preset: str, reason_vi: str) -> str:
    """Resolve final Vietnamese reject reason from optional preset + optional detail text."""
    preset = (reason_preset or "").strip().casefold()
    detail = (reason_vi or "").strip()

    if not preset:
        return detail

    if preset == "other":
        if len(detail) < _MIN_CUSTOM_REJECT_REASON_LEN:
            raise ValidationError(
                f"Khi chọn «Lý do khác», vui lòng nhập lý do cụ thể (ít nhất {_MIN_CUSTOM_REJECT_REASON_LEN} ký tự).",
                details={"reason_vi": f"Cần tối thiểu {_MIN_CUSTOM_REJECT_REASON_LEN} ký tự."},
            )
        return detail

    preset_text = _REJECT_PRESET_TEXT.get(preset)
    if preset_text is None:
        raise ValidationError(
            "Lý do từ chối đã chọn không hợp lệ.",
            details={"reason_preset": "Lý do từ chối không hợp lệ."},
        )
    if detail:
        return f"{preset_text} {detail}"
    return preset_text


def _normalize_source_filter(raw: str | None) -> str:
    cleaned = (raw or "all").strip().casefold()
    valid = {code for code, _ in _SOURCE_OPTIONS}
    return cleaned if cleaned in valid else "all"


def _queue_context(
    db: Session,
    admin: CurrentUser,
    *,
    source_filter: str,
    title: str = "",
    page: int = 1,
    done: str | None = None,
    error_message_vi: str | None = None,
    error_activity_id: UUID | None = None,
    form_values: dict[str, str] | None = None,
) -> dict[str, object]:
    policy = moderation_service.load_moderation_policy()
    results = moderation_service._page_pending_queue(
        db,
        source_filter=source_filter,
        title=title,
        page=page,
        policy=policy,
    )
    flash_messages: list[dict[str, str]] = []
    if done and done in _DONE_MESSAGES_VI:
        flash_messages.append({"level": "success", "text": _DONE_MESSAGES_VI[done]})
    return {
        "user": admin,
        "items": results.items,
        "results": results,
        "title_filter": title,
        "source_filter": source_filter,
        "source_options": _SOURCE_OPTIONS,
        "source_labels": _SOURCE_LABELS_VI,
        "reject_reason_presets": _REJECT_REASON_PRESETS,
        "policy": policy,
        "mode_label_vi": _MODE_LABELS_VI.get(policy.mode, policy.mode),
        "flash_messages": flash_messages,
        "error_message_vi": error_message_vi,
        "error_activity_id": error_activity_id,
        "form_values": form_values or {},
    }


def _moderation_redirect_url(*, source_filter: str, done: str, title: str, page: int) -> str:
    params: dict[str, str | int] = {"done": done}
    if source_filter and source_filter != "all":
        params["source"] = source_filter
    if title:
        params["q"] = title
    if page > 1:
        params["page"] = page
    return f"/admin/moderation?{urlencode(params)}"


@router.get("/admin/moderation", response_class=HTMLResponse)
def moderation_queue_page(
    request: Request,
    source: str | None = Query(default=None),
    q: str = Query(default="", max_length=160),
    page: int = Query(default=1, ge=1),
    done: str | None = Query(default=None),
    db: Session = Depends(get_db),
    admin: CurrentUser = Depends(require_admin),
) -> HTMLResponse:
    """Render the admin moderation queue with optional source filter."""
    source_filter = _normalize_source_filter(source)
    ctx = _queue_context(
        db,
        admin,
        source_filter=source_filter,
        title=q.strip(),
        page=page,
        done=done,
    )
    return templates.TemplateResponse(request, "admin/moderation.html", ctx)


@router.post("/admin/moderation/{activity_id}/approve", response_model=None)
def approve_moderation_item(
    request: Request,
    activity_id: UUID,
    note_vi: str = Form(default="", max_length=300),
    version: datetime | None = Form(default=None),
    source: str = Form(default="all"),
    q: str = Form(default="", max_length=160),
    page: int = Form(default=1, ge=1),
    db: Session = Depends(get_db),
    admin: CurrentUser = Depends(require_admin),
) -> Response:
    """Approve a pending-review activity -> PUBLISHED, write revision, and notify submitter."""
    source_filter = _normalize_source_filter(source)
    try:
        if version is not None:
            admin_catalog.lock_version(db, activity_id, version)
        moderation_service.approve_activity(
            db,
            admin.id,
            activity_id,
            note_vi=note_vi.strip() or None,
        )
    except InvalidStateError as exc:
        ctx = _queue_context(
            db,
            admin,
            source_filter=source_filter,
            title=q.strip(),
            page=page,
            error_message_vi=exc.message_vi,
            error_activity_id=activity_id,
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=409)
    return RedirectResponse(
        url=_moderation_redirect_url(
            source_filter=source_filter,
            done="approved",
            title=q.strip(),
            page=page,
        ),
        status_code=303,
    )


@router.post("/admin/moderation/{activity_id}/reject", response_model=None)
def reject_moderation_item(
    request: Request,
    activity_id: UUID,
    reason_preset: str = Form(default=""),
    reason_vi: str = Form(default="", max_length=500),
    version: datetime | None = Form(default=None),
    source: str = Form(default="all"),
    q: str = Form(default="", max_length=160),
    page: int = Form(default=1, ge=1),
    db: Session = Depends(get_db),
    admin: CurrentUser = Depends(require_admin),
) -> Response:
    """Reject a pending-review activity -> REJECTED (ADMIN_REJECTED), write revision, notify submitter."""
    source_filter = _normalize_source_filter(source)
    try:
        resolved_reason = _resolve_reject_reason(reason_preset, reason_vi)
        if version is not None:
            admin_catalog.lock_version(db, activity_id, version)
        moderation_service.reject_activity(
            db,
            admin.id,
            activity_id,
            reason_vi=resolved_reason,
        )
    except ValidationError as exc:
        ctx = _queue_context(
            db,
            admin,
            source_filter=source_filter,
            title=q.strip(),
            page=page,
            error_message_vi=exc.message_vi,
            error_activity_id=activity_id,
            form_values={"reason_preset": reason_preset, "reason_vi": reason_vi},
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=422)
    except InvalidStateError as exc:
        ctx = _queue_context(
            db,
            admin,
            source_filter=source_filter,
            title=q.strip(),
            page=page,
            error_message_vi=exc.message_vi,
            error_activity_id=activity_id,
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=409)
    return RedirectResponse(
        url=_moderation_redirect_url(
            source_filter=source_filter,
            done="rejected",
            title=q.strip(),
            page=page,
        ),
        status_code=303,
    )
