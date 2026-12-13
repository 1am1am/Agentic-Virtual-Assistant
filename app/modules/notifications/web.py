"""/notifications, /partials/bell, and mark-read routes (T4.6).

Owner: M4 | Layer: L1 | Status: implemented (T4.6)
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.contracts.common import CurrentUser
from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationDTO
from app.core.deps import get_db, require_user
from app.core.errors import ValidationError
from app.core.templating import templates
from app.core.timeutil import to_local
from app.modules.catalog import service as catalog
from app.modules.notifications.service import (
    _notification_page,
    is_catalog_removal,
    list_notifications,
    mark_all_read,
    mark_read,
    plan_review_link,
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
    if is_catalog_removal(item.payload.changes):
        return None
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
    before: str = "",
) -> dict[str, object]:
    cursor = None
    if before:
        try:
            stamp, notification_id = before.split("~", maxsplit=1)
            when = datetime.fromisoformat(stamp)
            if when.utcoffset() is None:
                raise ValueError
            cursor = (when, UUID(notification_id))
        except ValueError as exc:
            raise ValidationError("Trang thông báo không hợp lệ.") from exc
    rows, has_older = _notification_page(db, user.id, unread_only=unread_only, before=cursor)
    filter_params = {"unread_only": "true"} if unread_only else {}
    first_query = urlencode(filter_params)
    current_query = urlencode({**filter_params, "before": before}) if before else first_query
    older_url = None
    if has_older:
        last = rows[-1]
        stamp = last.delivered_at.isoformat()
        if last.delivered_at.utcoffset() is None:
            stamp += "+00:00"
        older_url = "/notifications?" + urlencode(
            {**filter_params, "before": f"{stamp}~{last.notification.id}"}
        )
    count = unread_count(db, user.id)
    # An older reminder may point at a post removed since delivery, even when the
    # removal notice is on another page. Keep the history but hide unavailable actions.
    ids = [row.notification.activity_id for row in rows if row.notification.activity_id]
    visible = {activity.id for activity in catalog.get_activities(db, ids)}
    view_items = []
    for entry in rows:
        item = entry.notification
        link = _resolve_link(item)
        if (
            link
            and link.startswith(("/activities/", "/tracker/review/"))
            and item.activity_id not in visible
        ):
            link = None
        view_items.append(
            {
                "id": item.id,
                "type_label": _TYPE_LABELS_VI.get(item.type, "Thông báo"),
                "title_vi": item.title_vi,
                "message_vi": item.message_vi,
                "link": link,
                "review_link": plan_review_link(item) if item.activity_id in visible else None,
                "time_label": _format_local_time(item),
                "read": item.read,
            }
        )
    return {
        "user": user,
        "notifications": view_items,
        "unread_count": count,
        "unread_only": unread_only,
        "first_url": "/notifications" + (f"?{first_query}" if first_query else ""),
        "page_query": f"?{current_query}" if current_query else "",
        "on_older_page": bool(before),
        "older_url": older_url,
    }


@router.get("/notifications", response_class=HTMLResponse)
def notifications_page(
    request: Request,
    unread_only: bool = Query(default=False),
    before: str = Query(default="", max_length=96),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the user's in-app notifications list page."""
    ctx = _notifications_page_context(db, user, unread_only=unread_only, before=before)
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
    unread_only: bool = Query(default=False),
    before: str = Query(default="", max_length=96),
) -> Response:
    """Mark one notification as read (ownership enforced; 404 for other users)."""
    mark_read(db, user.id, notification_id)
    return _after_mark_read(request, db, user, unread_only, before)


@router.post("/notifications/read-all", response_model=None)
def mark_all_notifications_read_route(
    request: Request,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
    unread_only: bool = Query(default=False),
    before: str = Query(default="", max_length=96),
) -> Response:
    """Mark all delivered notifications for the current user as read."""
    mark_all_read(db, user.id)
    return _after_mark_read(request, db, user, unread_only, before)


def _after_mark_read(
    request: Request, db: Session, user: CurrentUser, unread_only: bool, before: str
) -> Response:
    ctx = _notifications_page_context(db, user, unread_only=unread_only, before=before)
    if request.headers.get("HX-Request") == "true":
        return templates.TemplateResponse(
            request,
            "notifications/list.html",
            {**ctx, "fragment": True},
            headers={"HX-Trigger": "notificationsChanged"},
        )
    return RedirectResponse(url=f"/notifications{ctx['page_query']}", status_code=303)
