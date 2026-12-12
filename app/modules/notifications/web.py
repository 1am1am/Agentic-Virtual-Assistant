"""/notifications, /partials/bell, and mark-read routes (T4.6).

Owner: M4 | Layer: L1 | Status: implemented (T4.6)
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

from __future__ import annotations

from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.contracts.common import CurrentUser
from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationDTO
from app.core.deps import get_db, require_user
from app.core.templating import templates
from app.core.timeutil import to_local
from app.modules.notifications.service import (
    list_notifications,
    mark_all_read,
    mark_read,
    unread_count,
)

router = APIRouter(tags=["notifications"])

_ALLOWED_LINK_PREFIXES = (
    "/activities/",
    "/confirm/",
    "/reports/",
    "/submissions",
    "/tracker",
    "/tasks",
    "/dashboard",
    "/regulation",
)

_TYPE_LABELS_VI: dict[NotificationType, str] = {
    NotificationType.REMINDER_DEADLINE: "Nhắc hạn đăng ký",
    NotificationType.REMINDER_START: "Nhắc bắt đầu",
    NotificationType.TIME_UNKNOWN: "Chưa rõ thời gian",
    NotificationType.ACTIVITY_CHANGED: "Hoạt động thay đổi",
    NotificationType.VERIFICATION_NEEDED: "Cần xác nhận",
    NotificationType.REPORT_RECEIVED: "Có người báo sai",
    NotificationType.MODERATION_DECISION: "Kết quả duyệt bài",
}


def _safe_notification_link(link: str) -> str | None:
    if not link.startswith("/") or link.startswith("//"):
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in link):
        return None
    parts = urlsplit(link)
    if parts.scheme or parts.netloc:
        return None
    if any(seg in (".", "..") for seg in parts.path.split("/")):
        return None
    if any(
        parts.path == prefix or parts.path.startswith(prefix) for prefix in _ALLOWED_LINK_PREFIXES
    ):
        return link
    return None


def _resolve_link(item: NotificationDTO) -> str | None:
    if item.payload.link:
        return _safe_notification_link(item.payload.link)
    if item.type == NotificationType.VERIFICATION_NEEDED and item.activity_id is not None:
        return f"/confirm/{item.activity_id}"
    if item.type == NotificationType.REPORT_RECEIVED and item.payload.task_id is not None:
        return f"/reports/{item.payload.task_id}"
    if item.activity_id is not None:
        return f"/activities/{item.activity_id}"
    return None


def _format_local_time(item: NotificationDTO) -> str:
    local_dt = to_local(item.due_at)
    return local_dt.strftime("%d/%m/%Y · %H:%M")


def _notifications_page_context(
    db: Session,
    user: CurrentUser,
    *,
    unread_only: bool = False,
) -> dict[str, object]:
    items = list_notifications(db, user.id, unread_only=unread_only)
    count = unread_count(db, user.id)
    view_items = [
        {
            "id": item.id,
            "type_label": _TYPE_LABELS_VI.get(item.type, "Thông báo"),
            "title_vi": item.title_vi,
            "message_vi": item.message_vi,
            "link": _resolve_link(item),
            "time_label": _format_local_time(item),
            "read": item.read,
        }
        for item in items
    ]
    return {
        "user": user,
        "notifications": view_items,
        "unread_count": count,
        "unread_only": unread_only,
    }


@router.get("/notifications", response_class=HTMLResponse)
def notifications_page(
    request: Request,
    unread_only: bool = Query(default=False),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the user's in-app notifications list page."""
    ctx = _notifications_page_context(db, user, unread_only=unread_only)
    return templates.TemplateResponse(request, "notifications/list.html", ctx)


@router.get("/partials/notifications/recent", response_class=HTMLResponse)
def notification_preview(
    request: Request,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Preview only delivered items for the signed-in student, without marking them read."""
    return templates.TemplateResponse(
        request,
        "notifications/recent.html",
        {"items": list_notifications(db, user.id, limit=4), "time_label": _format_local_time},
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/partials/bell", response_class=HTMLResponse)
def notification_bell_partial(
    request: Request,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the navbar bell partial with the current unread count (polls every 60s)."""
    count = unread_count(db, user.id)
    return templates.TemplateResponse(
        request,
        "components/bell.html",
        {"unread_count": count},
    )


@router.post("/notifications/{notification_id}/read", response_model=None)
def mark_notification_read_route(
    request: Request,
    notification_id: UUID,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """Mark one notification as read (ownership enforced; 404 for other users)."""
    mark_read(db, user.id, notification_id)
    if request.headers.get("HX-Request") == "true":
        ctx = {**_notifications_page_context(db, user), "fragment": True}
        return templates.TemplateResponse(
            request,
            "notifications/list.html",
            ctx,
            headers={"HX-Trigger": "notificationsChanged"},
        )
    return RedirectResponse(url="/notifications", status_code=303)


@router.post("/notifications/read-all", response_model=None)
def mark_all_notifications_read_route(
    request: Request,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """Mark all delivered notifications for the current user as read."""
    mark_all_read(db, user.id)
    if request.headers.get("HX-Request") == "true":
        ctx = {**_notifications_page_context(db, user), "fragment": True}
        return templates.TemplateResponse(
            request,
            "notifications/list.html",
            ctx,
            headers={"HX-Trigger": "notificationsChanged"},
        )
    return RedirectResponse(url="/notifications", status_code=303)
