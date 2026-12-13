"""/onboarding, /profile, busy slots, /partials/conflict/{activity_id}.

Owner: M8 | Layer: L4 | Status: implemented
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Route rules (IO §14): parse the form into a contract DTO, call services, render. No business
rules here. Form errors → 422 with the same form and per-field messages. HTMX success → a
fragment (+ HX-Trigger), plain success → 303 redirect. Every route requires `require_user`.
"""

import logging
from datetime import date, datetime, time
from pathlib import Path
from uuid import UUID

import yaml
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.contracts.common import CurrentUser
from app.contracts.enums import ActivityFormat, ActivityTag, BusySlotKind
from app.contracts.profile import BusySlotCreate, ProfileDTO, ProfileUpdate
from app.core import timeutil
from app.core.deps import get_db, require_user
from app.core.errors import ValidationError
from app.core.templating import templates
from app.core.timeutil import LOCAL_TZ
from app.core.urls import safe_next
from app.modules.profile import (
    cohorts,
    integrations,
    onboarding,
    pages,
    schedule,
    service,
    timetable,
)
from app.web.filters import register_filters, tag_label, weekday_label

logger = logging.getLogger(__name__)
router = APIRouter()

# M1's shared environment (autoescape + csrf_token/csrf_field_name in every context). The filters
# are registered here because app/web/filters.py (T1.7) is not wired by main.py yet; idempotent.
register_filters(templates.env)
_VOCAB = Path(__file__).resolve().parents[3] / "data" / "vocab"

FORMAT_LABELS = [
    (ActivityFormat.OFFLINE.value, "Trực tiếp"),
    (ActivityFormat.ONLINE.value, "Trực tuyến"),
    (ActivityFormat.HYBRID.value, "Kết hợp"),
]
WEEKDAYS = [(n, weekday_label(n)) for n in range(7)]


def _names(vocab: str) -> dict[str, str]:
    path = _VOCAB / f"{vocab}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return {code: str(entry.get("name", code)) for code, entry in (data or {}).items()}


FACULTIES = _names("faculties")
CAMPUSES = _names("campuses")
TAG_LABELS = [(t.value, tag_label(t.value)) for t in ActivityTag]


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _render(
    request: Request,
    name: str,
    context: dict[str, object],
    *,
    status: int = 200,
    trigger: str | None = None,
) -> HTMLResponse:
    response = templates.TemplateResponse(request, name, context, status_code=status)
    if trigger:
        response.headers["HX-Trigger"] = trigger
    return response


def _redirect(request: Request, url: str, *, trigger: str | None = None) -> Response:
    if _is_htmx(request):
        response = Response(status_code=204, headers={"HX-Redirect": url})
    else:
        response = RedirectResponse(url, status_code=303)
    if trigger:
        response.headers["HX-Trigger"] = trigger
    return response


def _profile_update(
    faculty_code: str,
    cohort: str,
    campuses: list[str],
    formats: list[str],
    tags: list[str],
    term_id: str | None,
) -> ProfileUpdate:
    """Form → ProfileUpdate (every field explicitly set: the form shows all of them).

    The intake comes from a list (K19 to the newest intake); anything else is refused, and an
    older spelling such as "2024" or "K2024" is saved as its list entry "K24".
    """
    chosen_cohort = None
    if cohort.strip():
        chosen_cohort = cohorts.as_option(cohort, _today())
        if chosen_cohort is None:
            options = cohorts.cohort_options(_today())
            raise ValidationError(
                "Dữ liệu chưa hợp lệ.",
                details={"cohort": f"Chọn khóa trong danh sách ({options[0]}–{options[-1]})."},
            )
    try:
        return ProfileUpdate(
            faculty_code=faculty_code or None,
            cohort=chosen_cohort,
            preferred_campus_codes=campuses,
            preferred_formats=[ActivityFormat(f) for f in formats if f in ActivityFormat],
            interest_tags=[ActivityTag(t) for t in tags if t in ActivityTag],
            **(
                {"current_term_id": UUID(term_id) if term_id else None}
                if term_id is not None
                else {}
            ),
        )
    except ValueError as exc:
        raise ValidationError(
            "Dữ liệu chưa hợp lệ.", details={"current_term_id": "Học kỳ không hợp lệ."}
        ) from exc


def _today() -> date:
    """Today in Vietnam time (the intake list grows on 1 September)."""
    return timeutil.to_local(timeutil.now()).date()


def _profile_context(db: Session, profile: ProfileDTO) -> dict[str, object]:
    today = _today()
    return {
        "profile": profile,
        "cohort_options": cohorts.cohort_options(today),
        # A saved "2024" or "K2024" preselects K24; an older or unreadable value selects nothing.
        "saved_cohort": cohorts.as_option(profile.cohort, today),
        "faculties": FACULTIES,
        "campuses": CAMPUSES,
        "formats": FORMAT_LABELS,
        "tags": TAG_LABELS,
        "errors": {},
    }


def _submitted_profile(
    faculty_code: str,
    cohort: str,
    campuses: list[str],
    formats: list[str],
    tags: list[str],
    term_id: str | None,
) -> dict[str, object]:
    """What the student typed, so a 422 re-renders it instead of the saved profile."""
    return {
        "faculty_code": faculty_code or "",
        "cohort": cohort or "",
        "preferred_campus_codes": list(campuses or []),
        "preferred_formats": list(formats or []),
        "interest_tags": list(tags or []),
        "current_term_id": term_id or "",
    }


def _schedule_context(db: Session, user: CurrentUser) -> dict[str, object]:
    term = service.resolve_term(db, user.id)
    return {
        "term": term,
        "slots": service.list_busy_slots(db, user.id, term.id),
        "weekdays": WEEKDAYS,
        "intervals": pages.preview_busy_week(db, user.id),
        "google_connected": integrations.google_connected(db, user.id),
        "calendar_configured": integrations.calendar_configured(),
        "errors": {},
        "message": None,
        "error": False,
    }


# --- onboarding --------------------------------------------------------------------------------


@router.get("/onboarding", response_class=HTMLResponse)
def onboarding_page(
    request: Request,
    step: int = 1,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /onboarding?step=N — trang của bước N (1..3)."""
    step = onboarding.clamp_step(step)
    context: dict[str, object] = {"steps": onboarding.STEPS, "step": step}
    if step == 1:
        context |= _profile_context(db, service.get_profile(db, user.id))
    elif step == 3:
        context |= _schedule_context(db, user)
        context["next_path"] = "/onboarding?step=3"
    return _render(request, f"onboarding/step{step}.html", context)


@router.post("/onboarding/{step}", response_model=None)
def onboarding_submit(
    request: Request,
    step: int,
    action: str = Form("next"),
    faculty_code: str = Form(""),
    cohort: str = Form(""),
    preferred_campus_codes: list[str] = Form([]),
    preferred_formats: list[str] = Form([]),
    interest_tags: list[str] = Form([]),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /onboarding/{step} — lưu bước (hoặc bỏ qua) rồi sang bước sau."""
    step = onboarding.clamp_step(step)
    trigger = None
    if step == 1 and action != "skip":
        try:
            update = _profile_update(
                faculty_code, cohort, preferred_campus_codes, preferred_formats, interest_tags, None
            )
            service.update_profile(db, user.id, update)
        except ValidationError as exc:
            db.rollback()
            context = {"steps": onboarding.STEPS, "step": 1}
            context |= _profile_context(db, service.get_profile(db, user.id))
            context["errors"] = exc.details or {}
            context["submitted"] = _submitted_profile(
                faculty_code, cohort, preferred_campus_codes, preferred_formats, interest_tags, None
            )
            return _render(request, "onboarding/step1.html", context, status=422)
        trigger = "profileSaved"
    following = onboarding.next_step(step)
    if following is None:
        service.complete_onboarding(db, user.id)
        return _redirect(request, "/", trigger=trigger)
    return _redirect(request, f"/onboarding?step={following}", trigger=trigger)


# --- profile -----------------------------------------------------------------------------------


@router.get("/profile", response_class=HTMLResponse)
def profile_page(
    request: Request,
    saved: bool = False,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /profile — hồ sơ, lịch bận, xem trước 7 ngày, dán thời khóa biểu (P1)."""
    context = _profile_context(db, service.get_profile(db, user.id))
    context |= _schedule_context(db, user)
    context |= {
        "terms": pages.list_terms(db),
        "saved": saved,
        "next_path": "/profile",
        "privacy_warning": timetable.privacy_warning(),
        "developing": timetable.developing_message(),
        "ai_enabled": timetable.feature_enabled(),
    }
    return _render(request, "profile/profile.html", context)


@router.post("/profile", response_model=None)
def profile_submit(
    request: Request,
    faculty_code: str = Form(""),
    cohort: str = Form(""),
    preferred_campus_codes: list[str] = Form([]),
    preferred_formats: list[str] = Form([]),
    interest_tags: list[str] = Form([]),
    current_term_id: str = Form(""),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /profile — lưu hồ sơ (422 + lỗi theo ô nếu sai)."""
    try:
        update = _profile_update(
            faculty_code,
            cohort,
            preferred_campus_codes,
            preferred_formats,
            interest_tags,
            current_term_id,
        )
        service.update_profile(db, user.id, update)
    except ValidationError as exc:
        db.rollback()
        context = _profile_context(db, service.get_profile(db, user.id))
        context |= _schedule_context(db, user)
        context |= {
            "terms": pages.list_terms(db),
            "errors": exc.details or {},
            "submitted": _submitted_profile(
                faculty_code,
                cohort,
                preferred_campus_codes,
                preferred_formats,
                interest_tags,
                current_term_id,
            ),
            "next_path": "/profile",
            "privacy_warning": timetable.privacy_warning(),
            "developing": timetable.developing_message(),
            "ai_enabled": timetable.feature_enabled(),
        }
        return _render(request, "profile/profile.html", context, status=422)
    return _redirect(request, "/profile?saved=true", trigger="profileSaved")


def _parse_slot(
    kind: str,
    weekday: str,
    start_time: str,
    end_time: str,
    start_at: str,
    end_at: str,
    label: str,
) -> BusySlotCreate:
    """Form → BusySlotCreate. Local wall-clock input; one-off datetimes become aware (VN time)."""
    if kind not in {BusySlotKind.WEEKLY.value, BusySlotKind.ONE_OFF.value}:
        raise schedule.invalid_kind_error()  # bug #15: do not fall through to "one-off"
    try:
        if kind == BusySlotKind.WEEKLY:
            return BusySlotCreate(
                kind=BusySlotKind.WEEKLY,
                weekday=int(weekday) if weekday != "" else None,
                start_time=time.fromisoformat(start_time) if start_time else None,
                end_time=time.fromisoformat(end_time) if end_time else None,
                label=label or None,
            )
        return BusySlotCreate(
            kind=BusySlotKind.ONE_OFF,
            start_at=datetime.fromisoformat(start_at).replace(tzinfo=LOCAL_TZ)
            if start_at
            else None,
            end_at=datetime.fromisoformat(end_at).replace(tzinfo=LOCAL_TZ) if end_at else None,
            label=label or None,
        )
    except ValueError as exc:
        raise ValidationError(
            "Thời gian chưa đúng định dạng.", details={"start_time": "Thời gian không hợp lệ."}
        ) from exc


def _slots_fragment(
    request: Request,
    db: Session,
    user: CurrentUser,
    next_path: str,
    *,
    errors: dict[str, str] | None = None,
    message: str | None = None,
    slot_draft: dict[str, str] | None = None,
    saved_notice: str | None = None,
    status: int = 200,
    trigger: str | None = None,
) -> HTMLResponse:
    term = service.resolve_term(db, user.id)
    context = {
        "slots": service.list_busy_slots(db, user.id, term.id),
        "weekdays": WEEKDAYS,
        "errors": errors or {},
        "message": message,
        "slot_draft": slot_draft or {},
        "saved_notice": saved_notice,
        "privacy_warning": timetable.privacy_warning(),
        "developing": timetable.developing_message(),
        "ai_enabled": timetable.feature_enabled(),
        "next_path": next_path,
    }
    return _render(request, "profile/busy_slots.html", context, status=status, trigger=trigger)


@router.post("/profile/busy-slots", response_model=None)
def add_busy_slot(
    request: Request,
    kind: str = Form("weekly"),
    weekday: str = Form(""),
    start_time: str = Form(""),
    end_time: str = Form(""),
    start_at: str = Form(""),
    end_at: str = Form(""),
    label: str = Form(""),
    next: str = Form("/profile"),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /profile/busy-slots — thêm lịch bận (HTMX: trả lại bảng lịch + busySlotsChanged)."""
    next_path = safe_next(next, "/profile")
    try:
        slot = _parse_slot(kind, weekday, start_time, end_time, start_at, end_at, label)
        term = service.resolve_term(db, user.id)
        service.add_busy_slot(db, user.id, term.id, slot)
    except ValidationError as exc:
        db.rollback()
        return _slots_fragment(
            request,
            db,
            user,
            next_path,
            errors=exc.details,
            message=exc.message_vi,
            slot_draft={
                "kind": kind,
                "weekday": weekday,
                "start_time": start_time,
                "end_time": end_time,
                "start_at": start_at,
                "end_at": end_at,
                "label": label,
            },
            status=422,
        )
    if _is_htmx(request):
        return _slots_fragment(request, db, user, next_path, trigger="busySlotsChanged")
    return _redirect(request, next_path)


@router.post("/profile/busy-slots/{slot_id}/delete", response_model=None)
def delete_busy_slot(
    request: Request,
    slot_id: UUID,
    next: str = Form("/profile"),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /profile/busy-slots/{id}/delete — xóa lịch bận của chính user (khác → 404)."""
    next_path = safe_next(next, "/profile")
    service.delete_busy_slot(db, user.id, slot_id)
    if _is_htmx(request):
        return _slots_fragment(request, db, user, next_path, trigger="busySlotsChanged")
    return _redirect(request, next_path)


# --- P1 timetable ------------------------------------------------------------------------------


def _timetable(
    request: Request,
    *,
    slots: list[BusySlotCreate] | None = None,
    message: str | None = None,
    status: int = 200,
    trigger: str | None = None,
) -> HTMLResponse:
    context: dict[str, object] = {
        "slots": slots,
        "message": message,
        "privacy_warning": timetable.privacy_warning(),
        "developing": timetable.developing_message(),
        "ai_enabled": timetable.feature_enabled(),
    }
    return _render(request, "profile/timetable.html", context, status=status, trigger=trigger)


@router.post("/profile/timetable/parse", response_class=HTMLResponse)
def timetable_parse(
    request: Request,
    text: str = Form(""),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """POST /profile/timetable/parse (P1) — nhận diện thời khóa biểu; text KHÔNG được lưu."""
    try:
        slots = service.parse_timetable_text(db, user.id, text)
    except ValidationError as exc:
        return _timetable(request, message=exc.message_vi, status=422)
    return _timetable(request, slots=slots)


@router.post("/profile/timetable/confirm", response_model=None)
def timetable_confirm(
    request: Request,
    include: list[int] = Form([]),
    weekday: list[int] = Form([]),
    start_time: list[str] = Form([]),
    end_time: list[str] = Form([]),
    label: list[str] = Form([]),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /profile/timetable/confirm (P1) — lưu các dòng user đã chọn (source=timetable_import)."""
    try:
        slots = [
            BusySlotCreate(
                kind=BusySlotKind.WEEKLY,
                weekday=weekday[i],
                start_time=time.fromisoformat(start_time[i]),
                end_time=time.fromisoformat(end_time[i]),
                label=(label[i] if i < len(label) else "") or None,
            )
            for i in sorted(set(include))
            if 0 <= i < min(len(weekday), len(start_time), len(end_time))
        ]
        term = service.resolve_term(db, user.id)
        count = timetable.save_imported_slots(db, user.id, term.id, slots)
    except (ValidationError, ValueError) as exc:
        db.rollback()
        message = exc.message_vi if isinstance(exc, ValidationError) else "Dữ liệu chưa hợp lệ."
        return _timetable(request, message=message, status=422)
    if not _is_htmx(request):
        return _redirect(request, "/profile")
    # Refresh saved rows together with the paste form, without a full page reload.
    response = _slots_fragment(
        request,
        db,
        user,
        "/profile",
        saved_notice=f"Đã lưu {count} buổi học vào lịch bận.",
        trigger="busySlotsChanged",
    )
    response.headers["HX-Retarget"] = "#busy-slots"
    return response


# --- partials ----------------------------------------------------------------------------------


@router.get("/partials/conflict/{activity_id}", response_class=HTMLResponse)
def conflict_partial(
    request: Request,
    activity_id: UUID,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /partials/conflict/{activity_id} — huy hiệu trùng lịch (lỗi → "Không tải được phần này")."""
    context: dict[str, object] = {"activity_id": activity_id, "conflict": None, "error": False}
    try:
        activity = integrations.get_activity(db, activity_id, viewer_user_id=user.id)
        context["conflict"] = service.check_conflict(db, user.id, activity)
    except Exception:  # IO-63: a failing partial renders its own error state
        logger.exception("conflict partial failed")
        context["error"] = True
    return _render(request, "profile/conflict_partial.html", context)


@router.get("/partials/busy-preview", response_class=HTMLResponse)
def busy_preview_partial(
    request: Request,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /partials/busy-preview — lịch bận 7 ngày tới (onboarding bước 3, /profile)."""
    context: dict[str, object] = {"intervals": [], "google_connected": False, "error": False}
    try:
        context["intervals"] = pages.preview_busy_week(db, user.id)
        context["google_connected"] = integrations.google_connected(db, user.id)
    except Exception:  # IO-63
        logger.exception("busy preview partial failed")
        context["error"] = True
    return _render(request, "profile/busy_preview.html", context)
