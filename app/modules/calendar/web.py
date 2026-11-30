"""/calendar, OAuth callback, add-to-calendar partial, .ics download.

Owner: M7 | Layer: L2 | Status: implemented (T7.6, T7.7)
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import logging
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.contracts.calendar import CalendarInfo
from app.contracts.common import CurrentUser, Interval
from app.contracts.enums import CalendarStatus
from app.core import timeutil
from app.core.deps import get_app_settings, get_db, require_user
from app.core.errors import (
    CalendarAuthExpiredError,
    CalendarNotConfiguredError,
    CalendarUnavailableError,
    NotFoundError,
    ValidationError,
)
from app.core.middleware import request_id_of
from app.core.templating import templates
from app.core.urls import activity_url, safe_next
from app.modules.calendar import links, oauth, service
from app.modules.catalog import service as catalog_service
from app.modules.tracker import service as tracker_service

logger = logging.getLogger(__name__)
router = APIRouter(tags=["calendar"])

_PREVIEW_WINDOW = timedelta(days=60)

_FLASH_BY_NOTICE: dict[str, dict[str, str]] = {
    "connected": {
        "level": "success",
        "text": "Đã kết nối Google Calendar và đồng bộ lịch bận thành công.",
    },
    "connected_sync_failed": {
        "level": "warning",
        "text": "Đã kết nối Google Calendar nhưng chưa đồng bộ được lịch bận lúc này. Hãy bấm 'Cập nhật lịch' để thử lại.",
    },
    "not_configured": {
        "level": "warning",
        "text": "Chưa cấu hình Google Calendar (thiếu CALENDAR_TOKEN_KEY hoặc thông tin OAuth).",
    },
    "synced": {
        "level": "success",
        "text": "Đã cập nhật khoảng bận từ Google Calendar.",
    },
    "calendars_saved": {
        "level": "success",
        "text": "Đã lưu danh sách lịch Google và đồng bộ lại.",
    },
    "disconnected": {
        "level": "info",
        "text": "Đã ngắt kết nối Google Calendar và xóa dữ liệu lịch đã nhập.",
    },
    "denied": {
        "level": "warning",
        "text": "Bạn chưa cấp quyền. Bạn vẫn có thể nhập lịch bận thủ công.",
    },
    "oauth_error": {
        "level": "error",
        "text": "Không thể hoàn tất kết nối Google Calendar. Vui lòng thử lại.",
    },
    "expired": {
        "level": "warning",
        "text": "Kết nối Google Calendar đã hết hạn — Kết nối lại.",
    },
    "unavailable": {
        "level": "warning",
        "text": "Không cập nhật được lịch Google lúc này. Dữ liệu cũ vẫn được giữ lại.",
    },
    "invalid_calendars": {
        "level": "error",
        "text": "Hãy chọn ít nhất một lịch Google hợp lệ.",
    },
}


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _clear_oauth_cookie(response: Response) -> Response:
    response.delete_cookie(key=oauth.OAUTH_COOKIE_NAME, path="/")
    return response


def _preview_context(
    db: Session,
    user_id: UUID,
    *,
    error_message: str | None = None,
) -> dict[str, object]:
    connection = service.get_connection(db, user_id)
    now = timeutil.now()
    intervals: list[Interval] = []
    if connection is not None:
        intervals = service.list_busy_intervals(db, user_id, now, now + _PREVIEW_WINDOW)
    is_expired = connection is not None and connection.status == CalendarStatus.EXPIRED
    return {
        "connection": connection,
        "intervals": intervals,
        "is_expired": is_expired,
        "error_message": error_message,
    }


@router.get("/calendar", response_class=HTMLResponse)
def calendar_settings(
    request: Request,
    notice: str | None = None,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /calendar — trạng thái kết nối, chọn lịch, cập nhật và xem khoảng bận đã nhập."""
    configured = service.is_configured()
    connection = service.get_connection(db, user.id)
    calendars: list[CalendarInfo] = []
    calendar_list_error: str | None = None

    if connection is not None and connection.status == CalendarStatus.ACTIVE:
        if connection.can_select_calendars:
            try:
                calendars = service.list_calendars(db, user.id)
            except CalendarAuthExpiredError:
                db.commit()
                connection = service.get_connection(db, user.id)
            except (CalendarUnavailableError, CalendarNotConfiguredError):
                calendar_list_error = (
                    "Không tải được danh sách lịch từ Google lúc này; vẫn giữ lựa chọn hiện tại."
                )
        else:
            calendars = [CalendarInfo(id="primary", name="Lịch chính", primary=True)]

    preview = _preview_context(db, user.id)
    flash_messages: list[dict[str, str]] = []
    if notice and notice in _FLASH_BY_NOTICE:
        flash_messages.append(_FLASH_BY_NOTICE[notice])

    context: dict[str, object] = {
        "configured": configured,
        "connection": connection,
        "calendars": calendars,
        "calendar_list_error": calendar_list_error,
        "intervals": preview["intervals"],
        "is_expired": preview["is_expired"],
        "error_message": None,
        "flash_messages": flash_messages,
        "calendar_mode": get_app_settings(request).google_calendar_mode,
    }
    return templates.TemplateResponse(request, "calendar/settings.html", context)


@router.post("/calendar/connect", response_model=None)
def calendar_connect(
    request: Request,
    next: str = Form("/calendar"),
    user: CurrentUser = Depends(require_user),
) -> Response:
    """POST /calendar/connect — khởi tạo OAuth + PKCE (form POST thường, không dùng HTMX)."""
    if not service.is_configured():
        raise CalendarNotConfiguredError()
    settings = get_app_settings(request)
    auth_url, state, code_verifier = service.start_oauth(user.id)
    next_path = safe_next(next, "/calendar")
    cookie_value = oauth.encode_oauth_cookie(
        oauth.OAuthStatePayload(
            state=state, code_verifier=code_verifier, user_id=user.id, next_path=next_path
        ),
        settings.secret_key,
    )
    response = RedirectResponse(auth_url, status_code=303)
    response.set_cookie(
        key=oauth.OAUTH_COOKIE_NAME,
        value=cookie_value,
        max_age=oauth.OAUTH_COOKIE_MAX_AGE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return response


@router.get("/calendar/oauth/callback", response_model=None)
def calendar_oauth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """GET /calendar/oauth/callback — kiểm tra state, đổi token, lưu mã hóa và đồng bộ lần đầu."""
    settings = get_app_settings(request)
    payload = oauth.decode_oauth_cookie(
        request.cookies.get(oauth.OAUTH_COOKIE_NAME), settings.secret_key
    )
    if (
        payload is None
        or payload.user_id != user.id
        or not oauth.verify_state(state, payload.state)
    ):
        response = templates.TemplateResponse(
            request,
            "error.html",
            {
                "message_vi": "Phiên kết nối Google Calendar không hợp lệ hoặc đã hết hạn. Vui lòng thử lại.",
                "details": [],
                "request_id": request_id_of(request),
                "status": 422,
                "fragment": _is_htmx(request),
                "show_regulation_footer": False,
            },
            status_code=422,
        )
        return _clear_oauth_cookie(response)

    if error:
        return _clear_oauth_cookie(RedirectResponse("/calendar?notice=denied", status_code=303))

    if not code or not code.strip():
        return _clear_oauth_cookie(
            RedirectResponse("/calendar?notice=oauth_error", status_code=303)
        )

    started_at = timeutil.now()
    try:
        conn = service.finish_oauth(
            db, user.id, code, state or "", payload.state, payload.code_verifier
        )
        db.commit()
    except ValidationError as exc:
        db.rollback()
        notice = (
            "denied"
            if exc.details and exc.details.get("scope") == "missing_freebusy"
            else "oauth_error"
        )
        return _clear_oauth_cookie(RedirectResponse(f"/calendar?notice={notice}", status_code=303))
    except CalendarNotConfiguredError:
        db.rollback()
        return _clear_oauth_cookie(
            RedirectResponse("/calendar?notice=not_configured", status_code=303)
        )
    except (CalendarUnavailableError, CalendarAuthExpiredError):
        db.rollback()
        return _clear_oauth_cookie(
            RedirectResponse("/calendar?notice=oauth_error", status_code=303)
        )

    target = payload.next_path
    if target == "/calendar":
        if conn.status == CalendarStatus.EXPIRED:
            target = "/calendar?notice=expired"
        elif conn.last_synced_at is None or conn.last_synced_at < started_at:
            target = "/calendar?notice=connected_sync_failed"
        else:
            target = "/calendar?notice=connected"
    return _clear_oauth_cookie(RedirectResponse(target, status_code=303))


@router.post("/calendar/sync", response_model=None)
def calendar_sync(
    request: Request,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /calendar/sync — đồng bộ lại khoảng bận 60 ngày tới."""
    result = service.sync_busy_intervals(db, user.id)
    db.commit()
    if _is_htmx(request):
        if not result.ok and result.error_code == CalendarAuthExpiredError.CODE:
            return Response(status_code=200, headers={"HX-Redirect": "/calendar?notice=expired"})
        error_message = None if result.ok else "Không cập nhật được lịch Google lúc này."
        context = _preview_context(db, user.id, error_message=error_message)
        response = templates.TemplateResponse(request, "calendar/preview.html", context)
        if result.ok:
            response.headers["HX-Trigger"] = "calendarChanged"
        return response

    if result.ok:
        return RedirectResponse("/calendar?notice=synced", status_code=303)
    if result.error_code == CalendarAuthExpiredError.CODE:
        return RedirectResponse("/calendar?notice=expired", status_code=303)
    return RedirectResponse("/calendar?notice=unavailable", status_code=303)


@router.post("/calendar/calendars", response_model=None)
def calendar_select(
    calendar_ids: list[str] = Form([]),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /calendar/calendars — cập nhật danh sách lịch được chọn và đồng bộ lại."""
    try:
        service.select_calendars(db, user.id, calendar_ids)
        db.commit()
    except ValidationError:
        db.rollback()
        return RedirectResponse("/calendar?notice=invalid_calendars", status_code=303)
    except CalendarAuthExpiredError:
        db.commit()
        return RedirectResponse("/calendar?notice=expired", status_code=303)
    except CalendarUnavailableError:
        db.rollback()
        return RedirectResponse("/calendar?notice=unavailable", status_code=303)
    return RedirectResponse("/calendar?notice=calendars_saved", status_code=303)


@router.post("/calendar/disconnect", response_model=None)
def calendar_disconnect(
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /calendar/disconnect — thu hồi token (nếu được) và xóa toàn bộ dữ liệu lịch."""
    service.disconnect(db, user.id)
    db.commit()
    return RedirectResponse("/calendar?notice=disconnected", status_code=303)


@router.get("/partials/add-to-calendar/{participation_id}", response_class=HTMLResponse)
def add_to_calendar_partial(
    request: Request,
    participation_id: UUID,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /partials/add-to-calendar/{participation_id} — nút thêm vào Google Calendar & tải .ics."""
    participation = tracker_service.get_participation(db, user.id, participation_id)
    activity = catalog_service.get_activity(db, participation.activity.id, viewer_user_id=user.id)
    url = activity_url(activity.id)

    entries: list[dict[str, str | None]] = []
    if activity.sessions:
        selected = set(participation.selected_session_ids)
        chosen = (
            [s for s in activity.sessions if s.id in selected] if selected else activity.sessions
        )
        for idx, session in enumerate(chosen, start=1):
            label = session.label or f"Buổi {idx}"
            link = service.google_calendar_link(activity, session, url)
            entries.append(
                {
                    "label": label,
                    "link": link,
                    "ics_url": f"/activities/{activity.id}/calendar.ics?session_id={session.id}",
                }
            )
    else:
        link = service.google_calendar_link(activity, None, url)
        entries.append(
            {
                "label": activity.title,
                "link": link,
                "ics_url": f"/activities/{activity.id}/calendar.ics",
            }
        )

    has_any_link = any(entry["link"] is not None for entry in entries)
    return templates.TemplateResponse(
        request,
        "components/add_to_calendar.html",
        {
            "participation": participation,
            "activity": activity,
            "entries": entries,
            "has_any_link": has_any_link,
        },
    )


@router.get("/activities/{activity_id}/calendar.ics")
def download_activity_ics(
    activity_id: UUID,
    session_id: UUID | None = None,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """GET /activities/{activity_id}/calendar.ics — tải tệp .ics cho hoạt động hoặc một buổi."""
    activity = catalog_service.get_activity(db, activity_id, viewer_user_id=user.id)
    target_sessions = []
    if session_id is not None:
        matched = [s for s in activity.sessions if s.id == session_id]
        if not matched:
            raise NotFoundError("Không tìm thấy buổi hoạt động.")
        target_sessions = matched
        has_time = (
            links.resolve_event_times(
                matched[0].start_at, matched[0].start_has_time, matched[0].end_at
            )
            is not None
        )
    elif activity.sessions:
        target_sessions = list(activity.sessions)
        has_time = any(
            links.resolve_event_times(s.start_at, s.start_has_time, s.end_at) is not None
            for s in target_sessions
        )
    else:
        has_time = (
            links.resolve_event_times(activity.start_at, activity.start_has_time, activity.end_at)
            is not None
        )

    if not has_time:
        raise ValidationError("Chưa rõ thời gian nên chưa thể tạo tệp lịch.")

    payload = service.build_ics(activity, target_sessions, activity_url(activity.id))
    return Response(
        content=payload,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="activity-{activity.id}.ics"'},
    )
