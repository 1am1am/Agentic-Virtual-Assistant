"""/calendar month view, /calendar/settings, OAuth callback, modals, add-to-calendar partial, .ics download.

Owner: M7 | Layer: L2 | Status: implemented (T7.6, T7.7, Plan 5)
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO, ActivitySearchQuery, ActivitySummaryDTO, SessionDTO
from app.contracts.calendar import CalendarInfo
from app.contracts.common import CurrentUser, Interval
from app.contracts.drl import EvaluationDTO
from app.contracts.enums import (
    ActivityStatus,
    CalendarStatus,
    DRLBasis,
    IntervalKind,
    ParticipationStatus,
)
from app.contracts.recommendation import RecommendationFilters, RecommendationItem
from app.contracts.tracker import ParticipationDTO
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
from app.modules.calendar import links, month_view, oauth, reminder_rules, service
from app.modules.catalog import service as catalog_service
from app.modules.drl import service as drl_service
from app.modules.profile import service as profile_service
from app.modules.recommendation import service as recommendation_service
from app.modules.tracker import service as tracker_service
from app.web.filters import register_filters

logger = logging.getLogger(__name__)
router = APIRouter(tags=["calendar"])
register_filters(templates.env)

_PREVIEW_WINDOW = timedelta(days=60)
_CATALOG_LIMIT = 500
_SETTINGS_PATH = "/calendar/settings"
_TRACKED_STATUSES = [
    ParticipationStatus.INTERESTED,
    ParticipationStatus.PLANNED,
    ParticipationStatus.REGISTERED,
    ParticipationStatus.ATTENDED,
    ParticipationStatus.CONFIRMED,
]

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
        "text": "Tạm thời chưa thể kết nối Google Calendar. Bạn có thể nhập lịch học trong Hồ sơ.",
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
    "connect_first": {
        "level": "warning",
        "text": "Hãy kết nối Google Calendar trước khi bật tự đồng bộ.",
    },
    "event_sync_on": {
        "level": "success",
        "text": 'Đã bật tự đồng bộ. Các hoạt động bạn dự định/đã đăng ký sẽ xuất hiện trong lịch "CampusQuest" sau ít phút.',
    },
    "event_sync_denied": {
        "level": "warning",
        "text": "Bạn chưa cấp quyền tạo lịch CampusQuest nên chưa bật được tự đồng bộ.",
    },
    "event_sync_off": {"level": "info", "text": "Đã tắt tự đồng bộ."},
    "event_sync_off_delete_failed": {
        "level": "warning",
        "text": "Đã tắt tự đồng bộ nhưng chưa xóa được lịch CampusQuest. Bạn có thể xóa thủ công trong Google Calendar.",
    },
    "event_sync_retry": {"level": "info", "text": "Đang thử đồng bộ lại."},
    "event_sync_failed": {
        "level": "warning",
        "text": "Chưa bật được tự đồng bộ lúc này. Hãy thử lại sau.",
    },
    "invalid_calendars": {
        "level": "error",
        "text": "Hãy chọn ít nhất một lịch Google hợp lệ.",
    },
    "reminders_saved": {
        "level": "success",
        "text": "Đã lưu mốc nhắc. Các sự kiện sắp tới trong lịch CampusQuest sẽ được cập nhật trong ít phút.",
    },
    "reminders_saved_sync_off": {
        "level": "success",
        "text": "Đã lưu mốc nhắc. Mốc này sẽ dùng khi bạn bật tự đồng bộ.",
    },
    "reminders_reset": {"level": "info", "text": "Đã khôi phục mốc nhắc mặc định."},
}


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _is_grid_htmx(request: Request) -> bool:
    if not _is_htmx(request):
        return False
    target = request.headers.get("HX-Target")
    if target is None:
        return True
    return target.lstrip("#") == "calendar-grid-region"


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


def _load_layer_inputs(
    db: Session,
    user_id: UUID,
    *,
    active_layers: frozenset[str],
    date_from: date,
    date_to: date,
    busy_start_utc: datetime,
    busy_end_utc: datetime,
) -> tuple[
    list[ParticipationDTO],
    list[RecommendationItem],
    list[ActivitySummaryDTO],
    dict[UUID, ActivityDTO],
    dict[UUID, EvaluationDTO],
    bool,
    list[Interval],
    bool,
]:
    participations: list[ParticipationDTO] = []
    if "tracked" in active_layers:
        participations = tracker_service.list_participations(
            db, user_id, statuses=_TRACKED_STATUSES
        )

    recommendations: list[RecommendationItem] = []
    if "recommended" in active_layers:
        rec_list = recommendation_service.get_recommendations(
            db,
            user_id,
            RecommendationFilters(date_from=date_from, date_to=date_to, limit=50),
        )
        recommendations = rec_list.items

    busy_intervals: list[Interval] = []
    busy_warning = False
    if "busy" in active_layers:
        try:
            raw_busy = profile_service.get_busy_intervals(db, user_id, busy_start_utc, busy_end_utc)
        except (CalendarUnavailableError, CalendarAuthExpiredError):
            raw_busy, busy_warning = [], True
        busy_intervals = [i for i in raw_busy if i.kind != IntervalKind.ACTIVITY]

    catalog_activities: list[ActivitySummaryDTO] = []
    catalog_truncated = False
    if "all" in active_layers:
        catalog_page = catalog_service.search_activities(
            db,
            ActivitySearchQuery(
                date_from=date_from,
                date_to=date_to,
                include_past=True,
                page=1,
                page_size=_CATALOG_LIMIT,
            ),
        )
        catalog_activities = catalog_page.items
        catalog_truncated = catalog_page.total > _CATALOG_LIMIT

    all_activity_ids = list(
        dict.fromkeys(
            [
                *(p.activity.id for p in participations),
                *(r.activity.id for r in recommendations),
                *(a.id for a in catalog_activities),
            ]
        )
    )
    if all_activity_ids:
        activities_by_id = {a.id: a for a in catalog_service.get_activities(db, all_activity_ids)}
        evaluations_by_id = drl_service.get_current_evaluations(db, all_activity_ids)
    else:
        activities_by_id = {}
        evaluations_by_id = {}

    return (
        participations,
        recommendations,
        catalog_activities,
        activities_by_id,
        evaluations_by_id,
        catalog_truncated,
        busy_intervals,
        busy_warning,
    )


def _format_drl_points(evaluation: EvaluationDTO | None) -> str | None:
    if evaluation is None or not evaluation.options:
        return None
    known = [opt for opt in evaluation.options if opt.basis != DRLBasis.UNKNOWN]
    pool = known or evaluation.options
    best = pool[0]
    if best.points_min is None and best.points_max is None:
        return None
    if best.points_min is not None and best.points_max is not None:
        if best.points_min == best.points_max:
            return f"+{best.points_min:g} ĐRL"
        return f"+{best.points_min:g}–{best.points_max:g} ĐRL"
    val = best.points_min if best.points_min is not None else best.points_max
    return f"+{val:g} ĐRL" if val is not None else None


@router.get("/calendar", response_class=HTMLResponse)
def calendar_month(
    request: Request,
    month: str | None = None,
    layers: list[str] = Query(default=[]),
    layers_submitted: bool = False,
    notice: str | None = None,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """GET /calendar — lịch tháng kiểu Moodle với bộ lọc lớp và chi tiết HTMX."""
    # Old links such as /calendar?notice=connected now belong to the settings page.
    if notice is not None:
        return RedirectResponse(
            f"{_SETTINGS_PATH}?{urlencode({'notice': notice})}", status_code=303
        )
    today = timeutil.to_local(timeutil.now()).date()
    year, month_num = month_view.parse_month(month, today)
    active_layers = month_view.parse_layers(layers, submitted=layers_submitted)
    bounds = month_view.month_grid_bounds(year, month_num)

    (
        participations,
        recommendations,
        catalog_activities,
        activities_by_id,
        evaluations_by_id,
        catalog_truncated,
        busy_intervals,
        busy_warning,
    ) = _load_layer_inputs(
        db,
        user.id,
        active_layers=active_layers,
        date_from=bounds.grid_start,
        date_to=bounds.grid_end,
        busy_start_utc=bounds.range_start_utc,
        busy_end_utc=bounds.range_end_utc,
    )

    grid = month_view.build_month_grid(
        bounds=bounds,
        today=today,
        active_layers=active_layers,
        participations=participations,
        recommendations=recommendations,
        catalog_activities=catalog_activities,
        activities_by_id=activities_by_id,
        evaluations_by_id=evaluations_by_id,
        busy_intervals=busy_intervals,
    )

    canonical_url = month_view.build_calendar_url(bounds.current_month, active_layers)
    prev_url = month_view.build_calendar_url(bounds.prev_month, active_layers)
    next_url = month_view.build_calendar_url(bounds.next_month, active_layers)
    today_month = f"{today.year:04d}-{today.month:02d}"
    today_url = month_view.build_calendar_url(today_month, active_layers)

    is_grid_htmx = _is_grid_htmx(request)
    context: dict[str, object] = {
        "grid": grid,
        "bounds": bounds,
        "active_layers": active_layers,
        "layer_options": [
            (code, month_view.LAYER_LABELS_VI[code])
            for code in ("tracked", "recommended", "all", "busy")
        ],
        "weekday_headers": list(
            zip(month_view.WEEKDAY_SHORT_VI, month_view.WEEKDAY_FULL_VI, strict=True)
        ),
        "canonical_url": canonical_url,
        "prev_url": prev_url,
        "next_url": next_url,
        "today_url": today_url,
        "is_htmx": is_grid_htmx,
        "truncated_limit": _CATALOG_LIMIT if catalog_truncated else None,
        "busy_warning": busy_warning,
        "all_layer_label": month_view.LAYER_LABELS_VI["all"],
    }
    if is_grid_htmx:
        response = templates.TemplateResponse(request, "calendar/_grid.html", context)
        response.headers["HX-Push-Url"] = canonical_url
        return response

    context["calendar_configured"] = service.is_configured()
    context["connection"] = service.get_connection(db, user.id)
    return templates.TemplateResponse(request, "calendar/month.html", context)


@router.get("/calendar/modal/activity/{activity_id}", response_class=HTMLResponse)
def calendar_activity_modal(
    request: Request,
    activity_id: UUID,
    session_id: UUID | None = None,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /calendar/modal/activity/{activity_id} — nội dung hộp thoại chi tiết hoạt động."""
    activity = catalog_service.get_activity(db, activity_id, viewer_user_id=user.id)
    selected_session = None
    if session_id is not None:
        matched = [s for s in activity.sessions if s.id == session_id]
        if not matched:
            raise NotFoundError("Không tìm thấy buổi hoạt động.")
        selected_session = matched[0]

    participation = tracker_service.get_participation_for_activity(db, user.id, activity_id)
    if participation and tracker_service.is_removed_bookmark(participation):
        participation = None
    evaluation = drl_service.get_current_evaluations(db, [activity_id]).get(activity_id)
    selected_ids = (
        [selected_session.id]
        if selected_session is not None
        else (participation.selected_session_ids if participation else None)
    )
    is_publishable_schedule = (
        activity.status == ActivityStatus.PUBLISHED and not activity.schedule_postponed
    )
    if is_publishable_schedule:
        conflict = profile_service.check_conflict(
            db, user.id, activity, selected_session_ids=selected_ids
        )
        url = activity_url(activity.id)
        link_session = selected_session or (
            activity.sessions[0] if len(activity.sessions) == 1 else None
        )
        gcal_link = service.google_calendar_link(activity, link_session, url)

        if selected_session is not None:
            ics_url = f"/activities/{activity.id}/calendar.ics?session_id={selected_session.id}"
            has_ics = (
                links.resolve_event_times(
                    selected_session.start_at,
                    selected_session.start_has_time,
                    selected_session.end_at,
                )
                is not None
            )
        elif activity.sessions:
            ics_url = f"/activities/{activity.id}/calendar.ics"
            has_ics = any(
                links.resolve_event_times(s.start_at, s.start_has_time, s.end_at) is not None
                for s in activity.sessions
            )
        else:
            ics_url = f"/activities/{activity.id}/calendar.ics"
            has_ics = (
                links.resolve_event_times(
                    activity.start_at, activity.start_has_time, activity.end_at
                )
                is not None
            )
    else:
        conflict = None
        gcal_link = None
        ics_url = ""
        has_ics = False

    primary_category_code = month_view.primary_drl_category(evaluation)
    primary_category_name: str | None = None
    if evaluation is not None and primary_category_code is not None:
        primary_category_name = next(
            (
                opt.category_name
                for opt in evaluation.options
                if opt.category_code and opt.category_code.strip().upper() == primary_category_code
            ),
            None,
        )

    return templates.TemplateResponse(
        request,
        "calendar/_event_modal.html",
        {
            "activity": activity,
            "activity_id": activity.id,
            "selected_session": selected_session,
            "participation": participation,
            "status_labels": month_view.PARTICIPATION_STATUS_LABELS,
            "evaluation": evaluation,
            "primary_category_code": primary_category_code,
            "primary_category_name": primary_category_name,
            "drl_points_label": _format_drl_points(evaluation),
            "conflict": conflict,
            "gcal_link": gcal_link,
            "ics_url": ics_url,
            "has_ics": has_ics,
        },
    )


@router.get("/calendar/day/{day_iso}", response_class=HTMLResponse)
def calendar_day_list(
    request: Request,
    day_iso: str,
    layers: list[str] = Query(default=[]),
    layers_submitted: bool = False,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /calendar/day/{day_iso} — danh sách đầy đủ sự kiện và lịch bận trong một ngày."""
    day = month_view.parse_day_iso(day_iso)
    active_layers = month_view.parse_layers(layers, submitted=layers_submitted)
    day_start_utc, day_end_utc = month_view.day_utc_bounds(day)

    (
        participations,
        recommendations,
        catalog_activities,
        activities_by_id,
        evaluations_by_id,
        _,
        busy_intervals,
        busy_warning,
    ) = _load_layer_inputs(
        db,
        user.id,
        active_layers=active_layers,
        date_from=day,
        date_to=day,
        busy_start_utc=day_start_utc,
        busy_end_utc=day_end_utc,
    )

    pills = month_view.build_day_pills(
        day=day,
        active_layers=active_layers,
        participations=participations,
        recommendations=recommendations,
        catalog_activities=catalog_activities,
        activities_by_id=activities_by_id,
        evaluations_by_id=evaluations_by_id,
        busy_intervals=busy_intervals,
    )

    return templates.TemplateResponse(
        request,
        "calendar/_day_list.html",
        {
            "day": day,
            "day_iso": day.isoformat(),
            "pills": pills,
            "active_layers": active_layers,
            "busy_warning": busy_warning,
        },
    )


@router.get("/calendar/busy/{day_iso}", response_class=HTMLResponse)
def calendar_busy_modal(
    request: Request,
    day_iso: str,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /calendar/busy/{day_iso} — các khung giờ bận của chính người dùng trong một ngày."""
    day = month_view.parse_day_iso(day_iso)
    day_start_utc, day_end_utc = month_view.day_utc_bounds(day)
    busy_only = frozenset({"busy"})
    *_, busy_intervals, busy_warning = _load_layer_inputs(
        db,
        user.id,
        active_layers=busy_only,
        date_from=day,
        date_to=day,
        busy_start_utc=day_start_utc,
        busy_end_utc=day_end_utc,
    )
    pills = month_view.build_day_pills(
        day=day, active_layers=busy_only, busy_intervals=busy_intervals
    )
    ranges = pills[0].busy_ranges if pills else ()
    return templates.TemplateResponse(
        request,
        "calendar/_busy_modal.html",
        {"day": day, "ranges": ranges, "busy_warning": busy_warning},
    )


_RETURN_LABELS = {
    "/": "Trang chủ",
    "/profile": "Hồ sơ",
    "/recommendations": "Gợi ý",
    "/tracker": "Theo dõi",
    "/calendar": "Lịch tháng",
    "/activities": "Khám phá",
    "/onboarding": "Thiết lập hồ sơ",
    "/privacy": "Quyền riêng tư",
    "/terms": "Điều khoản sử dụng",
    "/assistant/today": "Lịch hôm nay",
    "/assistant/free-this-week": "Gợi ý trong tuần",
}


def _calendar_return_path(value: str | None) -> str:
    """Limit return URLs to internal pages that fit in the signed OAuth cookie."""
    if not value or len(value.encode()) > 1800:
        return _SETTINGS_PATH
    path = value.split("?", 1)[0].split("#", 1)[0]
    if path.startswith("/calendar/"):
        return _SETTINGS_PATH
    # These read-only pages also link to settings but are outside the login allowlist.
    if path in {"/privacy", "/terms", "/assistant/today", "/assistant/free-this-week"}:
        # Preserve the query and fragment only for an exact, known page.
        if any(ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in value):
            return _SETTINGS_PATH
        return value
    return safe_next(value, _SETTINGS_PATH)


def _settings_origin(request: Request) -> str:
    if "next" in request.query_params:
        return _calendar_return_path(request.query_params["next"])
    # A plain link opened in a new tab may not run the click handler.
    if request.method == "GET" and "notice" not in request.query_params:
        try:
            source = urlsplit(request.headers.get("referer", ""))
        except ValueError:
            return _SETTINGS_PATH
        if source.scheme == request.url.scheme and source.netloc == request.url.netloc:
            return _calendar_return_path(source.path + (f"?{source.query}" if source.query else ""))
    return _SETTINGS_PATH


def _settings_url(notice: str, origin: str = _SETTINGS_PATH) -> str:
    params = {"notice": notice}
    if origin != _SETTINGS_PATH:
        params["next"] = origin
    return f"{_SETTINGS_PATH}?{urlencode(params)}"


def _settings_redirect(request: Request, notice: str) -> RedirectResponse:
    return RedirectResponse(_settings_url(notice, _settings_origin(request)), status_code=303)


def _settings_response(
    request: Request,
    db: Session,
    user: CurrentUser,
    *,
    connection: object,
    calendars: list[CalendarInfo] | None = None,
    calendar_list_error: str | None = None,
    notice: str | None = None,
    reminder_rows: list[dict[str, str]] | None = None,
    reminder_errors: dict[int, str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Render /calendar/settings; also used to re-render the page when the reminder form fails."""
    preview = _preview_context(db, user.id)
    flash_messages: list[dict[str, str]] = []
    if notice and notice in _FLASH_BY_NOTICE:
        flash_messages.append(_FLASH_BY_NOTICE[notice])

    rules = service.get_reminder_rules(db, user.id)
    is_default = service.is_default_reminder_rules(db, user.id)
    same_day_from = (
        min(rule.at_time for rule in rules if rule.at_time is not None).strftime("%H:%M")
        if reminder_rules.all_same_day_fixed(rules)
        else None
    )
    origin = _settings_origin(request)
    back = "/calendar" if origin == _SETTINGS_PATH else origin
    context: dict[str, object] = {
        "calendar_next": origin,
        "calendar_back": back,
        "calendar_back_label": _RETURN_LABELS.get(urlsplit(back).path, ""),
        "calendar_query": "" if origin == _SETTINGS_PATH else "?" + urlencode({"next": origin}),
        "configured": service.is_configured(),
        "connection": connection,
        "calendars": calendars or [],
        "calendar_list_error": calendar_list_error,
        "intervals": preview["intervals"],
        "is_expired": preview["is_expired"],
        "error_message": None,
        "flash_messages": flash_messages,
        "calendar_mode": get_app_settings(request).google_calendar_mode,
        "event_sync": service.get_event_sync_status(db, user.id) if connection else None,
        "reminder_rules": [reminder_rules.describe_vi(rule) for rule in rules],
        "reminder_is_default": is_default,
        "reminder_same_day_from": same_day_from,
        "reminder_event_day_only": reminder_rules.all_within_event_day(rules) and not is_default,
        "reminder_rows": reminder_rows or reminder_rules.to_form_rows(rules),
        "reminder_errors": reminder_errors or {},
        "reminder_open": bool(reminder_errors),
        "reminder_units": reminder_rules.UNIT_LABELS_VI,
    }
    return templates.TemplateResponse(
        request, "calendar/settings.html", context, status_code=status_code
    )


@router.get("/calendar/settings", response_class=HTMLResponse)
def calendar_settings(
    request: Request,
    notice: str | None = None,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /calendar/settings — trạng thái kết nối, chọn lịch, cập nhật và xem khoảng bận đã nhập."""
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

    return _settings_response(
        request,
        db,
        user,
        connection=connection,
        calendars=calendars,
        calendar_list_error=calendar_list_error,
        notice=notice,
    )


def _oauth_redirect(
    request: Request,
    user_id: UUID,
    auth_url: str,
    state: str,
    verifier: str,
    next_path: str = _SETTINGS_PATH,
    purpose: str = "connect",
) -> Response:
    settings = get_app_settings(request)
    cookie_value = oauth.encode_oauth_cookie(
        oauth.OAuthStatePayload(
            state=state,
            code_verifier=verifier,
            user_id=user_id,
            next_path=next_path,
            purpose=purpose,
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


def _backfill_and_push(db: Session, background_tasks: BackgroundTasks, user_id: UUID) -> None:
    """Queue the student's current plan, then push it right after the response is sent."""
    tracker_service.resync_calendar_events(db, user_id)
    db.commit()
    background_tasks.add_task(service.push_pending_events, timeutil.now(), user_id=user_id)


@router.post("/calendar/connect", response_model=None)
def calendar_connect(
    request: Request,
    next: str = Form(_SETTINGS_PATH),
    user: CurrentUser = Depends(require_user),
) -> Response:
    """POST /calendar/connect — khởi tạo OAuth + PKCE (form POST thường, không dùng HTMX)."""
    if not service.is_configured():
        raise CalendarNotConfiguredError()
    auth_url, state, code_verifier = service.start_oauth(user.id)
    return _oauth_redirect(
        request, user.id, auth_url, state, code_verifier, next_path=_calendar_return_path(next)
    )


@router.get("/calendar/oauth/callback", response_model=None)
def calendar_oauth_callback(
    request: Request,
    background_tasks: BackgroundTasks,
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

    event_sync_flow = payload.purpose == "event_sync"
    origin = _calendar_return_path(payload.next_path)

    def settings_notice(notice: str) -> Response:
        return _clear_oauth_cookie(RedirectResponse(_settings_url(notice, origin), status_code=303))

    if error:
        notice = "event_sync_denied" if event_sync_flow else "denied"
        return settings_notice(notice)

    if not code or not code.strip():
        return settings_notice("oauth_error")

    started_at = timeutil.now()
    try:
        conn = service.finish_oauth(
            db,
            user.id,
            code,
            state or "",
            payload.state,
            payload.code_verifier,
            purpose=payload.purpose,
        )
        db.commit()
    except ValidationError as exc:
        db.rollback()
        scope = exc.details.get("scope") if exc.details else None
        if scope == "missing_events":
            notice = "event_sync_denied"
        elif scope == "missing_freebusy":
            notice = "denied"
        else:
            notice = "event_sync_failed" if event_sync_flow else "oauth_error"
        return settings_notice(notice)
    except CalendarNotConfiguredError:
        db.rollback()
        return settings_notice("not_configured")
    except (CalendarUnavailableError, CalendarAuthExpiredError):
        db.rollback()
        return settings_notice("oauth_error")

    if event_sync_flow:
        _backfill_and_push(db, background_tasks, user.id)
        return settings_notice("event_sync_on")
    if conn.status == CalendarStatus.EXPIRED:
        return settings_notice("expired")
    if conn.last_synced_at is None or conn.last_synced_at < started_at:
        return settings_notice("connected_sync_failed")
    if origin == _SETTINGS_PATH:
        return settings_notice("connected")
    return _clear_oauth_cookie(RedirectResponse(origin, status_code=303))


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
            return Response(
                status_code=200,
                headers={"HX-Redirect": _settings_url("expired", _settings_origin(request))},
            )
        error_message = None if result.ok else "Không cập nhật được lịch Google lúc này."
        context = _preview_context(db, user.id, error_message=error_message)
        response = templates.TemplateResponse(request, "calendar/preview.html", context)
        if result.ok:
            response.headers["HX-Trigger"] = "calendarChanged"
        return response

    if result.ok:
        return _settings_redirect(request, "synced")
    if result.error_code == CalendarAuthExpiredError.CODE:
        return _settings_redirect(request, "expired")
    return _settings_redirect(request, "unavailable")


@router.post("/calendar/calendars", response_model=None)
def calendar_select(
    request: Request,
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
        return _settings_redirect(request, "invalid_calendars")
    except CalendarAuthExpiredError:
        db.commit()
        return _settings_redirect(request, "expired")
    except CalendarUnavailableError:
        db.rollback()
        return _settings_redirect(request, "unavailable")
    return _settings_redirect(request, "calendars_saved")


@router.post("/calendar/disconnect", response_model=None)
def calendar_disconnect(
    request: Request,
    delete_calendar: str = Form("0"),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /calendar/disconnect — thu hồi token (nếu được) và xóa toàn bộ dữ liệu lịch."""
    service.disconnect(db, user.id, delete_calendar=delete_calendar == "1")
    db.commit()
    return _settings_redirect(request, "disconnected")


@router.post("/calendar/event-sync/enable", response_model=None)
def calendar_event_sync_enable(
    request: Request,
    background_tasks: BackgroundTasks,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /calendar/event-sync/enable — bật tự đồng bộ (xin thêm quyền nếu còn thiếu)."""
    if service.get_connection(db, user.id) is None:
        return _settings_redirect(request, "connect_first")
    if not service.has_event_sync_scope(db, user.id):
        if not service.is_configured():
            raise CalendarNotConfiguredError()
        auth_url, state, verifier = service.start_event_sync_oauth(user.id)
        return _oauth_redirect(
            request,
            user.id,
            auth_url,
            state,
            verifier,
            next_path=_settings_origin(request),
            purpose="event_sync",
        )
    try:
        service.enable_event_sync(db, user.id)
        db.commit()
    except CalendarAuthExpiredError:
        db.commit()
        return _settings_redirect(request, "expired")
    except ValidationError:
        db.rollback()
        return _settings_redirect(request, "event_sync_failed")
    _backfill_and_push(db, background_tasks, user.id)
    return _settings_redirect(request, "event_sync_on")


@router.post("/calendar/event-sync/disable", response_model=None)
def calendar_event_sync_disable(
    request: Request,
    delete_calendar: str = Form("0"),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /calendar/event-sync/disable — tắt tự đồng bộ, có thể xóa luôn lịch CampusQuest."""
    ok = service.disable_event_sync(db, user.id, delete_calendar=delete_calendar == "1")
    db.commit()
    notice = "event_sync_off" if ok else "event_sync_off_delete_failed"
    return _settings_redirect(request, notice)


@router.post("/calendar/event-sync/retry", response_model=None)
def calendar_event_sync_retry(
    request: Request,
    background_tasks: BackgroundTasks,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /calendar/event-sync/retry — làm các sự kiện đang chờ đến hạn ngay và thử đẩy lại."""
    service.retry_event_sync(db, user.id)
    db.commit()
    background_tasks.add_task(service.push_pending_events, timeutil.now(), user_id=user.id)
    return _settings_redirect(request, "event_sync_retry")


@router.post("/calendar/reminders", response_model=None)
def calendar_reminders_save(
    request: Request,
    background_tasks: BackgroundTasks,
    kind: list[str] = Form([]),
    amount: list[str] = Form([]),
    unit: list[str] = Form([]),
    days_before: list[str] = Form([]),
    at_time: list[str] = Form([]),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /calendar/reminders — lưu mốc nhắc riêng và cập nhật các sự kiện sắp tới."""
    connection = service.get_connection(db, user.id)
    if connection is None:
        return _settings_redirect(request, "connect_first")
    try:
        rules = reminder_rules.parse_form(kind, amount, unit, days_before, at_time)
    except reminder_rules.ReminderRuleError as exc:
        return _settings_response(
            request,
            db,
            user,
            connection=connection,
            reminder_rows=reminder_rules.form_rows_from_input(
                kind, amount, unit, days_before, at_time
            ),
            reminder_errors=exc.field_errors,
            status_code=400,
        )
    return _store_reminders(request, db, background_tasks, user.id, rules, "reminders_saved")


@router.post("/calendar/reminders/reset", response_model=None)
def calendar_reminders_reset(
    request: Request,
    background_tasks: BackgroundTasks,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /calendar/reminders/reset — quay về 4 mốc nhắc mặc định."""
    if service.get_connection(db, user.id) is None:
        return _settings_redirect(request, "connect_first")
    return _store_reminders(request, db, background_tasks, user.id, None, "reminders_reset")


def _store_reminders(
    request: Request,
    db: Session,
    background_tasks: BackgroundTasks,
    user_id: UUID,
    rules: tuple[reminder_rules.ReminderRule, ...] | None,
    notice: str,
) -> Response:
    service.set_reminder_rules(db, user_id, rules)
    db.commit()
    if service.is_event_sync_active(db, user_id):
        _backfill_and_push(db, background_tasks, user_id)
    elif notice == "reminders_saved":
        notice = "reminders_saved_sync_off"
    return _settings_redirect(request, notice)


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

    cancelled = activity.status == ActivityStatus.CANCELLED
    exportable = links.can_export_to_calendar(activity)
    sync_label = service.get_activity_sync_label(db, user.id, activity.id)
    selected = set(participation.selected_session_ids)
    chosen: list[SessionDTO | None] = (
        []
        if not exportable
        else [session for session in activity.sessions if not selected or session.id in selected]
        if activity.sessions
        else [None]
    )
    entries: list[dict[str, str | None]] = []
    ics_path = f"/activities/{activity.id}/calendar.ics"
    for idx, session in enumerate(chosen, start=1):
        link = service.google_calendar_link(activity, session, url)
        entries.append(
            {
                "label": (session.label or f"Buổi {idx}") if session else activity.title,
                "link": link,
                "day_link": links.google_calendar_day_link(activity, session, url),
                "ics_url": f"{ics_path}?session_id={session.id}" if session else ics_path,
            }
        )

    has_any_link = any(entry["link"] or entry["day_link"] for entry in entries)
    if not cancelled and not has_any_link:
        # No date to put on a calendar: a leftover link must not read as "synced".
        sync_label = "none"

    fallbacks = (
        service.reminder_fallbacks(db, user.id, activity, participation.selected_session_ids)
        if not cancelled and sync_label in ("synced", "pending")
        else []
    )
    reminder_fallback = next((f for f in fallbacks if not f.all_day), None) or (
        fallbacks[0] if fallbacks else None
    )
    fallback_keys = {f.session_key for f in fallbacks}
    fallback_sessions: list[str] = []
    if activity.sessions and fallbacks and len(fallbacks) < len(chosen):
        fallback_sessions = [
            entry["label"] or ""
            for session, entry in zip(chosen, entries, strict=True)
            if session is not None and str(session.id) in fallback_keys
        ]
    return templates.TemplateResponse(
        request,
        "components/add_to_calendar.html",
        {
            "participation": participation,
            "activity": activity,
            "entries": entries,
            "has_any_link": has_any_link,
            "cancelled": cancelled,
            "sync_label": sync_label,
            "reminder_fallback": reminder_fallback,
            "reminder_fallback_sessions": fallback_sessions,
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
    if not links.can_export_to_calendar(activity):
        raise ValidationError(
            "Hoạt động đã hủy, tạm hoãn hoặc chưa công bố nên không thể tải tệp lịch."
        )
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
