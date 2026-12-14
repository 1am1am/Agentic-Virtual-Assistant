"""/submit, /submissions/{raw_id}, status partial, retry, manual form (T9.1, T9.2, T9.3, T9.5); POST /internal/ingest/facebook (Plan 4B).

Owner: M9 | Layer: L5 (edge) | Status: implemented (T9.1, T9.2, T9.3, T9.5; Plan 4B)
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request as StarletteRequest

import app.modules.catalog.service as _catalog_service
import app.modules.moderation.service as _moderation_service
import app.modules.verification.service as _verification_service
from app.config import Settings
from app.contracts.common import CurrentUser
from app.contracts.enums import (
    ActivityStatus,
    DuplicateDecision,
    FetchStatus,
    InputType,
    PipelineOutcomeKind,
    RawStatus,
    VerificationTaskType,
)
from app.contracts.ingestion import PipelineOutcome, SubmissionDTO
from app.contracts.verification import VerificationPayload
from app.core import deps as _deps
from app.core.deps import get_app_settings, get_db, require_admin, require_user
from app.core.templating import templates
from app.core.timeutil import to_local
from app.models.ingestion import RawAnnouncement
from app.modules.ingestion import fanpages as _fanpages
from app.modules.ingestion import service as ingestion_service
from app.modules.ingestion.content import (
    NotFoundError,
    TextTooLongError,
    TextTooShortError,
    ValidationError,
    compute_content_hash,
    parse_activity_edit_from_form,
    preserve_activity_form_values,
)
from app.modules.ingestion.facebook import MAX_BODY_BYTES as _MAX_PUSH_BYTES
from app.modules.ingestion.facebook import SIGNATURE_HEADER as _SIGNATURE_HEADER
from app.modules.ingestion.facebook import verify_signature as _verify_push_signature
from app.modules.ingestion.sources import (
    LinkState,
    latest_snapshots,
    link_states,
    load_sources_config,
    run_hours_vi,
)
from app.modules.ingestion.ssrf import BlockedUrlError, UnsupportedSourceError
from app.web.filters import register_filters

router = APIRouter()
# /sources (ING-03 option C) is a router of its own: app/main.py includes it while the M9 routes
# above wait for the catalog upsert binding (docs/notes/decisions.md, T1.4 part 2).
sources_router = APIRouter(tags=["sources"])
# Plan 4B: machine-to-machine ingress of the Facebook crawler. Mounted by `configure_facebook_ingest`
# only when INGEST_WEBHOOK_SECRET is set; never reachable from the Internet (Caddy: /internal/*).
internal_router = APIRouter(tags=["internal"])
# /admin/crawler: activities that came from the Facebook crawler (admins only).
admin_router = APIRouter(tags=["admin"], dependencies=[Depends(require_admin)])
FACEBOOK_INGEST_PATH = "/internal/ingest/facebook"

register_filters(templates.env)

get_db_dep = get_db
require_user_dep = require_user

_RESERVED_CONTEXT_KEYS = frozenset(
    {"request", "csrf_token", "csrf_field_name", "is_authenticated", "current_path"}
)


def _ensure_request(request_obj: Any) -> Request:
    if isinstance(request_obj, StarletteRequest) and "app" in request_obj.scope:
        return request_obj
    from types import SimpleNamespace

    path = request_obj.url.path if isinstance(request_obj, StarletteRequest) else "/"
    return StarletteRequest(
        {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [],
            "query_string": b"",
            "app": SimpleNamespace(state=SimpleNamespace(settings=None)),
        }
    )


def render_template(
    template_name: str,
    context: dict[str, Any],
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """Render a template through the shared `app.core.templating.templates` environment."""
    register_filters(templates.env)
    request = _ensure_request(context.get("request"))
    clean_context = {k: v for k, v in context.items() if k not in _RESERVED_CONTEXT_KEYS}
    return templates.TemplateResponse(
        request,
        template_name,
        clean_context,
        status_code=status_code,
        headers=headers,
    )


def _redirect_or_hx(request: Request, url: str) -> Response:
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=200, headers={"HX-Redirect": url})
    return RedirectResponse(url=url, status_code=303)


@router.get("/submit", response_class=HTMLResponse)
def get_submit_page(
    request: Request,
    tab: str = Query(default="text"),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    active_tab = tab if tab in ("text", "url", "poster") else "text"
    return render_template(
        "ingestion/submit.html",
        {
            "request": request,
            "current_user": user,
            "active_tab": active_tab,
            "prefill_text": "",
            "prefill_url": "",
            "error_message_vi": None,
        },
    )


@router.post("/submit/text")
def post_submit_text(
    request: Request,
    background_tasks: BackgroundTasks,
    text: str = Form(default=""),
    source_url: str | None = Form(default=None),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    source_url = (source_url or "").strip()
    if not text.strip() and source_url:
        return _submit_link(request, background_tasks, source_url, db, user)
    try:
        if not text.strip():
            raise ValidationError("Hãy nhập đường dẫn hoặc dán nội dung thông báo.")
        submission = ingestion_service.submit_text(db, user.id, text, source_url=source_url or None)
    except (TextTooShortError, TextTooLongError, BlockedUrlError, ValidationError) as exc:
        msg = getattr(exc, "message_vi", str(exc))
        return render_template(
            "ingestion/submit.html",
            {
                "request": request,
                "current_user": user,
                "active_tab": "text",
                "prefill_text": text,
                "prefill_url": source_url or "",
                "error_message_vi": msg,
            },
            status_code=422,
        )

    if submission.status == RawStatus.RECEIVED:
        background_tasks.add_task(
            ingestion_service.process_raw_announcement,
            submission.raw_announcement_id,
        )
    return _redirect_or_hx(request, f"/submissions/{submission.raw_announcement_id}")


@router.post("/submit/url")
def post_submit_url(
    request: Request,
    background_tasks: BackgroundTasks,
    url: str = Form(default=""),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    return _submit_link(request, background_tasks, url, db, user)


def _submit_link(
    request: Request, background_tasks: BackgroundTasks, url: str, db: Session, user: CurrentUser
) -> Response:
    """Shared by the combined submission form and the one-click action on /sources."""
    try:
        submission = ingestion_service.submit_url(db, user.id, url)
    except (UnsupportedSourceError, BlockedUrlError, ValidationError) as exc:
        msg = getattr(exc, "message_vi", str(exc))
        return render_template(
            "ingestion/submit.html",
            {
                "request": request,
                "current_user": user,
                "active_tab": "text",
                "prefill_text": "",
                "prefill_url": url,
                "error_message_vi": msg,
            },
            status_code=422,
        )

    if submission.fetch_status in (
        FetchStatus.UNSUPPORTED,
        FetchStatus.BLOCKED,
        FetchStatus.FAILED,
    ):
        return render_template(
            "ingestion/submit.html",
            {
                "request": request,
                "current_user": user,
                "active_tab": "text",
                "prefill_text": "",
                "prefill_url": url,
                "error_message_vi": submission.fetch_error_vi
                or "Không thể đọc tự động từ đường dẫn này. Hãy dán nội dung thông báo.",
            },
            status_code=422,
        )

    if submission.status == RawStatus.RECEIVED:
        background_tasks.add_task(
            ingestion_service.process_raw_announcement,
            submission.raw_announcement_id,
        )
    return _redirect_or_hx(request, f"/submissions/{submission.raw_announcement_id}")


@router.post("/submit/poster")
def post_submit_poster(
    request: Request,
    background_tasks: BackgroundTasks,
    poster: UploadFile = File(...),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    image_bytes = poster.file.read()
    mime = poster.content_type or "application/octet-stream"
    try:
        submission = ingestion_service.submit_poster(db, user.id, image_bytes, mime)
    except (ValidationError, TextTooShortError, TextTooLongError) as exc:
        msg = getattr(exc, "message_vi", str(exc))
        return render_template(
            "ingestion/submit.html",
            {
                "request": request,
                "current_user": user,
                "active_tab": "poster",
                "feature_poster": True,
                "error_message_vi": msg,
            },
            status_code=422,
        )

    if submission.status == RawStatus.RECEIVED:
        background_tasks.add_task(
            ingestion_service.process_raw_announcement,
            submission.raw_announcement_id,
        )
    return _redirect_or_hx(request, f"/submissions/{submission.raw_announcement_id}")


_INPUT_TYPE_LABELS_VI: dict[str, str] = {
    InputType.TEXT.value: "Văn bản",
    InputType.URL.value: "Đường dẫn",
    InputType.POSTER.value: "Poster",
}

_RAW_STATUS_LABELS_VI: dict[str, str] = {
    RawStatus.RECEIVED.value: "Đã tiếp nhận",
    RawStatus.PROCESSING.value: "Đang phân tích",
    RawStatus.DONE.value: "Đã xử lý",
    RawStatus.FAILED.value: "Chưa xử lý được",
}


def _source_name(url: str | None) -> str:
    if not url:
        return ""
    try:
        host = (urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""
    if host == "facebook.com" or host.endswith(".facebook.com"):
        return "Facebook"
    return {"zalo.me": "Zalo", "fb.com": "Facebook"}.get(host, host)


_MAX_SUBMISSIONS_PAGE = 200


@router.get("/submissions", response_class=HTMLResponse)
def list_my_submissions_page(
    request: Request,
    page: int = Query(default=1, ge=1, le=_MAX_SUBMISSIONS_PAGE),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    """Render 'Bài tôi đã gửi': strictly the current user's own submissions and activity statuses."""
    size = 50
    stop = page * size
    mine = RawAnnouncement.submitted_by == user.id
    rows = list(
        db.scalars(
            select(RawAnnouncement)
            .where(mine)
            .order_by(RawAnnouncement.created_at.desc(), RawAnnouncement.id.desc())
            .limit(stop + 1)
        ).all()
    )
    # An old raw may be linked to a newer manual activity. Exclude represented IDs
    # across the user's entire history, not merely the raw rows of this page.
    linked_ids: set[UUID] = set()
    outcomes = (
        db.scalars(select(func.jsonb_array_elements(RawAnnouncement.outcome)).where(mine))
        if len(rows) > stop
        else (o for row in rows for o in row.outcome or [])
    )
    for outcome in outcomes:
        if isinstance(outcome, dict) and outcome.get("activity_id"):
            with contextlib.suppress(ValueError):
                linked_ids.add(UUID(str(outcome["activity_id"])))
    direct = _catalog_service.submission_posts(
        db, user.id, linked_ids=linked_ids, unlinked_limit=stop + 1
    )
    timeline = sorted([*rows, *direct], key=lambda item: (item.created_at, item.id), reverse=True)
    window = timeline[stop - size : stop]
    rows = [r for r in window if isinstance(r, RawAnnouncement)]
    submissions, posts = ingestion_service._submission_history(db, user.id, rows)
    entries: list[dict[str, Any]] = []
    # Collapse only unsuccessful reads of the same link on the same local day.
    # Keep every original result addressable, including earlier attempts.
    failures: dict[tuple[str, str, str], list[RawAnnouncement]] = {}
    for row in window:
        if not isinstance(row, RawAnnouncement):
            if row.title:
                direct_act = {
                    "id": row.id,
                    "can_view": True,
                    "title": row.title,
                    "status": row.status,
                }
            elif row.status == ActivityStatus.REJECTED and row.ever_published:
                direct_act = {
                    "id": None,
                    "can_view": False,
                    "title": (
                        "Hoạt động này từng được công bố nhưng hiện không còn hiển thị "
                        "trên CampusQuest."
                    ),
                    "status": None,
                }
            elif row.status == ActivityStatus.REJECTED and row.initial_rejected:
                direct_act = {
                    "id": None,
                    "can_view": False,
                    "title": "Hoạt động này đã không được quản trị viên duyệt.",
                    "status": ActivityStatus.REJECTED,
                }
            else:
                direct_act = {
                    "id": None,
                    "can_view": False,
                    "title": "Hoạt động này hiện không còn hiển thị trên CampusQuest.",
                    "status": None,
                }
            entries.append(
                {
                    "raw_id": None,
                    "created_at": row.created_at,
                    "raw_status": "done",
                    "attempts": [],
                    "preview_text": "",
                    "url": None,
                    "activities": [direct_act],
                }
            )
            continue
        attempts: list[RawAnnouncement] = []
        if (
            row.status == RawStatus.FAILED
            and row.input_type == InputType.URL
            and row.url
            and not row.raw_text
            and row.fetch_status
            in (FetchStatus.UNSUPPORTED, FetchStatus.FAILED, FetchStatus.BLOCKED)
        ):
            key = (row.url, row.fetch_status, to_local(row.created_at).date().isoformat())
            if key in failures:
                failures[key].append(row)
                continue
            failures[key] = attempts
        activities: list[dict[str, Any]] = []
        seen_aids: set[UUID] = set()
        for out in submissions[row.id].outcomes:
            if out.activity_id:
                if out.activity_id in seen_aids:
                    continue
                seen_aids.add(out.activity_id)
                post = posts.get(out.activity_id)
                if post and post.title:
                    activities.append(
                        {
                            "id": post.id,
                            "title": post.title,
                            "status": post.status,
                            "can_view": True,
                        }
                    )
                continue
            # A duplicate contributor has no link while waiting or after rejection.
            # Use the stored outcome kind, never localized text or the reason itself.
            if out.kind == PipelineOutcomeKind.PENDING_REVIEW:
                status = ActivityStatus.PENDING_REVIEW
            elif out.kind == PipelineOutcomeKind.REUSED_PREVIOUS:
                status = ActivityStatus.REJECTED
            elif out.kind == PipelineOutcomeKind.MERGED:
                status = None
            else:
                continue
            activities.append(
                {"id": None, "title": out.message_vi, "status": status, "can_view": False}
            )
        raw_text = (row.raw_text or "").strip()
        preview = (raw_text[:160] + "…") if len(raw_text) > 160 else raw_text
        entries.append(
            {
                "raw_id": row.id,
                "input_type_label": _INPUT_TYPE_LABELS_VI.get(row.input_type, row.input_type),
                "raw_status": row.status,
                "raw_status_label": _RAW_STATUS_LABELS_VI.get(row.status, row.status),
                "created_at": row.created_at,
                "url": row.url,
                "source_name": _source_name(row.url),
                "needs_text": row.status == RawStatus.FAILED
                and row.fetch_status
                in (FetchStatus.UNSUPPORTED, FetchStatus.BLOCKED, FetchStatus.FAILED),
                "attempts": attempts,
                "preview_text": preview,
                "activities": activities,
            }
        )
    has_more_items = len(timeline) > stop
    if has_more_items:
        raw_total = db.scalar(select(func.count(RawAnnouncement.id)).where(mine)) or 0
        est_total = max(len(timeline), raw_total)
        total_pages = min(_MAX_SUBMISSIONS_PAGE, max(page + 1, (est_total + size - 1) // size))
    else:
        total_pages = max(1, (len(timeline) + size - 1) // size)
    back_target = f"/submissions?page={page}" if page > 1 else "/submissions"
    return render_template(
        "ingestion/submissions.html",
        {
            "request": request,
            "current_user": user,
            "submissions": entries,
            "page": page,
            "total_pages": total_pages,
            "more": has_more_items and page < _MAX_SUBMISSIONS_PAGE,
            "limit_reached": has_more_items and page >= _MAX_SUBMISSIONS_PAGE,
            "max_page": _MAX_SUBMISSIONS_PAGE,
            "activity_back_query": urlencode({"back": back_target}),
        },
    )


def _refetchable_activity_ids(db: Session, user_id: UUID, submission: Any) -> set[UUID]:
    """Return IDs of merged/reused activities that actually have a source URL to refetch."""
    refetchable: set[UUID] = set()
    for out in getattr(submission, "outcomes", None) or []:
        aid = getattr(out, "activity_id", None)
        kind = getattr(out, "kind", None)
        kind_val = kind.value if hasattr(kind, "value") else str(kind or "")
        if aid is None or kind_val not in (
            PipelineOutcomeKind.MERGED.value,
            PipelineOutcomeKind.REUSED_PREVIOUS.value,
        ):
            continue
        try:
            act = _catalog_service.get_activity(db, aid, viewer_user_id=user_id)
        except Exception:
            continue
        if act.status == ActivityStatus.PUBLISHED and (act.canonical_url or act.source_urls):
            refetchable.add(aid)
    return refetchable


def _failed_source(db: Session, user: CurrentUser, submission: SubmissionDTO) -> str | None:
    if submission.status != RawStatus.FAILED or submission.fetch_status == FetchStatus.BLOCKED:
        return None
    row = db.scalars(
        select(RawAnnouncement).where(
            RawAnnouncement.id == submission.raw_announcement_id,
            RawAnnouncement.submitted_by == user.id,
        )
    ).first()
    return row.url if row and row.submitted_by == user.id else None


def _can_retry_failed_url(db: Session, user: CurrentUser, submission: SubmissionDTO) -> bool:
    """Allow retrying URL fetch only for the owner's failed URL with a valid stored link (#46)."""
    if submission.status != RawStatus.FAILED or submission.fetch_status != FetchStatus.FAILED:
        return False
    row = db.scalars(
        select(RawAnnouncement).where(
            RawAnnouncement.id == submission.raw_announcement_id,
            RawAnnouncement.submitted_by == user.id,
        )
    ).first()
    if (
        row is None
        or row.input_type != InputType.URL.value
        or row.status != RawStatus.FAILED.value
        or row.fetch_status != FetchStatus.FAILED.value
        or not row.url
    ):
        return False
    try:
        parsed = urlsplit(row.url.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


@router.get("/submissions/{raw_id}", response_class=HTMLResponse)
def get_submission_page(
    request: Request,
    raw_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    submission = ingestion_service.get_submission(db, user.id, raw_id)
    return render_template(
        "ingestion/submission.html",
        {
            "request": request,
            "current_user": user,
            "submission": submission,
            "source_url": _failed_source(db, user, submission),
            "can_retry_url": _can_retry_failed_url(db, user, submission),
            "refetchable_activity_ids": _refetchable_activity_ids(db, user.id, submission),
        },
    )


@router.get("/partials/submission-status/{raw_id}", response_class=HTMLResponse)
def get_submission_status_partial(
    request: Request,
    raw_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    submission = ingestion_service.get_submission(db, user.id, raw_id)
    return render_template(
        "ingestion/status_partial.html",
        {
            "request": request,
            "current_user": user,
            "submission": submission,
            "source_url": _failed_source(db, user, submission),
            "can_retry_url": _can_retry_failed_url(db, user, submission),
            "refetchable_activity_ids": _refetchable_activity_ids(db, user.id, submission),
        },
    )


@router.post("/submissions/{raw_id}/retry")
def post_retry_submission(
    request: Request,
    raw_id: UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    ingestion_service.get_submission(db, user.id, raw_id)
    row = db.scalars(select(RawAnnouncement).where(RawAnnouncement.id == raw_id)).first()
    if row is not None:
        if (
            row.input_type == InputType.URL.value
            and row.url
            and row.fetch_status != FetchStatus.OK.value
        ):
            # Re-fetch failed URL before re-running pipeline (#46).
            fetch_res = ingestion_service.fetch_url(row.url)
            if fetch_res.final_url:
                row.url = fetch_res.final_url
            row.fetch_status = fetch_res.status.value
            if fetch_res.status != FetchStatus.OK or not fetch_res.text:
                err_msg = fetch_res.error_vi or "Không thể tải nội dung từ đường dẫn này."
                row.fetch_error = err_msg
                row.status = RawStatus.FAILED.value
                row.outcome = [
                    PipelineOutcome(
                        kind=PipelineOutcomeKind.FAILED,
                        activity_id=None,
                        message_vi=err_msg,
                    ).model_dump(mode="json")
                ]
                db.commit()
                return _redirect_or_hx(request, f"/submissions/{raw_id}")
            row.raw_text = fetch_res.text
            row.content_hash = compute_content_hash(fetch_res.text)
            row.fetch_error = None
            if fetch_res.published_date is not None:
                row.reference_date = fetch_res.published_date
        row.status = RawStatus.RECEIVED.value
        db.commit()
        background_tasks.add_task(ingestion_service.process_raw_announcement, raw_id)
    return _redirect_or_hx(request, f"/submissions/{raw_id}")


def _manual_source_text(db: Session, user_id: UUID, raw_id: UUID | None) -> str | None:
    """Load a source owned by the user or an ownerless, publicly fetched article."""
    if raw_id is None:
        return None
    source = db.scalars(
        select(RawAnnouncement).where(
            RawAnnouncement.id == raw_id,
            or_(
                RawAnnouncement.submitted_by == user_id,
                and_(
                    RawAnnouncement.submitted_by.is_(None),
                    RawAnnouncement.input_type == InputType.URL.value,
                    RawAnnouncement.fetch_status == FetchStatus.OK.value,
                    RawAnnouncement.url.is_not(None),
                ),
            ),
        )
    ).one_or_none()
    if source is None:
        raise NotFoundError(message_vi="Không tìm thấy thông báo đã gửi.")
    return source.raw_text


@router.get("/activities/new", response_class=HTMLResponse)
def get_manual_activity_form(
    request: Request,
    from_raw_id: UUID | None = Query(default=None, alias="from"),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    source_text = _manual_source_text(db, user.id, from_raw_id)
    return render_template(
        "ingestion/manual_form.html",
        {
            "request": request,
            "current_user": user,
            "raw_id": from_raw_id,
            "source_text": source_text,
            "activity": None,
            "field_errors": {},
            "error_message_vi": None,
        },
    )


@router.post("/activities/new")
async def post_manual_activity_form(
    request: Request,
    from_raw_id: UUID | None = Query(default=None, alias="from"),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> Response:
    source_text = _manual_source_text(db, user.id, from_raw_id)
    form = await request.form()
    form_dict = {k: form.get(k) for k in form}

    try:
        edit = parse_activity_edit_from_form(form_dict)
        if not edit.title or edit.start_at is None:
            details: dict[str, str] = {}
            if not edit.title:
                details["title"] = "Tên hoạt động là bắt buộc."
            if edit.start_at is None:
                details["start"] = "Thời gian bắt đầu là bắt buộc."
            return render_template(
                "ingestion/manual_form.html",
                {
                    "request": request,
                    "current_user": user,
                    "raw_id": from_raw_id,
                    "source_text": source_text,
                    "activity": preserve_activity_form_values(form_dict),
                    "field_errors": details,
                    "error_message_vi": "Vui lòng nhập đầy đủ Tên hoạt động và Thời gian bắt đầu.",
                },
                status_code=422,
            )
        outcome = _catalog_service.create_manual_activity(db, user.id, from_raw_id, edit)
    except ValidationError as exc:
        return render_template(
            "ingestion/manual_form.html",
            {
                "request": request,
                "current_user": user,
                "raw_id": from_raw_id,
                "source_text": source_text,
                "activity": preserve_activity_form_values(form_dict),
                "field_errors": getattr(exc, "details", None) or {},
                "error_message_vi": getattr(exc, "message_vi", str(exc)),
            },
            status_code=422,
        )

    if outcome.decision == DuplicateDecision.POSSIBLE or outcome.candidate_activity_id is not None:
        _verification_service.create_task(
            db,
            user.id,
            VerificationTaskType.POSSIBLE_DUPLICATE,
            outcome.activity_id,
            VerificationPayload(similarity=outcome.similarity),
            candidate_activity_id=outcome.candidate_activity_id,
            raw_announcement_id=from_raw_id,
        )
        return _redirect_or_hx(request, f"/confirm/{outcome.activity_id}")

    if (
        outcome.created
        and outcome.status == ActivityStatus.PUBLISHED
        and outcome.activity_id is not None
        and callable(getattr(_catalog_service, "get_activity_for_admin", None))
        and callable(getattr(_catalog_service, "moderate_activity_status", None))
        and (
            getattr(_catalog_service, "_is_moderation_ready", None) is None
            or not _catalog_service._is_moderation_ready()
        )
    ):
        _moderation_service.evaluate_submission_moderation(
            db, outcome.activity_id, source_kind="text", is_new_submission=True
        )

    if from_raw_id is not None and outcome.activity_id is not None:
        raw_row = db.scalars(
            select(RawAnnouncement).where(
                RawAnnouncement.id == from_raw_id,
                RawAnnouncement.submitted_by == user.id,
            )
        ).first()
        if raw_row is not None:
            final_status = outcome.status
            get_admin = getattr(_catalog_service, "get_activity_for_admin", None)
            if callable(get_admin):
                with contextlib.suppress(Exception):
                    final_status = get_admin(db, outcome.activity_id).status
            if final_status == ActivityStatus.PENDING_REVIEW:
                manual_out = PipelineOutcome(
                    kind=PipelineOutcomeKind.PENDING_REVIEW,
                    activity_id=outcome.activity_id,
                    message_vi="Đã nhập hoạt động thủ công và gửi vào hàng chờ quản trị viên duyệt.",
                )
            elif final_status == ActivityStatus.PENDING_CONFIRMATION:
                manual_out = PipelineOutcome(
                    kind=PipelineOutcomeKind.NEEDS_CONFIRMATION,
                    activity_id=outcome.activity_id,
                    message_vi="Hoạt động nhập thủ công cần xác nhận thêm thông tin.",
                )
            else:
                manual_out = PipelineOutcome(
                    kind=PipelineOutcomeKind.CREATED_PUBLISHED,
                    activity_id=outcome.activity_id,
                    message_vi="Đã nhập và công bố hoạt động thủ công thành công.",
                )
            raw_row.status = RawStatus.DONE.value
            raw_row.outcome = [manual_out.model_dump(mode="json")]
            db.commit()

    return _redirect_or_hx(request, f"/activities/{outcome.activity_id}")


@sources_router.get("/sources", response_class=HTMLResponse)
def get_sources_page(
    request: Request,
    tab: str = Query("web"),
    view: str = Query("todo"),
    page: int = Query(1),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    """Newest article links of the public HCMUS listing pages (ING-03, options C and B).

    A link the app published itself links to the activity; a link a student sent is marked (who
    sent it is never shown); a link the app judged not an activity, past or not reliable enough is
    listed as hidden, without a form; any other link has the normal URL submission form
    (`POST /submit/url`), with the reason when the app read it but did not publish it.

    Two tabs (2026-12-14): `?tab=web` (default) the school and faculty pages above; `?tab=facebook`
    the activities made from crawled Facebook posts that are published now, grouped by fanpage.
    One tab row holds "Chưa xử lý", "Đã xử lý" (`?view=done`) and "Facebook". The Facebook tab
    shows at most `FACEBOOK_PAGES_PER_PAGE` fanpages per page (`&page=2`, ...); a fanpage shows
    the display name an admin set on /admin/crawler, else its id.
    """
    channel = "facebook" if tab == "facebook" else "web"
    facebook_groups = _published_facebook_groups(db)
    page_count = max(1, -(-len(facebook_groups) // FACEBOOK_PAGES_PER_PAGE))
    current_page = min(max(page, 1), page_count)
    start = (current_page - 1) * FACEBOOK_PAGES_PER_PAGE
    pages_path = _fanpages.pages_file(get_app_settings(request).crawler_pages_file)
    snapshots = latest_snapshots()
    urls = [link.url for snap in snapshots for link in snap.links]
    config = load_sources_config()
    return templates.TemplateResponse(
        request,
        "ingestion/sources.html",
        {
            "snapshots": snapshots,
            "states": _with_published_flags(db, link_states(db, urls)),
            "run_hours_vi": run_hours_vi(config.run_at_hours),
            "auto_publish": config.auto_publish.enabled,
            "channel": channel,
            "view": "done" if view == "done" else "todo",
            "facebook_groups": [
                (pid, grp_items[:FACEBOOK_ITEMS_PER_FANPAGE])
                for pid, grp_items in facebook_groups[start : start + FACEBOOK_PAGES_PER_PAGE]
            ],
            "facebook_total": sum(len(items) for _, items in facebook_groups),
            "facebook_names": _fanpages.read_names(_fanpages.names_file(pages_path)),
            "facebook_page": current_page,
            "facebook_page_count": page_count,
        },
    )


FACEBOOK_PAGES_PER_PAGE = 10
FACEBOOK_ITEMS_PER_FANPAGE = 20


def _published_facebook_groups(
    db: Session,
) -> list[tuple[str | None, list[ingestion_service.CrawledActivity]]]:
    """[read] Published activities from crawled Facebook posts, grouped by fanpage, newest first.

    Students see only what is published: pending, rejected or cancelled activities never appear.
    """
    groups: dict[str | None, list[ingestion_service.CrawledActivity]] = {}
    for item in ingestion_service.list_crawled_activities(db, limit=300):
        if item.activity.status == ActivityStatus.PUBLISHED:
            groups.setdefault(item.page_id, []).append(item)
    return list(groups.items())


def _with_published_flags(db: Session, states: dict[str, LinkState]) -> dict[str, LinkState]:
    """[read] `states` with `published` set when the link's activity is published now.

    A link sent by a student counts once an admin approved its activity; a link the app published
    itself counts while its activity is still published (not rejected or cancelled since). Each
    activity is read once.
    """
    published: dict[UUID, bool] = {}
    result: dict[str, LinkState] = {}
    for url, state in states.items():
        activity_id = state.activity_id
        if activity_id is not None and activity_id not in published:
            try:
                activity = _catalog_service.get_activity_for_admin(db, activity_id)
            except NotFoundError:
                published[activity_id] = False  # deleted since
            else:
                published[activity_id] = activity.status == ActivityStatus.PUBLISHED
        is_published = activity_id is not None and published[activity_id]
        result[url] = replace(state, published=is_published) if is_published else state
    return result


# --- Plan 4B: POST /internal/ingest/facebook -------------------------------------------------------


def configure_facebook_ingest(app: FastAPI, settings: Settings) -> None:
    """Mount the crawler webhook when `INGEST_WEBHOOK_SECRET` is set (composition root calls this).

    The route authenticates by HMAC instead of a browser session, so it is registered in
    `app.state.csrf_exempt_endpoints` (read by `csrf_protect`) and included without `require_user`.
    """
    if not settings.ingest_webhook_secret.get_secret_value():
        return
    exempt = set(getattr(app.state, "csrf_exempt_endpoints", ()))
    exempt.add(ingest_facebook)
    app.state.csrf_exempt_endpoints = frozenset(exempt)
    app.include_router(internal_router)


def _json(status_code: int, **content: object) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=content)


def _store_facebook_push(content_type: str, body: bytes) -> tuple[UUID, bool]:
    with _deps.get_session_factory()() as db:
        return ingestion_service.ingest_facebook_push(db, content_type, body)


@internal_router.post(FACEBOOK_INGEST_PATH)
async def ingest_facebook(request: Request) -> Response:
    """Store one post pushed by the crawler (Plan 4B §3a); no LLM call in the request.

    413 above 4 MiB (read in chunks, never more), 401 on a missing or wrong signature, 400 on a body
    that breaks the contract, 202 for a new post, 200 for a post already stored (idempotent).
    Answers carry no user data, only ids and short English reasons for the worker's log.
    """
    secret = get_app_settings(request).ingest_webhook_secret.get_secret_value()
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > _MAX_PUSH_BYTES:
        return _json(413, error="body larger than 4 MiB")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_PUSH_BYTES:
            return _json(413, error="body larger than 4 MiB")
        body.extend(chunk)
    if not _verify_push_signature(bytes(body), request.headers.get(_SIGNATURE_HEADER), secret):
        return _json(401, error="invalid signature")
    try:
        raw_id, created = await run_in_threadpool(
            _store_facebook_push, request.headers.get("content-type", ""), bytes(body)
        )
    except ingestion_service.IngestRejectedError as exc:
        return _json(exc.status_code, error=exc.reason)
    return _json(
        202 if created else 200,
        status="queued" if created else "duplicate",
        raw_announcement_id=str(raw_id),
    )


_FANPAGE_SAVED_VI = {
    "added": "Đã thêm fanpage. Crawler sẽ đọc trang này từ lần chạy tiếp theo.",
    "removed": "Đã xóa fanpage. Crawler sẽ bỏ trang này từ lần chạy tiếp theo.",
    "named": "Đã lưu tên hiển thị. Trang Nguồn thông báo dùng tên này ngay.",
}
# Two admin pages (2026-12-14): /admin/crawler lists the activities from Facebook posts,
# /admin/crawler/fanpages manages the fanpages the crawler reads. Each shows 10 rows per page.
ADMIN_ROWS_PER_PAGE = 10
FANPAGES_PATH = "/admin/crawler/fanpages"


def _page_of(rows: list[Any], page: int) -> tuple[list[Any], int, int]:
    """[pure] (rows of `page`, the page shown, page count); a page out of range shows the nearest.

    >>> _page_of(list(range(23)), 3), _page_of([], 5)
    (([20, 21, 22], 3, 3), ([], 1, 1))
    >>> _page_of(list(range(23)), 0)[1], _page_of(list(range(23)), 9)[1]
    (1, 3)
    """
    count = max(1, -(-len(rows) // ADMIN_ROWS_PER_PAGE))
    current = min(max(page, 1), count)
    start = (current - 1) * ADMIN_ROWS_PER_PAGE
    return rows[start : start + ADMIN_ROWS_PER_PAGE], current, count


def _fanpage_names(request: Request) -> dict[str, str]:
    path = _fanpages.pages_file(get_app_settings(request).crawler_pages_file)
    return _fanpages.read_names(_fanpages.names_file(path))


@admin_router.get("/admin/crawler", response_class=HTMLResponse)
def admin_crawled_activities(
    request: Request,
    page: int = Query(1),
    user: CurrentUser = Depends(require_admin),
    db: Session = Depends(get_db_dep),
) -> Response:
    """Activities made from crawled Facebook posts, newest first, 10 per page (`?page=2`).

    Non-activities never appear. The fanpages themselves are managed on /admin/crawler/fanpages.
    """
    items, current, count = _page_of(ingestion_service.list_crawled_activities(db, limit=500), page)
    return render_template(
        "admin/crawler.html",
        {
            "request": request,
            "current_user": user,
            "items": items,
            "fanpage_names": _fanpage_names(request),
            "page": current,
            "page_count": count,
        },
    )


def _fanpages_page(
    request: Request,
    user: CurrentUser,
    *,
    page: int = 1,
    error_vi: str | None = None,
    page_url: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    path = _fanpages.pages_file(get_app_settings(request).crawler_pages_file)
    listed = _fanpages.read_fanpages(path)
    names = _fanpages.read_names(_fanpages.names_file(path))
    rows = []
    for fanpage in listed.pages or []:
        try:
            page_id = _fanpages.page_id_of(fanpage.url)
        except ValidationError:
            page_id = None
        rows.append((fanpage, page_id, names.get(page_id or "", "")))
    shown, current, count = _page_of(rows, page)
    return render_template(
        "admin/fanpages.html",
        {
            "request": request,
            "current_user": user,
            "fanpages": listed.pages,
            "fanpage_rows": shown,
            "fanpage_problem_vi": listed.problem_vi,
            "fanpage_error_vi": error_vi,
            "fanpage_saved_vi": _FANPAGE_SAVED_VI.get(request.query_params.get("saved", "")),
            "fanpage_url": page_url,
            "page": current,
            "page_count": count,
            "first_index": (current - 1) * ADMIN_ROWS_PER_PAGE,
        },
        status_code=status_code,
    )


def _back_to_fanpages(saved: str, page: int) -> RedirectResponse:
    query = f"?saved={saved}" + (f"&page={page}" if page > 1 else "")
    return RedirectResponse(url=f"{FANPAGES_PATH}{query}", status_code=303)


@admin_router.get(FANPAGES_PATH, response_class=HTMLResponse)
def admin_fanpages(
    request: Request,
    page: int = Query(1),
    user: CurrentUser = Depends(require_admin),
) -> Response:
    """The fanpages the crawler reads, 10 per page: add one, set its display name, remove it."""
    return _fanpages_page(request, user, page=page)


@admin_router.post("/admin/crawler/pages", response_class=HTMLResponse)
def admin_add_fanpage(
    request: Request,
    url: str = Form(default=""),
    user: CurrentUser = Depends(require_admin),
) -> Response:
    """Add a fanpage to the crawler file; a wrong or repeated link is shown again with the reason.

    After adding, the last page (where the new fanpage is) is shown.
    """
    path = _fanpages.pages_file(get_app_settings(request).crawler_pages_file)
    try:
        _fanpages.add_fanpage(path, url)
    except ValidationError as exc:
        msg = getattr(exc, "message_vi", str(exc))
        return _fanpages_page(request, user, error_vi=msg, page_url=url, status_code=422)
    total = len(_fanpages.read_fanpages(path).pages or [])
    return _back_to_fanpages("added", _page_of(list(range(total)), total)[1])


@admin_router.post("/admin/crawler/pages/remove", response_class=HTMLResponse)
def admin_remove_fanpage(
    request: Request,
    url: str = Form(default=""),
    page: int = Form(default=1),
    user: CurrentUser = Depends(require_admin),
) -> Response:
    """Remove a fanpage from the crawler file, then show the same page again."""
    path = _fanpages.pages_file(get_app_settings(request).crawler_pages_file)
    try:
        _fanpages.remove_fanpage(path, url)
    except ValidationError as exc:
        msg = getattr(exc, "message_vi", str(exc))
        return _fanpages_page(request, user, page=page, error_vi=msg, status_code=422)
    return _back_to_fanpages("removed", page)


@admin_router.post("/admin/crawler/pages/name", response_class=HTMLResponse)
def admin_name_fanpage(
    request: Request,
    url: str = Form(default=""),
    name: str = Form(default=""),
    page: int = Form(default=1),
    user: CurrentUser = Depends(require_admin),
) -> Response:
    """Set the display name students see for a fanpage (empty = show its id again)."""
    path = _fanpages.pages_file(get_app_settings(request).crawler_pages_file)
    try:
        _fanpages.set_name(path, url, name)
    except ValidationError as exc:
        msg = getattr(exc, "message_vi", str(exc))
        return _fanpages_page(request, user, page=page, error_vi=msg, status_code=422)
    return _back_to_fanpages("named", page)
