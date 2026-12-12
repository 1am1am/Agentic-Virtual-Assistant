"""/tracker, transitions, evidence, /partials/track-button/{activity_id}.

Owner: M8 | Layer: L5 | Status: implemented
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Every POST returns `HX-Trigger: participationChanged` on success (IO §14.2) so the track button,
M7's add-to-calendar and "Dành cho bạn" partials reload themselves.
"""

import logging
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.contracts.common import CurrentUser
from app.contracts.drl import OfficialPoints
from app.contracts.enums import EvidenceKind, ParticipantRole, ParticipationStatus
from app.contracts.tracker import ParticipationDTO, TransitionRequest
from app.core import timeutil
from app.core.deps import get_db, require_user
from app.core.errors import AppError, InvalidTransitionError, NotFoundError, ValidationError
from app.core.templating import templates
from app.modules.calendar import service as calendar_service
from app.modules.tracker import evidence, integrations, service, state_machine
from app.modules.tracker.review import PlanReview
from app.web.filters import register_filters

logger = logging.getLogger(__name__)
router = APIRouter()

# M1's shared environment (CSRF token in every context); filters registered idempotently.
register_filters(templates.env)

STATUS_LABELS = {s.value: label for s, label in state_machine.STATUS_LABELS_VI.items()}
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


def _render(
    request: Request,
    name: str,
    context: dict[str, object],
    *,
    status: int = 200,
    trigger: str | None = None,
) -> HTMLResponse:
    context.setdefault("status_labels", STATUS_LABELS)
    context.setdefault("role_labels", ROLE_LABELS)
    context.setdefault("show_add_to_calendar", _add_to_calendar_ready())
    response = templates.TemplateResponse(request, name, context, status_code=status)
    if trigger:
        response.headers["HX-Trigger"] = trigger
    return response


def _item(
    request: Request,
    db: Session,
    user: CurrentUser,
    p: ParticipationDTO,
    *,
    error: str | None = None,
    status: int = 200,
    trigger: str | None = None,
) -> HTMLResponse:
    try:
        activity = integrations.get_activity(db, p.activity.id, viewer_user_id=user.id)
    except AppError:
        activity = None
    context: dict[str, object] = {
        "p": p,
        "details_open": True,
        "sync_enabled": calendar_service.is_event_sync_active(db, user.id),
        "activity": activity,
        "error": error,
        "evidence_items": evidence.list_evidence(db, user.id, p.id),
        "upload_enabled": evidence.upload_enabled(),
    }
    return _render(request, "tracker/item.html", context, status=status, trigger=trigger)


@router.get("/tracker", response_class=HTMLResponse)
def tracker_page(
    request: Request,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /tracker — hoạt động đang theo dõi, nhóm theo trạng thái, chỉ hiện thao tác hợp lệ."""
    items = [
        p for p in service.list_participations(db, user.id) if not service.is_removed_bookmark(p)
    ]
    activities = {a.id: a for a in integrations.get_activities(db, [p.activity.id for p in items])}
    groups = [
        (s.value, STATUS_LABELS[s.value], [p for p in items if p.status == s]) for s in GROUPS
    ]
    context: dict[str, object] = {
        "groups": groups,
        "sync_enabled": calendar_service.is_event_sync_active(db, user.id),
        "activities": activities,
        "evidence": {p.id: evidence.list_evidence(db, user.id, p.id) for p in items},
        "upload_enabled": evidence.upload_enabled(),
    }
    return _render(request, "tracker/list.html", context)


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
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db, scope="function"),
) -> Response:
    """POST /tracker/track/{activity_id} — theo dõi (idempotent); HTMX trả lại nút theo dõi."""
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
        context = {
            "activity_id": activity_id,
            "participation": None,
            "error": exc.message_vi,
        }
        return _render(request, template, context, status=exc.status)
    _push_calendar_soon(background_tasks, user.id)
    if not _is_htmx(request):
        return RedirectResponse("/tracker", status_code=303)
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
    to_status: str = Form(...),
    session_ids: list[UUID] = Form([]),
    role: str = Form(""),
    note: str | None = Form(None),
    official_category: list[str] = Form([]),
    official_points: list[str] = Form([]),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /tracker/{pid}/transition — chuyển trạng thái (409/422 hiển thị lỗi tại chỗ)."""
    try:
        if to_status not in ParticipationStatus:
            raise ValidationError(
                "Trạng thái không hợp lệ.", details={"to_status": "Không hợp lệ."}
            )
        fields: dict[str, object] = {
            "to_status": ParticipationStatus(to_status),
            "selected_session_ids": session_ids,
            "official_points": _official_points(official_category, official_points),
        }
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
        if not _is_htmx(request):
            return RedirectResponse("/tracker", status_code=303)
        return _item(request, db, user, current, error=exc.message_vi, status=exc.status)
    _push_calendar_soon(background_tasks, user.id)
    if not _is_htmx(request):
        return RedirectResponse(f"/tracker#p-{participation_id}", status_code=303)
    return _item(request, db, user, participation, trigger=TRIGGER)


@router.post("/tracker/{participation_id}/evidence", response_model=None)
def add_evidence(
    request: Request,
    participation_id: UUID,
    kind: str = Form("note"),
    text: str = Form(""),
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
        return RedirectResponse(f"/tracker#p-{participation_id}", status_code=303)
    return _item(
        request, db, user, current, error=error, status=status, trigger=None if error else TRIGGER
    )


@router.post("/tracker/{participation_id}/evidence/file", response_model=None)
async def add_evidence_file(
    request: Request,
    participation_id: UUID,
    file: UploadFile = File(...),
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
        return RedirectResponse(f"/tracker#p-{participation_id}", status_code=303)
    return _item(
        request, db, user, current, error=error, status=status, trigger=None if error else TRIGGER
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
