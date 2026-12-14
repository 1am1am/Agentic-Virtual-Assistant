"""Catalogue routes, pagination, and template contexts.

Owner: M6 | Layer: L3 | Status: implementation
Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
Conventions: docs/modules/Frontend_and_User_Interface.md

Routes use shared platform dependencies; context builders can also be used by local tests.
"""

from __future__ import annotations

import logging
import urllib.parse
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import yaml
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BeforeValidator
from sqlalchemy.orm import Session

from app.config import get_settings
from app.contracts.activity import ActivityDTO, ActivitySearchQuery, ActivitySummaryDTO, FieldChange
from app.contracts.common import CurrentUser, Page
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    DRLBasis,
    LLMPurpose,
    ParticipantRole,
    ValueSource,
)
from app.core.deps import get_db, optional_user
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError, NotFoundError
from app.core.templating import templates
from app.core.timeutil import activity_is_ended, now, to_local
from app.core.urls import safe_next
from app.llm import gateway
from app.llm.prompts import PromptError, load_prompt
from app.llm.schema import LLMResult
from app.modules.catalog import service
from app.modules.catalog.search import _can_read_public_history
from app.modules.catalog.summary import CHANGE_SUMMARY_PROMPT_VERSION, generate_change_summary
from app.modules.drl.regulation import get_active_regulation
from app.modules.tracker import service as tracker_service

router = APIRouter()
# Guests may browse: /activities and /activities/{id} (published only). Mounted WITHOUT require_user
# by app/main.py; every other catalog route stays on `router` (login required).
public_router = APIRouter()
_VOCAB = Path(__file__).resolve().parents[3] / "data/vocab"
_CAMPUSES = {
    code: data["name"]
    for code, data in yaml.safe_load((_VOCAB / "campuses.yaml").read_text(encoding="utf-8")).items()
}
_TAGS = yaml.safe_load((_VOCAB / "activity_tags.yaml").read_text(encoding="utf-8"))
_FIELD_LABELS = yaml.safe_load((_VOCAB / "activity_fields.yaml").read_text(encoding="utf-8"))
_LOGGER = logging.getLogger(__name__)


def _generate_summary_text(**kwargs: Any) -> LLMResult[str]:
    try:
        return gateway.generate_text(**kwargs)
    except (LLMUnavailableError, LLMOutputInvalidError):
        raise
    except Exception as exc:
        # Failures initializing the provider or writing its cache/logs must not abort the edit.
        _LOGGER.warning("Optional change summary gateway failed (%s)", type(exc).__name__)
        raise LLMUnavailableError() from exc


def _configured_change_summary(changes: Sequence[FieldChange]) -> str | None:
    if not get_settings().feature_llm_change_summary:
        return None
    try:
        prompt = load_prompt(LLMPurpose.CHANGE_SUMMARY, CHANGE_SUMMARY_PROMPT_VERSION)
        return generate_change_summary(
            changes,
            field_labels=_FIELD_LABELS,
            enabled=True,
            generate_text=_generate_summary_text,
            prompt=prompt,
            llm_errors=(LLMUnavailableError, LLMOutputInvalidError),
        )
    except PromptError:
        _LOGGER.warning("Change summary prompt could not be loaded or rendered")
        return None


PARTICIPANT_ROLE_LABELS: dict[str, str] = {
    ParticipantRole.PARTICIPANT.value: "Người tham gia",
    ParticipantRole.VOLUNTEER.value: "Tình nguyện viên",
    ParticipantRole.ORGANIZER.value: "Ban tổ chức",
    ParticipantRole.COMPETITOR.value: "Thí sinh",
    ParticipantRole.OTHER.value: "Khác",
}


def safe_public_url(url: str | None) -> str | None:
    """Validate that url is a safe external public link (http/https with netloc).

    Returns the original string unchanged if safe, or None if invalid/unsafe.
    Does NOT canonicalize, rewrite, normalize, or perform network requests.
    Rejects schemes like javascript:, data:, file:, control characters, backslashes,
    malformed ports, userinfo-only, or missing host.
    """
    if not isinstance(url, str):
        return None
    # Reject control characters or DEL in ORIGINAL input before parsing or stripping
    if any(ord(c) < 32 or ord(c) == 127 for c in url):
        return None
    # Reject backslashes in URL (prevent authority/path confusion or SSRF/open redirect)
    if "\\" in url:
        return None
    # Reject empty string or unstripped whitespace at edges
    if not url.strip() or url.strip() != url:
        return None

    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None

    # Scheme must be strictly http or https
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    # Must have non-empty netloc
    if not parsed.netloc:
        return None

    # Require actual hostname and valid port; catch expected ValueError only
    try:
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None

    if not hostname:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None

    return url


CatalogStatusFilter = Literal["published", "cancelled", "all"]
CatalogPeriod = Literal["all", "week", "month", "custom"]
_CATALOG_PERIODS = {"week": 7, "month": 30}


def build_pagination_url(
    query: ActivitySearchQuery,
    target_page: int,
    *,
    status_filter: CatalogStatusFilter | None = None,
) -> str:
    """Build relative pagination URL for /activities preserving query parameters.

    - Target page is guarded to page >= 1 (IO-24).
    - Preserves repeated list parameters (formats, campus_codes, tags, category_codes, bases).
    - Replaces 'page' exactly once with target_page.
    - Preserves positive page_size (defaults to 20 if <= 0).
    - Uses urllib.parse.urlencode(doseq=True) to prevent query key smuggling.
    - Returns relative path starting with '/activities'.
    """
    safe_page = max(1, int(target_page))
    page_size = query.page_size if (query.page_size is not None and query.page_size > 0) else 20

    params: list[tuple[str, str]] = []

    if query.text is not None and query.text != "":
        params.append(("text", query.text))
    if query.date_from is not None:
        params.append(("date_from", query.date_from.isoformat()))
    if query.date_to is not None:
        params.append(("date_to", query.date_to.isoformat()))

    for fmt in query.formats:
        val = fmt.value if hasattr(fmt, "value") else str(fmt)
        params.append(("formats", val))

    for campus in query.campus_codes:
        params.append(("campus_codes", str(campus)))

    for tag in query.tags:
        val = tag.value if hasattr(tag, "value") else str(tag)
        params.append(("tags", val))

    for cat in query.category_codes:
        params.append(("category_codes", str(cat)))

    for basis in query.bases:
        val = basis.value if hasattr(basis, "value") else str(basis)
        params.append(("bases", val))

    if query.registration_open_only:
        params.append(("registration_open_only", "true"))
    if query.include_past:
        params.append(("include_past", "true"))
    if status_filter is not None:
        params.append(("status", status_filter))
    elif query.include_cancelled:
        params.append(("include_cancelled", "true"))

    params.append(("page_size", str(page_size)))
    params.append(("page", str(safe_page)))

    query_str = urllib.parse.urlencode(params, doseq=True)
    return f"/activities?{query_str}"


def build_catalog_list_context(
    page_data: Page[ActivitySummaryDTO],
    query: ActivitySearchQuery,
    *,
    format_options: Sequence[tuple[str, str]] | None = None,
    campus_options: Sequence[tuple[str, str]] | None = None,
    tag_options: Sequence[tuple[str, str]] | None = None,
    category_options: Sequence[tuple[str, str]] | None = None,
    basis_options: Sequence[tuple[str, str]] | None = None,
    m5_available: bool = False,
    status_filter: CatalogStatusFilter | None = None,
    invalid_date_range: bool = False,
    today: date | None = None,
) -> dict[str, Any]:
    """Pure context helper for catalog list page (catalog/list.html).

    Accepts real Page[ActivitySummaryDTO], ActivitySearchQuery, and explicit injected
    vocabulary options. No hidden DB, network, file, clock, or session access.
    """
    total = max(0, page_data.total)
    safe_page = max(1, page_data.page)
    safe_page_size = page_data.page_size if page_data.page_size > 0 else 20
    total_pages = max(1, (total + safe_page_size - 1) // safe_page_size) if total > 0 else 1

    has_previous = safe_page > 1
    has_next = safe_page < total_pages
    previous_url = (
        build_pagination_url(query, safe_page - 1, status_filter=status_filter)
        if has_previous
        else None
    )
    next_url = (
        build_pagination_url(query, safe_page + 1, status_filter=status_filter)
        if has_next
        else None
    )

    # The result set can shrink between the count and the page query.
    is_stale_page = total > 0 and not page_data.items
    recovery_url = (
        build_pagination_url(query, 1, status_filter=status_filter) if is_stale_page else None
    )

    default_format_options = [
        ("offline", "Trực tiếp"),
        ("online", "Trực tuyến"),
        ("hybrid", "Kết hợp"),
    ]
    default_basis_options = [
        ("explicit", "Từ thông báo"),
        ("estimated", "Ước tính"),
    ]

    selected_formats = {f.value if hasattr(f, "value") else str(f) for f in query.formats}
    selected_campuses = set(str(c) for c in query.campus_codes)
    selected_tags = {t.value if hasattr(t, "value") else str(t) for t in query.tags}
    selected_categories = set(str(c) for c in query.category_codes)
    selected_bases = {b.value if hasattr(b, "value") else str(b) for b in query.bases}

    period = "custom" if query.date_from or query.date_to else "all"
    if today is not None and query.date_from == today:
        for key, days in _CATALOG_PERIODS.items():
            if query.date_to == today + timedelta(days=days - 1):
                period = key
                break
    campus_values = list(query.campus_codes)
    campus = campus_values[0] if len(campus_values) == 1 else "multiple" if campus_values else ""
    quick_preserve = urllib.parse.parse_qsl(
        urllib.parse.urlsplit(build_pagination_url(query, 1, status_filter=status_filter)).query
    )
    quick_tag_groups = [
        ("Tất cả", []),
        (
            "Học thuật",
            [
                ActivityTag.ACADEMIC_SEMINAR,
                ActivityTag.WORKSHOP_SKILLS,
                ActivityTag.COMPETITION_ACADEMIC,
            ],
        ),
        ("Tình nguyện", [ActivityTag.VOLUNTEER, ActivityTag.COMMUNITY_SERVICE]),
    ]
    quick_tag_filters = [
        (
            label,
            build_pagination_url(
                query.model_copy(update={"tags": tags}), 1, status_filter=status_filter
            ),
            set(tags) == selected_tags,
        )
        for label, tags in quick_tag_groups
    ]

    advanced_filters_active = bool(
        invalid_date_range
        or period == "custom"
        or selected_formats
        or campus == "multiple"
        or selected_categories
        or selected_bases
        or selected_tags
        or query.text
        or query.registration_open_only
        or query.include_past
        or query.include_cancelled
        or status_filter == "cancelled"
    )

    pagination_params: dict[str, Any] = {
        "text": query.text,
        "date_from": query.date_from.isoformat() if query.date_from else None,
        "date_to": query.date_to.isoformat() if query.date_to else None,
        "formats": sorted(selected_formats),
        "campus_codes": sorted(selected_campuses),
        "tags": sorted(selected_tags),
        "category_codes": sorted(selected_categories),
        "bases": sorted(selected_bases),
        "registration_open_only": "true" if query.registration_open_only else None,
        "include_past": "true" if query.include_past else None,
        "status": status_filter,
        "include_cancelled": "true"
        if (status_filter is None and query.include_cancelled)
        else None,
        "page_size": safe_page_size,
    }

    return {
        "page_data": page_data,
        "query": query,
        "pagination_params": pagination_params,
        "quick_tag_filters": quick_tag_filters,
        "quick_preserve": [(k, v) for k, v in quick_preserve if k not in {"text", "page"}],
        "catalog_period": period,
        "catalog_campus": campus,
        "advanced_filters_active": advanced_filters_active,
        "invalid_date_range": invalid_date_range,
        "status_filter": status_filter or ("all" if query.include_cancelled else "published"),
        "items": list(page_data.items),
        "total": total,
        "page": safe_page,
        "page_size": safe_page_size,
        "total_pages": total_pages,
        "has_previous": has_previous,
        "has_next": has_next,
        "previous_url": previous_url,
        "next_url": next_url,
        "recovery_url": recovery_url,
        "past_toggle_url": build_pagination_url(
            query.model_copy(update={"include_past": not query.include_past}),
            1,
            status_filter=status_filter,
        ),
        "is_stale_page": is_stale_page,
        "reset_url": "/activities",
        "m5_available": bool(m5_available),
        "format_options": list(
            format_options if format_options is not None else default_format_options
        ),
        "campus_options": list(campus_options or []),
        "tag_options": list(tag_options or []),
        "category_options": list(category_options or []),
        "basis_options": list(
            basis_options if basis_options is not None else default_basis_options
        ),
        "selected_formats": selected_formats,
        "selected_campuses": selected_campuses,
        "selected_tags": selected_tags,
        "selected_categories": selected_categories,
        "selected_bases": selected_bases,
        "safe_public_url": safe_public_url,
    }


_SAFE_BACK_LABELS: dict[str, str] = {
    "/submissions": "Bài viết của tôi",
    "/tracker": "Theo dõi",
    "/calendar": "Lịch hoạt động",
    "/recommendations": "Gợi ý cho bạn",
}
_MAX_SUBMISSIONS_BACK_PAGE = 200


def _safe_submission_back_url(back: str | None) -> str | None:
    """Allow only safe internal back paths (/submissions, /tracker, /calendar, /recommendations)."""
    if not back or not back.startswith("/") or back.startswith("//"):
        return None
    parts = urllib.parse.urlsplit(back)
    if not parts.scheme and not parts.netloc and not parts.fragment:
        if parts.path == "/submissions":
            if not parts.query:
                return "/submissions"
            params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
            if set(params.keys()) == {"page"} and len(params["page"]) == 1:
                raw_page = params["page"][0]
                if raw_page.isdigit():
                    page_num = int(raw_page)
                    if 1 <= page_num <= _MAX_SUBMISSIONS_BACK_PAGE:
                        return f"/submissions?page={page_num}" if page_num > 1 else "/submissions"
            return None
        if parts.path == "/tracker":
            if not parts.query:
                return "/tracker"
            params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
            if set(params.keys()) <= {"tab", "page"}:
                safe_params: list[tuple[str, str]] = []
                if "tab" in params:
                    if len(params["tab"]) != 1 or params["tab"][0] not in {
                        "all",
                        "upcoming",
                        "action_needed",
                        "history",
                        "saved",
                        "attended",
                    }:
                        return None
                    if params["tab"][0] != "all":
                        safe_params.append(("tab", params["tab"][0]))
                if "page" in params:
                    if len(params["page"]) != 1 or not params["page"][0].isdigit():
                        return None
                    pnum = int(params["page"][0])
                    if not (1 <= pnum <= 500):
                        return None
                    if pnum > 1:
                        safe_params.append(("page", str(pnum)))
                return (
                    f"/tracker?{urllib.parse.urlencode(safe_params)}" if safe_params else "/tracker"
                )
            return None
    candidate = safe_next(back, "")
    if candidate.startswith("/submissions/") or candidate in _SAFE_BACK_LABELS:
        return candidate
    return None


def _safe_back_label(safe_back: str | None) -> str | None:
    if not safe_back:
        return None
    if safe_back in _SAFE_BACK_LABELS:
        return _SAFE_BACK_LABELS[safe_back]
    if safe_back.startswith("/submissions?page="):
        return _SAFE_BACK_LABELS["/submissions"]
    if safe_back.startswith("/tracker?"):
        return _SAFE_BACK_LABELS["/tracker"]
    return None


def build_catalog_detail_context(
    activity: ActivityDTO,
    *,
    field_labels: Mapping[ActivityField | str, str] | None = None,
    campus_names: Mapping[str, str] | None = None,
    tag_labels: Mapping[str, str] | None = None,
    role_labels: Mapping[str, str] | None = None,
    back_url: str | None = None,
) -> dict[str, Any]:
    """Pure context helper for activity detail page (catalog/detail.html).

    Accepts real ActivityDTO and explicit injected vocabularies.
    Strips raw submitter/actor IDs from exposed context to preserve privacy.
    Preserves actual order and duplicate source URLs.
    """
    safe_reg = safe_public_url(activity.registration_url) if activity.registration_url else None
    safe_canonical = safe_public_url(activity.canonical_url) if activity.canonical_url else None

    source_link_items: list[tuple[str, str | None]] = []
    if activity.source_urls:
        for raw_url in activity.source_urls:
            source_link_items.append((raw_url, safe_public_url(raw_url)))

    # Normalize field sources to ensure both StrEnum and string lookups work reliably
    normalized_field_sources: dict[str, ValueSource] = {}
    if activity.field_sources:
        for k, v in activity.field_sources.items():
            key_str = k.value if hasattr(k, "value") else str(k)
            normalized_field_sources[key_str] = v

    normalized_field_evidence: dict[str, str] = {}
    if activity.field_evidence:
        for k, evid in activity.field_evidence.items():
            key_str = k.value if hasattr(k, "value") else str(k)
            normalized_field_evidence[key_str] = evid

    now_utc = now()
    registration_closed = bool(
        activity.registration_deadline is not None and activity.registration_deadline < now_utc
    )
    activity_ended = activity_is_ended(activity, now_utc)

    safe_back = _safe_submission_back_url(back_url)
    return {
        "activity": activity,
        "show_public_history": _can_read_public_history(activity.status),
        "registration_closed": registration_closed,
        "activity_ended": activity_ended,
        "safe_registration_url": safe_reg,
        "safe_canonical_url": safe_canonical,
        "source_link_items": source_link_items,
        "field_sources": normalized_field_sources,
        "field_evidence": normalized_field_evidence,
        "field_labels": dict(field_labels) if field_labels is not None else {},
        "campus_names": dict(campus_names) if campus_names is not None else {},
        "tag_labels": dict(tag_labels) if tag_labels is not None else {},
        "role_labels": dict(role_labels)
        if role_labels is not None
        else dict(PARTICIPANT_ROLE_LABELS),
        "safe_public_url": safe_public_url,
        "back_url": safe_back,
        "back_label": _safe_back_label(safe_back),
    }


def _empty_date_as_none(value: object) -> object:
    return None if value == "" else value


_OptionalFilterDate = Annotated[date | None, BeforeValidator(_empty_date_as_none)]


@public_router.get("/activities", response_class=HTMLResponse)
def catalog_list(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[CurrentUser | None, Depends(optional_user)],
    text: str | None = None,
    date_from: _OptionalFilterDate = None,
    date_to: _OptionalFilterDate = None,
    period: CatalogPeriod | None = None,
    campus: str | None = None,
    formats: Annotated[list[ActivityFormat] | None, Query()] = None,
    campus_codes: Annotated[list[str] | None, Query()] = None,
    tags: Annotated[list[ActivityTag] | None, Query()] = None,
    category_codes: Annotated[list[str] | None, Query()] = None,
    bases: Annotated[list[DRLBasis] | None, Query()] = None,
    registration_open_only: bool = False,
    include_past: bool = False,
    status: CatalogStatusFilter = "published",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 20,
) -> HTMLResponse:
    """Render the catalogue using shared SQL search and the active regulation."""
    today = to_local(now()).date()
    if period == "all":
        date_from = date_to = None
    elif period in ("week", "month"):
        date_from = today
        date_to = today + timedelta(days=_CATALOG_PERIODS[period] - 1)
    if campus is not None and campus != "multiple":
        campus_codes = [campus] if campus in _CAMPUSES else []
    query = ActivitySearchQuery(
        text=text,
        date_from=date_from,
        date_to=date_to,
        formats=formats or [],
        campus_codes=campus_codes or [],
        tags=tags or [],
        category_codes=category_codes or [],
        bases=bases or [],
        registration_open_only=registration_open_only,
        include_past=include_past,
        include_cancelled=status == "all",
        page=page,
        page_size=page_size,
    )
    invalid_date_range = date_from is not None and date_to is not None and date_from > date_to
    if invalid_date_range:
        result = Page[ActivitySummaryDTO](items=[], total=0, page=page, page_size=page_size)
    else:
        result = service._search_activities(
            db,
            query,
            cancelled_only=status == "cancelled",
            group_by_status=True,
            overlap_dates=True,
        )
    active = get_active_regulation(db)
    context = build_catalog_list_context(
        result,
        query,
        campus_options=tuple(_CAMPUSES.items()),
        tag_options=tuple(_TAGS.items()),
        category_options=[(item.code, item.name) for item in active.categories] if active else (),
        m5_available=active is not None,
        status_filter=status,
        invalid_date_range=invalid_date_range,
        today=today,
    )
    context["bookmarks"] = (
        {
            p.activity.id: p
            for p in tracker_service.list_participations(db, _user.id)
            if not tracker_service.is_removed_bookmark(p)
        }
        if _user is not None
        else {}
    )
    return templates.TemplateResponse(
        request, "catalog/list.html", context, status_code=422 if invalid_date_range else 200
    )


@public_router.get("/activities/{activity_id:uuid}", response_class=HTMLResponse)
def catalog_detail(
    request: Request,
    activity_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[CurrentUser | None, Depends(optional_user)],
    back: str | None = None,
    admin_done: str | None = None,
) -> HTMLResponse:
    """Render activity detail with the moderation visibility exception for admins.

    A guest (no login) sees published activities only; the personal panels (track, conflicts, ĐRL,
    for me, feedback, history) are replaced by a login prompt.
    """
    try:
        activity = service.get_activity(
            db, activity_id, viewer_user_id=user.id if user is not None else None
        )
    except NotFoundError:
        if user is None or getattr(request.state, "user_role", None) != "admin":
            raise
        activity = service.get_activity_for_admin(db, activity_id)
        if activity.status != ActivityStatus.PENDING_REVIEW:
            raise
    context = build_catalog_detail_context(
        activity,
        field_labels=_FIELD_LABELS,
        campus_names=_CAMPUSES,
        tag_labels=_TAGS,
        back_url=back,
    )
    context["guest"] = user is None
    if user is not None and getattr(request.state, "user_role", None) == "admin":
        if admin_done in {"saved", "unchanged"}:
            message = (
                "Đã lưu chỉnh sửa cho hoạt động."
                if admin_done == "saved"
                else "Thông tin bài đăng đã khớp với biểu mẫu."
            )
        elif admin_done in {"approved", "cancel", "postpone", "resume", "reschedule"}:
            message = "Đã cập nhật trạng thái hoạt động."
        else:
            message = None
        if message:
            context["flash_messages"] = [{"level": "success", "text": message}]
    return templates.TemplateResponse(request, "catalog/detail.html", context)


@router.get("/partials/revisions/{activity_id:uuid}", response_class=HTMLResponse)
def catalog_revisions(
    request: Request, activity_id: UUID, db: Annotated[Session, Depends(get_db)]
) -> HTMLResponse:
    """Render the recent history of an activity visible through the public history service."""
    revisions = service.recent_public_revisions(db, activity_id)
    return templates.TemplateResponse(
        request, "catalog/revisions.html", {"revisions": revisions, "field_labels": _FIELD_LABELS}
    )
