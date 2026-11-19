"""/submit, /submissions/{raw_id}, status partial, retry, manual form (T9.1, T9.2, T9.3, T9.5).

Owner: M9 | Layer: L5 (edge) | Status: implemented (T9.1, T9.2, T9.3, T9.5)
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import jinja2
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.core.deps as _core_deps
import app.modules.catalog.service as _catalog_service
import app.modules.verification.service as _verification_service
from app.contracts.common import CurrentUser
from app.contracts.enums import (
    DuplicateDecision,
    FetchStatus,
    RawStatus,
    VerificationTaskType,
)
from app.contracts.verification import VerificationPayload
from app.models.ingestion import RawAnnouncement
from app.modules.ingestion import service as ingestion_service
from app.modules.ingestion.content import (
    TextTooLongError,
    TextTooShortError,
    ValidationError,
)
from app.modules.ingestion.ssrf import BlockedUrlError, UnsupportedSourceError
from app.modules.verification.forms import parse_activity_edit_from_form
from app.modules.verification.tasks import NotFoundError

router = APIRouter()

_TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "web" / "templates"
_FALLBACK_BASE_HTML = (
    '<!doctype html><html lang="vi"><head><meta charset="utf-8">'
    "<title>{% block title %}CampusQuest{% endblock %}</title></head>"
    "<body>{% block content %}{% endblock %}</body></html>"
)


class _TemplateLoaderWithBaseFallback(jinja2.BaseLoader):
    """Loads templates from `app/web/templates`, supplying a minimal `base.html` while M1's is a skeleton."""

    def __init__(self, searchpath: Path) -> None:
        self._fs_loader = jinja2.FileSystemLoader(str(searchpath), encoding="utf-8")
        self._searchpath = searchpath

    def get_source(
        self, environment: jinja2.Environment, template: str
    ) -> tuple[str, str | None, Any]:
        if template == "base.html":
            base_path = self._searchpath / "base.html"
            if base_path.exists():
                content = base_path.read_text(encoding="utf-8")
                if "{% block content %}" in content:
                    return content, str(base_path), lambda: True
            return _FALLBACK_BASE_HTML, "fallback:base.html", lambda: True
        return self._fs_loader.get_source(environment, template)


def get_jinja_env() -> jinja2.Environment:
    """Return an autoescaped Jinja2 environment for M9 templates."""
    env = jinja2.Environment(
        loader=_TemplateLoaderWithBaseFallback(_TEMPLATES_DIR),
        autoescape=jinja2.select_autoescape(["html", "xml"]),
    )
    env.filters.setdefault("campus_label", lambda c: str(c or ""))
    env.filters.setdefault("tag_label", lambda t: str(t or ""))
    env.filters.setdefault("field_label", lambda f: str(f or ""))
    env.filters.setdefault("vn_datetime", lambda dt: dt.isoformat() if dt else "")
    env.filters.setdefault("vn_date", lambda d: d.isoformat() if d else "")
    return env


def render_template(
    template_name: str,
    context: dict[str, Any],
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """Render a Jinja2 template with `autoescape=True` and return an `HTMLResponse`."""
    env = get_jinja_env()
    tmpl = env.get_template(template_name)
    html = tmpl.render(**context)
    return HTMLResponse(content=html, status_code=status_code, headers=headers)


def _fallback_get_db() -> Iterator[Session]:
    from app.db import get_session_factory

    with get_session_factory()() as db:
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise


def _fallback_require_user(request: Request) -> CurrentUser:
    user = getattr(request.state, "current_user", None)
    if isinstance(user, CurrentUser):
        return user
    return CurrentUser(
        id=UUID("00000000-0000-4000-8000-000000000001"),
        email="student@hcmus.edu.vn",
        display_name="Sinh viên HCMUS",
    )


def get_db_dep() -> Iterator[Session]:
    fn = getattr(_core_deps, "get_db", None)
    if callable(fn):
        yield from fn()
    else:
        yield from _fallback_get_db()


def require_user_dep(request: Request) -> CurrentUser:
    fn = getattr(_core_deps, "require_user", None)
    if callable(fn):
        res = fn(request)
        if isinstance(res, CurrentUser):
            return res
    return _fallback_require_user(request)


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
    try:
        submission = ingestion_service.submit_text(db, user.id, text, source_url=source_url)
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


@router.get("/submissions/{raw_id}", response_class=HTMLResponse)
def get_submission_page(
    request: Request,
    raw_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    try:
        submission = ingestion_service.get_submission(db, user.id, raw_id)
    except NotFoundError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không tìm thấy thông báo."),
            status_code=404,
        )
    return render_template(
        "ingestion/submission.html",
        {
            "request": request,
            "current_user": user,
            "submission": submission,
        },
    )


@router.get("/partials/submission-status/{raw_id}", response_class=HTMLResponse)
def get_submission_status_partial(
    request: Request,
    raw_id: UUID,
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    try:
        submission = ingestion_service.get_submission(db, user.id, raw_id)
    except NotFoundError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không tải được phần này"),
            status_code=404,
        )
    return render_template(
        "ingestion/status_partial.html",
        {
            "request": request,
            "current_user": user,
            "submission": submission,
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
    try:
        _ = ingestion_service.get_submission(db, user.id, raw_id)
    except NotFoundError as exc:
        return HTMLResponse(
            content=getattr(exc, "message_vi", "Không tìm thấy thông báo."),
            status_code=404,
        )
    row = db.scalars(select(RawAnnouncement).where(RawAnnouncement.id == raw_id)).first()
    if row is not None:
        row.status = RawStatus.RECEIVED.value
        db.commit()
        background_tasks.add_task(
            ingestion_service.process_raw_announcement,
            raw_id,
        )
    return _redirect_or_hx(request, f"/submissions/{raw_id}")


@router.get("/activities/new", response_class=HTMLResponse)
def get_manual_activity_form(
    request: Request,
    from_raw_id: UUID | None = Query(default=None, alias="from"),
    db: Session = Depends(get_db_dep),
    user: CurrentUser = Depends(require_user_dep),
) -> HTMLResponse:
    source_text: str | None = None
    if from_raw_id is not None:
        source_text = ingestion_service.get_raw_text(db, from_raw_id)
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
    form = await request.form()
    form_dict = {k: form.get(k) for k in form}
    source_text = (
        ingestion_service.get_raw_text(db, from_raw_id) if from_raw_id is not None else None
    )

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
                    "activity": edit,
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
                "activity": None,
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

    return _redirect_or_hx(request, f"/activities/{outcome.activity_id}")
