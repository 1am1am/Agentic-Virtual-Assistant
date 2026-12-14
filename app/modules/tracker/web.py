"""/tracker, transitions, evidence, /partials/track-button/{activity_id}.

Owner: M8 | Layer: L5 | Status: implemented
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Every POST returns `HX-Trigger: participationChanged` on success (IO §14.2) so the track button,
M7's add-to-calendar and "Dành cho bạn" partials reload themselves.
"""

import logging
from datetime import UTC, datetime
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO
from app.contracts.common import CurrentUser
from app.contracts.drl import OfficialPoints, ScoreEntryDTO
from app.contracts.enums import (
    ActivityStatus,
    EvidenceKind,
    ParticipantRole,
    ParticipationStatus,
    ScoreSource,
)
from app.contracts.tracker import ParticipationDTO, TransitionRequest
from app.core import timeutil
from app.core.deps import get_db, require_user
from app.core.errors import AppError, InvalidTransitionError, NotFoundError, ValidationError
from app.core.templating import templates
from app.models.tracker import Participation
from app.modules.calendar import service as calendar_service
from app.modules.drl import service as drl_service
from app.modules.tracker import evidence, integrations, service, state_machine, timing
from app.modules.tracker.review import PlanReview
from app.web.filters import register_filters

logger = logging.getLogger(__name__)
router = APIRouter()

# M1's shared environment (CSRF token in every context); filters registered idempotently.
register_filters(templates.env)

STATUS_LABELS = {s.value: label for s, label in state_machine.STATUS_LABELS_VI.items()}
# Tracker-specific static status labels (kept separate from shared STATUS_LABELS_VI).
TRACKER_STATUS_LABELS: dict[str, str] = {
    ParticipationStatus.INTERESTED.value: "Đã lưu",
    ParticipationStatus.PLANNED.value: "Đã lên kế hoạch",
    ParticipationStatus.REGISTERED.value: "Đã đăng ký",
    ParticipationStatus.ATTENDED.value: "Đã tham gia",
    ParticipationStatus.CONFIRMED.value: "Đã ghi điểm",
    ParticipationStatus.NOT_AWARDED.value: "Không được cộng điểm",
    ParticipationStatus.MISSED.value: "Vắng mặt",
    ParticipationStatus.WITHDRAWN.value: "Đã bỏ theo dõi",
}
_TRACKER_PAGE_SIZE = 12
_TRACKER_MAX_PAGE = 500
_VALID_TABS = frozenset({"all", "upcoming", "action_needed", "history", "saved", "attended"})
_MAX_DT = datetime(9999, 12, 31, tzinfo=UTC)
ROLE_LABELS = {
    ParticipantRole.PARTICIPANT.value: "Người tham gia",
    ParticipantRole.VOLUNTEER.value: "Tình nguyện viên",
    ParticipantRole.ORGANIZER.value: "Ban tổ chức",
    ParticipantRole.COMPETITOR.value: "Thí sinh",
    ParticipantRole.OTHER.value: "Khác",
}
# Display groups of /tracker, in order.
GROUPS = [
    ParticipationStatus.PLANNED,
    ParticipationStatus.REGISTERED,
    ParticipationStatus.INTERESTED,
    ParticipationStatus.ATTENDED,
    ParticipationStatus.CONFIRMED,
    ParticipationStatus.NOT_AWARDED,
    ParticipationStatus.MISSED,
    ParticipationStatus.WITHDRAWN,
]
TRIGGER = "participationChanged"


def _add_to_calendar_ready() -> bool:
    # TODO: Future update - M7 add-to-calendar partial (/partials/add-to-calendar/{pid}): shown
    # automatically once calendar.google_calendar_link exists (M08 §6: hidden while late).
    return callable(getattr(calendar_service, "google_calendar_link", None))


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _safe_external_url(url: str | None) -> str | None:
    if not url:
        return None
    cleaned = url.strip()
    parts = urlsplit(cleaned)
    if parts.scheme in ("http", "https") and parts.netloc:
        return cleaned
    return None


def _render(
    request: Request,
    name: str,
    context: dict[str, object],
    *,
    status: int = 200,
    trigger: str | None = None,
    replace_url: str | None = None,
) -> HTMLResponse:
    context.setdefault("status_labels", STATUS_LABELS)
    context.setdefault("tracker_status_labels", TRACKER_STATUS_LABELS)
    context.setdefault("role_labels", ROLE_LABELS)
    context.setdefault("show_add_to_calendar", _add_to_calendar_ready())
    context.setdefault("safe_public_url", _safe_external_url)
    context.setdefault("now_utc", timeutil.now())
    response = templates.TemplateResponse(request, name, context, status_code=status)
    if trigger:
        response.headers["HX-Trigger"] = trigger
    if replace_url:
        response.headers["HX-Replace-Url"] = replace_url
    return response


def _normalize_tab(raw_tab: str | None) -> str:
    if raw_tab == "active":
        return "upcoming"
    return raw_tab if raw_tab in _VALID_TABS else "all"


def _tracker_url(tab: str, page: int, anchor: str = "") -> str:
    norm_tab = _normalize_tab(tab)
    params: dict[str, str] = {}
    if norm_tab != "all":
        params["tab"] = norm_tab
    if page > 1:
        params["page"] = str(page)
    base = f"/tracker?{urlencode(params)}" if params else "/tracker"
    return f"{base}{anchor}"


def _effective_start(p: ParticipationDTO, activity: ActivityDTO | None) -> datetime | None:
    if activity is not None:
        return timing.attendance_start(activity, p.selected_session_ids)
    if p.activity.schedule_postponed or p.activity.start_at is None:
        return None
    return timing.as_utc(p.activity.start_at)


def _slot_is_ended(
    start_at: datetime | None,
    end_at: datetime | None,
    start_has_time: bool,
    now_utc: datetime,
) -> bool:
    """Return True when a single activity or session slot has ended for display filtering.

    - Known end_at: ended once end_at <= now_utc.
    - Missing end_at & date-only (start_has_time=False, stored at 00:00 Asia/Ho_Chi_Minh):
      remains active through the end of that local calendar day.
    - Missing end_at & timed (start_has_time=True): ended once start_at + 2h <= now_utc.
    """
    now_u = timing.as_utc(now_utc)
    if end_at is not None:
        return timing.as_utc(end_at) <= now_u
    if start_at is None:
        return False
    start_u = timing.as_utc(start_at)
    if not start_has_time:
        return timeutil.to_local(start_u).date() < timeutil.to_local(now_u).date()
    return (start_u + timing.DEFAULT_SESSION_DURATION) <= now_u


def _is_participation_ended(
    p: ParticipationDTO,
    activity: ActivityDTO | None,
    now_utc: datetime,
) -> bool:
    """Return True when all relevant sessions (or the activity) have a known end_at <= now_utc."""
    if activity is not None and activity.sessions:
        chosen = timing.chosen_sessions(activity, p.selected_session_ids)
        if any(s.end_at is None for s in chosen):
            return False
        return max(timing.as_utc(s.end_at) for s in chosen if s.end_at is not None) <= now_utc
    end_at = activity.end_at if activity is not None else p.activity.end_at
    return end_at is not None and timing.as_utc(end_at) <= now_utc


def _is_display_ended(
    p: ParticipationDTO,
    activity: ActivityDTO | None,
    now_utc: datetime,
) -> bool:
    """Return True when all relevant sessions (or the activity) have ended for display filtering.

    Multi-session activities inspect each relevant session via timing.chosen_sessions:
    if any relevant session is still ongoing or in the future, the activity is not ended.
    Postponed activities are never considered ended.
    """
    if getattr(p.activity, "schedule_postponed", False):
        return False
    if activity is not None and activity.sessions:
        chosen = timing.chosen_sessions(activity, p.selected_session_ids)
        if not chosen:
            return False
        return all(_slot_is_ended(s.start_at, s.end_at, s.start_has_time, now_utc) for s in chosen)
    start_at = activity.start_at if activity is not None else p.activity.start_at
    end_at = activity.end_at if activity is not None else p.activity.end_at
    start_has_time = activity.start_has_time if activity is not None else p.activity.start_has_time
    return _slot_is_ended(start_at, end_at, start_has_time, now_utc)


def _sort_start_at(
    p: ParticipationDTO,
    activity: ActivityDTO | None,
    now_utc: datetime,
    fallback_start: datetime | None,
) -> datetime | None:
    """Sort key for multi-session activities: earliest remaining relevant session if any."""
    if p.activity.schedule_postponed or activity is None or not activity.sessions:
        return fallback_start
    chosen = timing.chosen_sessions(activity, p.selected_session_ids)
    remaining = [
        timing.as_utc(s.start_at)
        for s in chosen
        if s.start_at is not None
        and not _slot_is_ended(s.start_at, s.end_at, s.start_has_time, now_utc)
    ]
    if remaining:
        return min(remaining)
    return fallback_start


def _display_schedule(
    p: ParticipationDTO,
    activity: ActivityDTO | None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Return effective display schedule matching selected sessions or next relevant session."""
    if activity is not None and activity.sessions:
        selected_ids = set(p.selected_session_ids)
        if selected_ids:
            chosen = [s for s in activity.sessions if s.id in selected_ids]
            if chosen:
                first = min(
                    (s for s in chosen if s.start_at is not None),
                    key=lambda s: timing.as_utc(s.start_at),
                    default=chosen[0],
                )
                last_end = max(
                    (s.end_at for s in chosen if s.end_at is not None),
                    key=timing.as_utc,
                    default=first.end_at,
                )
                labels = [s.label for s in chosen if s.label]
                return {
                    "start_at": first.start_at,
                    "end_at": last_end if len(chosen) == 1 else None,
                    "has_time": first.start_has_time,
                    "session_note": ", ".join(labels) if labels else f"{len(chosen)} buổi đã chọn",
                    "next_session_label": None,
                    "is_next_session": False,
                    "is_general_multi": False,
                }
        if now_utc is not None and not getattr(p.activity, "schedule_postponed", False):
            chosen = timing.chosen_sessions(activity, p.selected_session_ids)
            remaining = [
                s
                for s in chosen
                if s.start_at is not None
                and not _slot_is_ended(s.start_at, s.end_at, s.start_has_time, now_utc)
            ]
            if remaining:
                nxt = min(remaining, key=lambda s: timing.as_utc(s.start_at))
                return {
                    "start_at": nxt.start_at,
                    "end_at": nxt.end_at,
                    "has_time": nxt.start_has_time,
                    "session_note": None,
                    "next_session_label": nxt.label,
                    "is_next_session": True,
                    "is_general_multi": True,
                }
        return {
            "start_at": activity.start_at,
            "end_at": activity.end_at,
            "has_time": activity.start_has_time,
            "session_note": None,
            "next_session_label": None,
            "is_next_session": False,
            "is_general_multi": True,
        }
    return {
        "start_at": activity.start_at if activity is not None else p.activity.start_at,
        "end_at": activity.end_at if activity is not None else p.activity.end_at,
        "has_time": activity.start_has_time if activity is not None else p.activity.start_has_time,
        "session_note": None,
        "next_session_label": None,
        "is_next_session": False,
        "is_general_multi": False,
    }


def _tracker_entry_flags(
    p: ParticipationDTO,
    activity: ActivityDTO | None,
    now_utc: datetime,
) -> dict[str, object]:
    is_cancelled = p.activity.status == ActivityStatus.CANCELLED
    is_postponed = bool(p.activity.schedule_postponed)
    is_ended = not is_cancelled and not is_postponed and _is_display_ended(p, activity, now_utc)
    start_at = _effective_start(p, activity)
    sort_start = _sort_start_at(p, activity, now_utc, start_at)
    has_started = (
        not is_cancelled and not is_postponed and start_at is not None and start_at <= now_utc
    )
    active_upcoming = (
        p.status
        in (
            ParticipationStatus.INTERESTED,
            ParticipationStatus.PLANNED,
            ParticipationStatus.REGISTERED,
        )
        and not is_cancelled
        and not is_postponed
        and not is_ended
    )
    needs_checkin = (
        p.status in (ParticipationStatus.PLANNED, ParticipationStatus.REGISTERED)
        and not is_cancelled
        and not is_postponed
        and (is_ended or has_started)
    )
    needs_drl = p.status == ParticipationStatus.ATTENDED
    in_history = p.status in (
        ParticipationStatus.ATTENDED,
        ParticipationStatus.CONFIRMED,
        ParticipationStatus.NOT_AWARDED,
        ParticipationStatus.MISSED,
        ParticipationStatus.WITHDRAWN,
    ) or (
        is_ended
        and p.status
        in (
            ParticipationStatus.INTERESTED,
            ParticipationStatus.PLANNED,
            ParticipationStatus.REGISTERED,
        )
    )
    return {
        "is_cancelled": is_cancelled,
        "is_postponed": is_postponed,
        "is_ended": is_ended,
        "start_at": sort_start,
        "has_started": has_started,
        "upcoming": active_upcoming,
        "needs_checkin": needs_checkin,
        "needs_drl": needs_drl,
        "action_needed": needs_checkin or needs_drl,
        "history": in_history,
        "saved": p.status == ParticipationStatus.INTERESTED,
        "attended": p.status
        in (
            ParticipationStatus.ATTENDED,
            ParticipationStatus.CONFIRMED,
            ParticipationStatus.NOT_AWARDED,
        ),
    }


def _tracker_workspace_context(
    db: Session,
    user: CurrentUser,
    *,
    tab: str = "all",
    page: int = 1,
    error_pid: UUID | None = None,
    error_msg: str | None = None,
    notice_msg: str | None = None,
) -> dict[str, object]:
    """Build filtered, stably sorted, paginated Tracker workspace context (12 rows/page, no N+1)."""
    active_tab = _normalize_tab(tab)
    safe_req_page = max(1, min(page, _TRACKER_MAX_PAGE))
    now_utc = timeutil.now()

    items = [
        p for p in service.list_participations(db, user.id) if not service.is_removed_bookmark(p)
    ]
    activities = {a.id: a for a in integrations.get_activities(db, [p.activity.id for p in items])}
    visible_ids = set(activities)

    # Hidden count stays independent of active tab and page (#66 privacy preserved).
    own_activity_ids = db.scalars(
        select(Participation.activity_id).where(
            Participation.user_id == user.id,
            Participation.status != ParticipationStatus.WITHDRAWN.value,
        )
    ).all()
    hidden_count = sum(1 for aid in own_activity_ids if aid not in visible_ids)

    annotated = [
        (
            p,
            activities.get(p.activity.id),
            _tracker_entry_flags(p, activities.get(p.activity.id), now_utc),
        )
        for p in items
    ]

    counts = {
        "all": len(annotated),
        "upcoming": sum(1 for _, _, f in annotated if f["upcoming"]),
        "action_needed": sum(1 for _, _, f in annotated if f["action_needed"]),
        "history": sum(1 for _, _, f in annotated if f["history"]),
        "saved": sum(1 for _, _, f in annotated if f["saved"]),
        "attended": sum(1 for _, _, f in annotated if f["attended"]),
    }

    if active_tab == "all":
        filtered = list(annotated)
        filtered.sort(
            key=lambda row: (
                0
                if row[2]["upcoming"]
                else (1 if row[2]["action_needed"] else (2 if row[2]["is_postponed"] else 3)),
                row[2]["start_at"] if row[2]["start_at"] is not None else _MAX_DT,
                str(row[0].activity.id),
                str(row[0].id),
            )
        )
    elif active_tab == "upcoming":
        filtered = [row for row in annotated if row[2]["upcoming"]]
        filtered.sort(
            key=lambda row: (
                row[2]["start_at"] if row[2]["start_at"] is not None else _MAX_DT,
                str(row[0].activity.id),
                str(row[0].id),
            )
        )
    elif active_tab == "action_needed":
        filtered = [row for row in annotated if row[2]["action_needed"]]
        filtered.sort(
            key=lambda row: (
                0 if row[2]["needs_checkin"] else 1,
                -(row[2]["start_at"].timestamp()) if row[2]["start_at"] is not None else 0.0,
                str(row[0].activity.id),
                str(row[0].id),
            )
        )
    elif active_tab == "history":
        filtered = [row for row in annotated if row[2]["history"]]
        filtered.sort(
            key=lambda row: (
                -(row[2]["start_at"].timestamp()) if row[2]["start_at"] is not None else 0.0,
                str(row[0].activity.id),
                str(row[0].id),
            )
        )
    elif active_tab == "saved":
        filtered = [row for row in annotated if row[2]["saved"]]
        filtered.sort(
            key=lambda row: (
                row[2]["start_at"] if row[2]["start_at"] is not None else _MAX_DT,
                str(row[0].activity.id),
                str(row[0].id),
            )
        )
    else:  # attended
        filtered = [row for row in annotated if row[2]["attended"]]
        filtered.sort(
            key=lambda row: (
                -(row[2]["start_at"].timestamp()) if row[2]["start_at"] is not None else 0.0,
                str(row[0].activity.id),
                str(row[0].id),
            )
        )

    total_filtered = len(filtered)
    total_pages = max(1, (total_filtered + _TRACKER_PAGE_SIZE - 1) // _TRACKER_PAGE_SIZE)
    current_page = min(safe_req_page, total_pages)
    start_idx = (current_page - 1) * _TRACKER_PAGE_SIZE
    page_rows = filtered[start_idx : start_idx + _TRACKER_PAGE_SIZE]
    page_items = [row[0] for row in page_rows]
    ended_ids = {row[0].id for row in page_rows if row[2]["is_ended"]}
    started_ids = {row[0].id for row in page_rows if row[2]["has_started"]}
    display_schedules = {row[0].id: _display_schedule(row[0], row[1], now_utc) for row in page_rows}

    return {
        "items": page_items,
        "activities": activities,
        "display_schedules": display_schedules,
        "ended_ids": ended_ids,
        "started_ids": started_ids,
        "counts": counts,
        "active_tab": active_tab,
        "page": current_page,
        "total_pages": total_pages,
        "total_filtered": total_filtered,
        "total_all": counts["all"],
        "hidden_count": hidden_count,
        "sync_enabled": calendar_service.is_event_sync_active(db, user.id),
        "tracker_back_url": _tracker_url(active_tab, current_page),
        "now_utc": now_utc,
        "error_pid": error_pid,
        "error_msg": error_msg,
        "notice_msg": notice_msg,
    }


def _official_scores_for_participation(
    db: Session, user_id: UUID, p: ParticipationDTO
) -> list[ScoreEntryDTO]:
    if p.status not in (ParticipationStatus.CONFIRMED, ParticipationStatus.NOT_AWARDED):
        return []
    term_id = db.scalar(
        select(Participation.term_id).where(
            Participation.id == p.id, Participation.user_id == user_id
        )
    )
    if term_id is None:
        return []
    entries = drl_service.list_score_entries(db, user_id, term_id)
    return [
        e
        for e in entries
        if e.participation_id == p.id and e.source_type == ScoreSource.OFFICIAL and not e.superseded
    ]


def _item(
    request: Request,
    db: Session,
    user: CurrentUser,
    p: ParticipationDTO,
    *,
    error: str | None = None,
    error_section: str = "general",
    status: int = 200,
    trigger: str | None = None,
    template: str = "tracker/item.html",
    tab: str = "all",
    page: int = 1,
    drl_rows: list[tuple[str, str]] | None = None,
    evidence_mode: str = "manual",
    evidence_kind: str = "note",
    evidence_text: str = "",
    submitted_session_ids: list[UUID] | None = None,
    submitted_role: str | None = None,
) -> HTMLResponse:
    try:
        activity = integrations.get_activity(db, p.activity.id, viewer_user_id=user.id)
    except AppError:
        activity = None
    now_utc = timeutil.now()
    flags = _tracker_entry_flags(p, activity, now_utc)
    norm_tab = _normalize_tab(tab)
    safe_page = max(1, min(page, _TRACKER_MAX_PAGE))
    padded_drl = list(drl_rows or [])
    while len(padded_drl) < 3:
        padded_drl.append(("", ""))
    context: dict[str, object] = {
        "p": p,
        "inline_card": request.headers.get("HX-Target") == f"tracker-options-{p.id}",
        "sync_enabled": calendar_service.is_event_sync_active(db, user.id),
        "activity": activity,
        "display_schedule": _display_schedule(p, activity, now_utc),
        "is_ended": bool(flags["is_ended"]),
        "has_started": bool(flags["has_started"]),
        "active_tab": norm_tab,
        "page": safe_page,
        "tracker_back_url": _tracker_url(norm_tab, safe_page),
        "back_query": urlencode({"back": _tracker_url(norm_tab, safe_page)}),
        "now_utc": now_utc,
        "error": error,
        "error_section": error_section,
        "drl_rows": padded_drl[:3],
        "evidence_mode": evidence_mode,
        "evidence_kind": evidence_kind,
        "evidence_text": evidence_text,
        "submitted_session_ids": submitted_session_ids,
        "submitted_role": submitted_role,
        "official_scores": _official_scores_for_participation(db, user.id, p),
        "evidence_items": evidence.list_evidence(db, user.id, p.id),
        "upload_enabled": evidence.upload_enabled(),
    }
    return _render(request, template, context, status=status, trigger=trigger)


@router.get("/tracker", response_model=None)
def tracker_page(
    request: Request,
    tab: str = Query(default="all"),
    page: int = Query(default=1, ge=1, le=_TRACKER_MAX_PAGE),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """GET /tracker — lưới hoạt động có lọc, sắp xếp và phân trang 12 thẻ/trang."""
    context = _tracker_workspace_context(db, user, tab=tab, page=page)
    actual_tab = str(context["active_tab"])
    actual_page = int(context["page"])
    canonical_url = _tracker_url(actual_tab, actual_page)
    was_adjusted = actual_page != page or actual_tab != tab
    if _is_htmx(request) and request.headers.get("HX-Target") == "tracker-workspace":
        return _render(
            request,
            "tracker/_workspace.html",
            context,
            replace_url=canonical_url if was_adjusted else None,
        )
    if was_adjusted:
        return RedirectResponse(canonical_url, status_code=302)
    return _render(request, "tracker/list.html", context)


@router.get("/tracker/{participation_id}/panel", response_class=HTMLResponse)
def tracker_panel(
    request: Request,
    participation_id: UUID,
    tab: str = Query(default="all"),
    page: int = Query(default=1, ge=1, le=_TRACKER_MAX_PAGE),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /tracker/{pid}/panel — bảng chi tiết HTMX hoặc trang HTML đầy đủ khi tắt JS."""
    p = service.get_participation(db, user.id, participation_id)
    tpl = "tracker/_panel.html" if _is_htmx(request) else "tracker/panel_page.html"
    return _item(
        request,
        db,
        user,
        p,
        template=tpl,
        tab=tab,
        page=page,
    )


def _render_review(
    request: Request,
    db: Session,
    user: CurrentUser,
    plan: PlanReview,
    error: str | None = None,
) -> HTMLResponse:
    status = 409 if error else 200
    end = max(
        (slot.end_at or slot.start_at for slot in plan.selected if slot.start_at),
        default=plan.activity.end_at or plan.activity.start_at,
    )
    response = _render(
        request,
        "tracker/review.html",
        {
            "user": user,
            "plan": plan,
            "error": error,
            "google_current": end is not None
            and calendar_service.busy_snapshot_covers(
                calendar_service.get_connection(db, user.id),
                timeutil.now(),
                end,
            ),
        },
        status=status,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("/tracker/review/{activity_id}", response_class=HTMLResponse)
def review_plan(
    request: Request,
    activity_id: UUID,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    return _render_review(request, db, user, service._review_plan(db, user.id, activity_id))


@router.post("/tracker/review/{activity_id}", response_model=None)
def confirm_review_session(
    request: Request,
    background_tasks: BackgroundTasks,
    activity_id: UUID,
    session_id: UUID = Form(...),
    version: str = Form(..., min_length=64, max_length=64),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    try:
        service._change_review_session(db, user.id, activity_id, session_id, version)
    except InvalidTransitionError as exc:
        db.rollback()
        return _render_review(
            request,
            db,
            user,
            service._review_plan(db, user.id, activity_id),
            exc.message_vi,
        )
    _push_calendar_soon(background_tasks, user.id)
    return RedirectResponse(f"/tracker/review/{activity_id}", status_code=303)


@router.post("/tracker/track/{activity_id}", response_model=None)
def track(
    request: Request,
    background_tasks: BackgroundTasks,
    activity_id: UUID,
    variant: str | None = Query(default=None),
    remove: bool = Form(default=False),
    expected_status: ParticipationStatus = Form(default=ParticipationStatus.INTERESTED),
    tab: str = Form(default="all"),
    page: int = Form(default=1),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db, scope="function"),
) -> Response:
    """POST /tracker/track/{activity_id} — theo dõi (idempotent); HTMX trả lại nút hoặc danh sách Tracker."""
    is_tracker_list = _is_htmx(request) and variant == "tracker_list"
    template = (
        "components/bookmark_button.html"
        if _is_htmx(request) and variant == "bookmark"
        else "components/track_button.html"
    )
    try:
        if remove:
            service.remove_bookmark(db, user.id, activity_id, expected_status=expected_status)
            participation = None
        else:
            participation = service.track(db, user.id, activity_id)
    except (InvalidTransitionError, NotFoundError, ValidationError) as exc:
        db.rollback()
        if not _is_htmx(request) and not isinstance(exc, ValidationError):
            raise
        if is_tracker_list:
            current_p = service.get_participation_for_activity(db, user.id, activity_id)
            ctx = _tracker_workspace_context(
                db,
                user,
                tab=tab,
                page=page,
                error_pid=current_p.id if current_p else None,
                error_msg=exc.message_vi,
            )
            return _render(request, "tracker/_workspace.html", ctx, status=exc.status)
        context = {
            "activity_id": activity_id,
            "participation": None,
            "error": exc.message_vi,
        }
        return _render(request, template, context, status=exc.status)
    _push_calendar_soon(background_tasks, user.id)
    if not _is_htmx(request):
        ctx_r = _tracker_workspace_context(db, user, tab=tab, page=page)
        return RedirectResponse(
            _tracker_url(str(ctx_r["active_tab"]), int(ctx_r["page"])), status_code=303
        )
    if is_tracker_list:
        ctx = _tracker_workspace_context(
            db,
            user,
            tab=tab,
            page=page,
            notice_msg="Đã bỏ lưu khỏi Theo dõi."
            if participation is None
            else "Đã thêm vào Theo dõi.",
        )
        return _render(
            request,
            "tracker/_workspace.html",
            ctx,
            trigger=TRIGGER,
            replace_url=_tracker_url(str(ctx["active_tab"]), int(ctx["page"])),
        )
    context = {
        "activity_id": activity_id,
        "participation": participation,
        "error": None,
        "just_tracked": participation is not None,
        "just_removed": participation is None,
    }
    return _render(request, template, context, trigger=TRIGGER)


def _push_calendar_soon(background_tasks: BackgroundTasks, user_id: UUID) -> None:
    """Push this user's queued calendar events after the response (and the commit) went out."""
    background_tasks.add_task(calendar_service.push_pending_events, timeutil.now(), user_id=user_id)


def _official_points(categories: list[str], points: list[str]) -> list[OfficialPoints] | None:
    result: list[OfficialPoints] = []
    for code, value in zip(categories, points, strict=False):
        code, value = code.strip(), value.strip()
        if not code and not value:
            continue
        try:
            result.append(OfficialPoints(category_code=code, points=round(float(value), 2)))
        except ValueError as exc:
            raise ValidationError(
                "Điểm chính thức chưa hợp lệ.",
                details={"official_points": "Nhập mã tiêu chí và số điểm."},
            ) from exc
    return result or None


@router.post("/tracker/{participation_id}/transition", response_model=None)
def transition(
    request: Request,
    background_tasks: BackgroundTasks,
    participation_id: UUID,
    variant: str | None = Query(default=None),
    to_status: str = Form(...),
    session_ids: list[UUID] = Form([]),
    sessions_submitted: bool = Form(False),
    role: str = Form(""),
    note: str | None = Form(None),
    official_category: list[str] = Form([]),
    official_points: list[str] = Form([]),
    tab: str = Form(default="all"),
    page: int = Form(default=1),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /tracker/{pid}/transition — chuyển trạng thái (409/422 hiển thị lỗi tại chỗ)."""
    raw_drl_rows = list(zip(official_category, official_points, strict=False))
    try:
        if to_status not in ParticipationStatus:
            raise ValidationError(
                "Trạng thái không hợp lệ.", details={"to_status": "Không hợp lệ."}
            )
        target_status = ParticipationStatus(to_status)
        fields: dict[str, object] = {
            "to_status": target_status,
            # Ignore stale DRL inputs when user explicitly chooses NOT_AWARDED.
            "official_points": None
            if target_status == ParticipationStatus.NOT_AWARDED
            else _official_points(official_category, official_points),
        }
        # Only overwrite selected_session_ids when the session form was explicitly submitted
        # (or a caller sent non-empty session_ids); quick status buttons preserve DB selection.
        if sessions_submitted or session_ids:
            fields["selected_session_ids"] = session_ids
        if role in ParticipantRole:
            fields["role"] = ParticipantRole(role)
        if note is not None:
            fields["note"] = note
        participation = service.transition(
            db, user.id, participation_id, TransitionRequest.model_validate(fields)
        )
    except AppError as exc:  # ValidationError (422) / InvalidTransitionError (409)
        if exc.status == 404:
            raise
        db.rollback()
        current = service.get_participation(db, user.id, participation_id)
        err_section = (
            "drl"
            if to_status
            in (ParticipationStatus.CONFIRMED.value, ParticipationStatus.NOT_AWARDED.value)
            else ("options" if (sessions_submitted or session_ids or role) else "general")
        )
        if not _is_htmx(request):
            return _item(
                request,
                db,
                user,
                current,
                error=exc.message_vi,
                error_section=err_section,
                status=exc.status,
                template="tracker/panel_page.html",
                tab=tab,
                page=page,
                drl_rows=raw_drl_rows,
                submitted_session_ids=session_ids if sessions_submitted else None,
                submitted_role=role or None,
            )
        if variant == "workspace":
            ctx = _tracker_workspace_context(
                db,
                user,
                tab=tab,
                page=page,
                error_pid=participation_id,
                error_msg=exc.message_vi,
            )
            return _render(request, "tracker/_workspace.html", ctx, status=exc.status)
        return _item(
            request,
            db,
            user,
            current,
            error=exc.message_vi,
            error_section=err_section,
            status=exc.status,
            template="tracker/_panel.html" if variant == "panel" else "tracker/item.html",
            tab=tab,
            page=page,
            drl_rows=raw_drl_rows,
            submitted_session_ids=session_ids if sessions_submitted else None,
            submitted_role=role or None,
        )
    _push_calendar_soon(background_tasks, user.id)
    if not _is_htmx(request):
        if variant == "panel":
            return RedirectResponse(
                f"/tracker/{participation_id}/panel?tab={_normalize_tab(tab)}&page={max(1, page)}",
                status_code=303,
            )
        ctx_r = _tracker_workspace_context(db, user, tab=tab, page=page)
        return RedirectResponse(
            _tracker_url(str(ctx_r["active_tab"]), int(ctx_r["page"]), f"#p-{participation_id}"),
            status_code=303,
        )
    # Inline forms keep validation errors inside the card. A successful change
    # can move the card to a different filter/page, so refresh the full gallery.
    inline = (
        variant == "panel"
        and request.headers.get("HX-Target") == f"tracker-options-{participation_id}"
    )
    if variant == "workspace" or inline:
        ctx = _tracker_workspace_context(
            db,
            user,
            tab=tab,
            page=page,
            notice_msg="Đã rút khỏi kế hoạch. Hoạt động vẫn nằm trong mục Đã lưu."
            if participation.status == ParticipationStatus.INTERESTED
            else f"Đã cập nhật: {TRACKER_STATUS_LABELS[participation.status.value]}.",
        )
        response = _render(
            request,
            "tracker/_workspace.html",
            ctx,
            trigger=TRIGGER,
            replace_url=_tracker_url(str(ctx["active_tab"]), int(ctx["page"])),
        )
        if inline:
            response.headers["HX-Retarget"] = "#tracker-workspace"
            response.headers["HX-Reswap"] = "outerHTML"
        return response
    return _item(
        request,
        db,
        user,
        participation,
        trigger=TRIGGER,
        template="tracker/_panel.html" if variant == "panel" else "tracker/item.html",
        tab=tab,
        page=page,
    )


@router.post("/tracker/{participation_id}/evidence", response_model=None)
def add_evidence(
    request: Request,
    participation_id: UUID,
    variant: str | None = Query(default=None),
    kind: str = Form("note"),
    text: str = Form(""),
    tab: str = Form(default="all"),
    page: int = Form(default=1),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /tracker/{pid}/evidence — lưu ghi chú/đường dẫn; "file" (P1) → báo đang phát triển."""
    error = None
    status = 200
    try:
        if kind == EvidenceKind.FILE:
            raise ValidationError(
                "Hãy dùng ô tải tệp bên dưới."
                if evidence.upload_enabled()
                else evidence.UPLOAD_DEVELOPING_VI
            )
        if kind not in (EvidenceKind.NOTE, EvidenceKind.LINK):
            raise ValidationError("Loại minh chứng không hợp lệ.")
        service.add_evidence_note(db, user.id, participation_id, EvidenceKind(kind), text)
    except ValidationError as exc:
        db.rollback()
        error, status = exc.message_vi, 422
    current = service.get_participation(db, user.id, participation_id)
    if not _is_htmx(request):
        if error:
            return _item(
                request,
                db,
                user,
                current,
                error=error,
                error_section="evidence",
                status=status,
                template="tracker/panel_page.html",
                tab=tab,
                page=page,
                evidence_kind=kind,
                evidence_text=text,
            )
        return RedirectResponse(
            f"/tracker/{participation_id}/panel?tab={_normalize_tab(tab)}&page={max(1, page)}",
            status_code=303,
        )
    return _item(
        request,
        db,
        user,
        current,
        error=error,
        error_section="evidence" if error else "general",
        status=status,
        trigger=None if error else TRIGGER,
        template="tracker/_panel.html",
        tab=tab,
        page=page,
        evidence_kind=kind if error else "note",
        evidence_text=text if error else "",
    )


@router.post("/tracker/{participation_id}/evidence/file", response_model=None)
async def add_evidence_file(
    request: Request,
    participation_id: UUID,
    variant: str | None = Query(default=None),
    file: UploadFile = File(...),
    tab: str = Form(default="all"),
    page: int = Form(default=1),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /tracker/{pid}/evidence/file — tải tệp minh chứng (P1, sau cờ); đọc tối đa 5 MB + 1."""
    error = None
    status = 200
    data = await file.read(evidence.EVIDENCE_MAX_BYTES + 1)
    try:
        service.add_evidence_file(db, user.id, participation_id, data)
    except ValidationError as exc:
        db.rollback()
        error, status = exc.message_vi, 422
    current = service.get_participation(db, user.id, participation_id)
    if not _is_htmx(request):
        if error:
            return _item(
                request,
                db,
                user,
                current,
                error=error,
                error_section="evidence",
                status=status,
                template="tracker/panel_page.html",
                tab=tab,
                page=page,
                evidence_mode="file",
            )
        if variant == "panel":
            return RedirectResponse(
                f"/tracker/{participation_id}/panel?tab={_normalize_tab(tab)}&page={max(1, page)}",
                status_code=303,
            )
        return RedirectResponse(_tracker_url(tab, page, f"#p-{participation_id}"), status_code=303)
    return _item(
        request,
        db,
        user,
        current,
        error=error,
        error_section="evidence" if error else "general",
        status=status,
        trigger=None if error else TRIGGER,
        template="tracker/_panel.html",
        tab=tab,
        page=page,
        evidence_mode="file" if error else "manual",
    )


@router.get("/tracker/evidence/{evidence_id}/file", response_model=None)
def download_evidence_file(
    evidence_id: UUID,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """GET /tracker/evidence/{id}/file — tải tệp minh chứng; chỉ chủ sở hữu, còn lại 404."""
    path, mime = evidence.open_file(db, user.id, evidence_id)
    suffix = path.suffix
    return FileResponse(
        path,
        media_type=mime,
        headers={
            "Content-Disposition": f'attachment; filename="minh-chung{suffix}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/partials/track-button/{activity_id}", response_class=HTMLResponse)
def track_button_partial(
    request: Request,
    activity_id: UUID,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /partials/track-button/{activity_id} — nút "Theo dõi" hoặc trạng thái hiện tại."""
    context: dict[str, object] = {"activity_id": activity_id, "participation": None, "error": None}
    try:
        item = service.get_participation_for_activity(db, user.id, activity_id)
        if item and not service.is_removed_bookmark(item):
            context["participation"] = item
    except Exception:  # IO-63: a failing partial renders its own error state
        logger.exception("track button partial failed")
        context["error"] = "Không tải được phần này."
    return _render(request, "components/track_button.html", context)
