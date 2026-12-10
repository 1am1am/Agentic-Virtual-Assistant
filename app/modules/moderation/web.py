"""Admin moderation queue routes (/admin/moderation) protected by require_admin (Plan 4A).

Owner: M9, M6 | Layer: edge | Status: implemented (Plan 4A)
Routes and partials of this module. Edge layer: may call any module's service.py.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.contracts.common import CurrentUser
from app.contracts.drl import EvaluationDTO
from app.contracts.enums import DRLBasis
from app.contracts.extraction import EligibilityConstraints
from app.core.deps import get_db, require_admin
from app.core.errors import InvalidStateError, NotFoundError, ValidationError
from app.core.templating import templates
from app.modules.catalog.service import admin_catalog
from app.modules.drl import service as drl_service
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

_CONFIDENCE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("all", "Tất cả độ tin cậy"),
    ("high", "Cao (Sẵn sàng)"),
    ("medium", "Trung bình"),
    ("low", "Thấp (Cần rà kỹ)"),
)

_READINESS_OPTIONS: tuple[tuple[str, str], ...] = (
    ("all", "Tất cả tình trạng"),
    ("ready", "Đủ thông tin"),
    ("needs_review", "Còn trường cần kiểm tra"),
)

_DONE_MESSAGES_VI: dict[str, str] = {
    "approved": "Đã duyệt và công bố hoạt động lên danh mục. Người gửi đã được thông báo.",
    "rejected": "Đã từ chối hoạt động và gửi lý do cho người đăng.",
    "bulk_approved": "Đã duyệt và công bố đồng loạt {count} hoạt động.",
    "bulk_rejected": "Đã từ chối đồng loạt {count} hoạt động.",
}

_REJECT_REASON_PRESETS: tuple[tuple[str, str], ...] = (
    ("not_student_activity", "Không phải hoạt động dành cho sinh viên."),
    ("missing_info", "Thiếu thông tin quan trọng (thời gian, địa điểm hoặc đơn vị tổ chức)."),
    ("expired", "Hoạt động đã hết hạn đăng ký hoặc đã diễn ra."),
    ("duplicate", "Trùng với hoạt động đã có trên hệ thống."),
    ("unverified_source", "Nguồn thông tin chưa đủ căn cứ để xác thực."),
    ("other", "Lý do khác"),
)

_REJECT_PRESET_TEXT: dict[str, str] = {
    code: label for code, label in _REJECT_REASON_PRESETS if code != "other"
}
_MIN_CUSTOM_REJECT_REASON_LEN = 10

_FORMAT_LABELS_VI: dict[str, str] = {
    "offline": "Trực tiếp",
    "online": "Trực tuyến",
    "hybrid": "Kết hợp",
}
_BASIS_LABELS_VI: dict[DRLBasis, str] = {
    DRLBasis.EXPLICIT: "ghi rõ",
    DRLBasis.ESTIMATED: "ước tính",
    DRLBasis.UNKNOWN: "chưa rõ",
}


def _points_vi(low: float | None, high: float | None) -> str:
    """``(5, 5) -> "5"``, ``(2.5, 4) -> "2,5–4"``, missing values -> ``"?"``."""

    def one(value: float | None) -> str:
        return "?" if value is None else f"{value:g}".replace(".", ",")

    return one(low) if low == high else f"{one(low)}–{one(high)}"


def drl_lines_vi(evaluation: EvaluationDTO | None) -> list[str]:
    """One short line per ĐRL option of the current evaluation, for the admin's decision.

    Pure. Every line comes from M5's evaluation (regulation rule or explicit claim); nothing here
    computes points. An activity without an evaluation gives ``[]`` (the page shows "Chưa rõ").

    >>> # option C3, explicit, 5..5  -> "C3 · +5 (ghi rõ)"
    >>> # option C2, estimated, 2..4 -> "C2 · +2–4 (ước tính)"
    """
    if evaluation is None:
        return []
    lines: list[str] = []
    for option in evaluation.options:
        if option.basis == DRLBasis.UNKNOWN or option.category_code is None:
            continue
        points = _points_vi(option.points_min, option.points_max)
        line = f"{option.category_code} · +{points} ({_BASIS_LABELS_VI[option.basis]})"
        if line not in lines:
            lines.append(line)
    return lines


def eligibility_vi(eligibility: EligibilityConstraints) -> str | None:
    """Short Vietnamese audience text, or ``None`` when the announcement says nothing.

    >>> eligibility_vi(EligibilityConstraints(open_to_all_students=True))
    'Mọi sinh viên'
    >>> eligibility_vi(EligibilityConstraints(faculty_codes=["cntt"], cohorts=["K24"]))
    'Khoa: cntt · Khóa: K24'
    >>> eligibility_vi(EligibilityConstraints()) is None
    True
    """
    parts: list[str] = []
    if eligibility.open_to_all_students:
        parts.append("Mọi sinh viên")
    faculties = [*eligibility.faculty_codes, *eligibility.unmapped_faculties]
    if faculties:
        parts.append("Khoa: " + ", ".join(faculties))
    if eligibility.cohorts:
        parts.append("Khóa: " + ", ".join(eligibility.cohorts))
    if eligibility.other_conditions:
        parts.append(eligibility.other_conditions)
    return " · ".join(parts) or None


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


_PAGE_SIZE_OPTIONS: tuple[int, ...] = (12, 24, 50)


def _normalize_page_size(raw: int | None) -> int:
    return raw if raw in _PAGE_SIZE_OPTIONS else 12


def _normalize_source_filter(raw: str | None) -> str:
    cleaned = (raw or "all").strip().casefold()
    valid = {code for code, _ in _SOURCE_OPTIONS}
    return cleaned if cleaned in valid else "all"


def _normalize_confidence_filter(raw: str | None) -> str:
    cleaned = (raw or "all").strip().casefold()
    valid = {code for code, _ in _CONFIDENCE_OPTIONS}
    return cleaned if cleaned in valid else "all"


def _normalize_readiness_filter(raw: str | None) -> str:
    cleaned = (raw or "all").strip().casefold()
    valid = {code for code, _ in _READINESS_OPTIONS}
    return cleaned if cleaned in valid else "all"


def _normalize_view_mode(raw: str | None) -> str:
    cleaned = (raw or "detail").strip().casefold()
    return cleaned if cleaned in {"detail", "compact"} else "detail"


def _queue_context(
    db: Session,
    admin: CurrentUser,
    *,
    source_filter: str,
    confidence_filter: str = "all",
    readiness_filter: str = "all",
    view_mode: str = "detail",
    title: str = "",
    page: int = 1,
    page_size: int = 12,
    done: str | None = None,
    count: int | None = None,
    skipped: int = 0,
    clear_bulk_selection: bool = False,
    error_message_vi: str | None = None,
    error_activity_id: UUID | None = None,
    form_values: dict[str, str] | None = None,
    reject_errors: dict[str, str] | None = None,
) -> dict[str, object]:
    policy = moderation_service.load_moderation_policy()
    normalized_size = _normalize_page_size(page_size)
    results = moderation_service._page_pending_queue(
        db,
        source_filter=source_filter,
        confidence_filter=confidence_filter,
        readiness_filter=readiness_filter,
        title=title,
        page=page,
        page_size=normalized_size,
        policy=policy,
    )
    activity_ids = [item.activity.id for item in results.items]
    media_by_activity = moderation_service.list_activity_media_ids(db, activity_ids)
    evaluations = drl_service.get_current_evaluations(db, activity_ids)
    drl_by_activity = {aid: drl_lines_vi(evaluations.get(aid)) for aid in activity_ids}
    flash_messages: list[dict[str, str]] = []
    if done and done in _DONE_MESSAGES_VI:
        msg = _DONE_MESSAGES_VI[done]
        if "{count}" in msg:
            msg = msg.format(count=max(0, count or 0))
        flash_messages.append({"level": "success", "text": msg})
        if skipped and done in {"bulk_approved", "bulk_rejected"}:
            flash_messages.append({"level": "warning", "text": _bulk_skipped_message(skipped)})
    return {
        "user": admin,
        "items": results.items,
        "results": results,
        "media_by_activity": media_by_activity,
        "drl_by_activity": drl_by_activity,
        "format_labels": _FORMAT_LABELS_VI,
        "eligibility_vi": eligibility_vi,
        "title_filter": title,
        "source_filter": source_filter,
        "confidence_filter": confidence_filter,
        "readiness_filter": readiness_filter,
        "view_mode": view_mode,
        "page_size": normalized_size,
        "page_size_options": _PAGE_SIZE_OPTIONS,
        "source_options": _SOURCE_OPTIONS,
        "confidence_options": _CONFIDENCE_OPTIONS,
        "readiness_options": _READINESS_OPTIONS,
        "source_labels": _SOURCE_LABELS_VI,
        "reject_reason_presets": _REJECT_REASON_PRESETS,
        "policy": policy,
        "mode_label_vi": _MODE_LABELS_VI.get(policy.mode, policy.mode),
        "flash_messages": flash_messages,
        "clear_bulk_selection": clear_bulk_selection,
        "error_message_vi": error_message_vi,
        "error_activity_id": error_activity_id,
        "form_values": form_values or {},
        "reject_errors": reject_errors or {},
    }


def _moderation_redirect_url(
    *,
    source_filter: str,
    confidence_filter: str = "all",
    readiness_filter: str = "all",
    view_mode: str = "detail",
    done: str,
    title: str,
    page: int,
    page_size: int = 12,
    count: int | None = None,
    skipped: int = 0,
) -> str:
    params: dict[str, str | int] = {"done": done}
    if count is not None:
        params["count"] = count
    if skipped:
        params["skipped"] = skipped
    if source_filter and source_filter != "all":
        params["source"] = source_filter
    if confidence_filter and confidence_filter != "all":
        params["confidence"] = confidence_filter
    if readiness_filter and readiness_filter != "all":
        params["readiness"] = readiness_filter
    if view_mode == "compact":
        params["view"] = "compact"
    if title:
        params["q"] = title
    if page > 1:
        params["page"] = page
    if page_size != 12:
        params["page_size"] = page_size
    return f"/admin/moderation?{urlencode(params)}"


@router.get("/admin/moderation", response_class=HTMLResponse)
def moderation_queue_page(
    request: Request,
    source: str | None = Query(default=None),
    confidence: str | None = Query(default=None),
    readiness: str | None = Query(default=None),
    view: str | None = Query(default=None),
    q: str = Query(default="", max_length=160),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=12),
    done: str | None = Query(default=None),
    count: int | None = Query(default=None, ge=0),
    skipped: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    admin: CurrentUser = Depends(require_admin),
) -> HTMLResponse:
    """Render the admin moderation queue with filters and detail/compact view mode."""
    ctx = _queue_context(
        db,
        admin,
        source_filter=_normalize_source_filter(source),
        confidence_filter=_normalize_confidence_filter(confidence),
        readiness_filter=_normalize_readiness_filter(readiness),
        view_mode=_normalize_view_mode(view),
        title=q.strip(),
        page=page,
        page_size=page_size,
        done=done,
        count=count,
        skipped=skipped,
    )
    return templates.TemplateResponse(request, "admin/moderation.html", ctx)


@router.get("/admin/moderation/media/{media_id}", response_model=None)
def moderation_media_preview(
    media_id: UUID,
    db: Session = Depends(get_db),
    _admin: CurrentUser = Depends(require_admin),
) -> Response:
    """Serve temporary RawMedia image bytes for admin moderation preview."""
    found = moderation_service.get_moderation_media(db, media_id)
    if found is None:
        return Response(status_code=404)
    data, mime = found
    return Response(
        content=data,
        media_type=mime,
        headers={"Cache-Control": "private, max-age=300"},
    )


def _has_reviewed_versions(activity_ids: list[UUID], versions: list[datetime]) -> bool:
    return len(set(activity_ids)) == len(activity_ids) == len(versions) and all(
        version.utcoffset() is not None for version in versions
    )


def _bulk_selection_error(activity_ids: list[UUID]) -> str:
    if not activity_ids:
        return "Vui lòng chọn ít nhất một hoạt động."
    return "Không xác định được phiên bản bài đã xem. Hãy tải lại hàng đợi và chọn lại."


def _bulk_skipped_message(count: int) -> str:
    return (
        f"Đã bỏ qua {count} bài vì nội dung hoặc trạng thái đã thay đổi. Hãy kiểm tra lại hàng đợi."
    )


def _apply_bulk_decisions(
    db: Session,
    activity_ids: list[UUID],
    versions: list[datetime],
    apply: Callable[[UUID], object],
) -> int:
    """Check each reviewed version under lock, then apply the decision in the same transaction."""
    applied = 0
    # Use a common lock order for overlapping batches.
    for activity_id, version in sorted(zip(activity_ids, versions, strict=True)):
        try:
            admin_catalog.lock_version(db, activity_id, version)
            apply(activity_id)
        except (InvalidStateError, NotFoundError):
            continue
        applied += 1
    return applied


@router.post("/admin/moderation/bulk-approve", response_model=None)
def bulk_approve_moderation_items(
    request: Request,
    activity_ids: list[UUID] = Form(default=[]),
    activity_versions: list[datetime] = Form(default=[]),
    note_vi: str = Form(default="", max_length=300),
    source: str = Form(default="all"),
    confidence: str = Form(default="all"),
    readiness: str = Form(default="all"),
    view: str = Form(default="detail"),
    q: str = Form(default="", max_length=160),
    page: int = Form(default=1, ge=1),
    page_size: int = Form(default=12),
    db: Session = Depends(get_db),
    admin: CurrentUser = Depends(require_admin),
) -> Response:
    """Bulk-approve selected pending-review activities -> PUBLISHED."""
    source_filter = _normalize_source_filter(source)
    confidence_filter = _normalize_confidence_filter(confidence)
    readiness_filter = _normalize_readiness_filter(readiness)
    view_mode = _normalize_view_mode(view)
    if not activity_ids or not _has_reviewed_versions(activity_ids, activity_versions):
        ctx = _queue_context(
            db,
            admin,
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            title=q.strip(),
            page=page,
            page_size=page_size,
            error_message_vi=_bulk_selection_error(activity_ids),
            clear_bulk_selection=bool(activity_ids),
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=422)

    note = note_vi.strip() or None
    approved_count = _apply_bulk_decisions(
        db,
        activity_ids,
        activity_versions,
        lambda aid: moderation_service.approve_activity(db, admin.id, aid, note_vi=note),
    )
    skipped = len(activity_ids) - approved_count
    if approved_count == 0:
        ctx = _queue_context(
            db,
            admin,
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            title=q.strip(),
            page=page,
            page_size=page_size,
            error_message_vi=_bulk_skipped_message(skipped),
            clear_bulk_selection=True,
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=409)
    return RedirectResponse(
        url=_moderation_redirect_url(
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            done="bulk_approved",
            count=approved_count,
            skipped=skipped,
            title=q.strip(),
            page=page,
            page_size=_normalize_page_size(page_size),
        ),
        status_code=303,
    )


@router.post("/admin/moderation/bulk-reject", response_model=None)
def bulk_reject_moderation_items(
    request: Request,
    activity_ids: list[UUID] = Form(default=[]),
    activity_versions: list[datetime] = Form(default=[]),
    reason_preset: str = Form(default=""),
    reason_vi: str = Form(default="", max_length=500),
    source: str = Form(default="all"),
    confidence: str = Form(default="all"),
    readiness: str = Form(default="all"),
    view: str = Form(default="detail"),
    q: str = Form(default="", max_length=160),
    page: int = Form(default=1, ge=1),
    page_size: int = Form(default=12),
    db: Session = Depends(get_db),
    admin: CurrentUser = Depends(require_admin),
) -> Response:
    """Bulk-reject selected pending-review activities with a shared reason."""
    source_filter = _normalize_source_filter(source)
    confidence_filter = _normalize_confidence_filter(confidence)
    readiness_filter = _normalize_readiness_filter(readiness)
    view_mode = _normalize_view_mode(view)
    if not activity_ids or not _has_reviewed_versions(activity_ids, activity_versions):
        ctx = _queue_context(
            db,
            admin,
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            title=q.strip(),
            page=page,
            page_size=page_size,
            error_message_vi=_bulk_selection_error(activity_ids),
            clear_bulk_selection=bool(activity_ids),
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=422)
    try:
        resolved_reason = _resolve_reject_reason(reason_preset, reason_vi)
        if not resolved_reason:
            raise ValidationError("Vui lòng chọn hoặc nhập lý do từ chối.")
        if len(resolved_reason) > 500:
            raise ValidationError("Lý do từ chối không được vượt quá 500 ký tự.")
    except ValidationError as exc:
        ctx = _queue_context(
            db,
            admin,
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            title=q.strip(),
            page=page,
            page_size=page_size,
            error_message_vi=exc.message_vi,
            form_values={"bulk_reason_preset": reason_preset, "bulk_reason_vi": reason_vi},
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=422)

    rejected_count = _apply_bulk_decisions(
        db,
        activity_ids,
        activity_versions,
        lambda aid: moderation_service.reject_activity(
            db, admin.id, aid, reason_vi=resolved_reason
        ),
    )
    skipped = len(activity_ids) - rejected_count
    if rejected_count == 0:
        ctx = _queue_context(
            db,
            admin,
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            title=q.strip(),
            page=page,
            page_size=page_size,
            error_message_vi=_bulk_skipped_message(skipped),
            clear_bulk_selection=True,
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=409)
    return RedirectResponse(
        url=_moderation_redirect_url(
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            done="bulk_rejected",
            count=rejected_count,
            skipped=skipped,
            title=q.strip(),
            page=page,
            page_size=_normalize_page_size(page_size),
        ),
        status_code=303,
    )


@router.post("/admin/moderation/{activity_id}/approve", response_model=None)
def approve_moderation_item(
    request: Request,
    activity_id: UUID,
    note_vi: str = Form(default="", max_length=300),
    version: datetime | None = Form(default=None),
    source: str = Form(default="all"),
    confidence: str = Form(default="all"),
    readiness: str = Form(default="all"),
    view: str = Form(default="detail"),
    q: str = Form(default="", max_length=160),
    page: int = Form(default=1, ge=1),
    page_size: int = Form(default=12),
    db: Session = Depends(get_db),
    admin: CurrentUser = Depends(require_admin),
) -> Response:
    """Approve a pending-review activity -> PUBLISHED, write revision, and notify submitter."""
    source_filter = _normalize_source_filter(source)
    confidence_filter = _normalize_confidence_filter(confidence)
    readiness_filter = _normalize_readiness_filter(readiness)
    view_mode = _normalize_view_mode(view)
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
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            title=q.strip(),
            page=page,
            page_size=page_size,
            error_message_vi=exc.message_vi,
            error_activity_id=activity_id,
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=409)
    return RedirectResponse(
        url=_moderation_redirect_url(
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            done="approved",
            title=q.strip(),
            page=page,
            page_size=_normalize_page_size(page_size),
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
    confidence: str = Form(default="all"),
    readiness: str = Form(default="all"),
    view: str = Form(default="detail"),
    q: str = Form(default="", max_length=160),
    page: int = Form(default=1, ge=1),
    page_size: int = Form(default=12),
    db: Session = Depends(get_db),
    admin: CurrentUser = Depends(require_admin),
) -> Response:
    """Reject a pending-review activity -> REJECTED (ADMIN_REJECTED), write revision, notify submitter."""
    source_filter = _normalize_source_filter(source)
    confidence_filter = _normalize_confidence_filter(confidence)
    readiness_filter = _normalize_readiness_filter(readiness)
    view_mode = _normalize_view_mode(view)
    try:
        if version is not None:
            admin_catalog.lock_version(db, activity_id, version)
        resolved_reason = _resolve_reject_reason(reason_preset, reason_vi)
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
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            title=q.strip(),
            page=page,
            page_size=page_size,
            error_message_vi=exc.message_vi,
            error_activity_id=activity_id,
            form_values={"reason_preset": reason_preset, "reason_vi": reason_vi},
            reject_errors=exc.details,
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=422)
    except InvalidStateError as exc:
        ctx = _queue_context(
            db,
            admin,
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            title=q.strip(),
            page=page,
            page_size=page_size,
            error_message_vi=exc.message_vi,
            error_activity_id=activity_id,
        )
        return templates.TemplateResponse(request, "admin/moderation.html", ctx, status_code=409)
    return RedirectResponse(
        url=_moderation_redirect_url(
            source_filter=source_filter,
            confidence_filter=confidence_filter,
            readiness_filter=readiness_filter,
            view_mode=view_mode,
            done="rejected",
            title=q.strip(),
            page=page,
            page_size=_normalize_page_size(page_size),
        ),
        status_code=303,
    )
