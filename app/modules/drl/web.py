"""/regulation (M4); /dashboard, ĐRL panel, score and target forms (M5).

Owner: M4 + M5 | Layer: L4 | Status: implemented (T4.7 + T5.6 + T5.7)
Routes and partials of this module. Edge layer: may call any module's service.py.
"""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

import app.modules.catalog.service as catalog_service
import app.modules.drl.regulation as regulation_mod
import app.modules.ingestion.service as ingestion_service
import app.modules.profile.service as profile_service
import app.modules.tracker.service as tracker_service
from app.contracts.common import CurrentUser
from app.contracts.drl import CategoryDTO, RegulationDTO, RuleDTO, ScoreEntryDTO, ScoreSummary
from app.contracts.enums import ActivityField, ScoreSource, ScoreStage, TermScope, ValueSource
from app.core import timeutil
from app.core.deps import get_db, require_admin, require_user
from app.core.errors import AppError, ValidationError
from app.core.templating import templates
from app.modules.drl.evaluation import get_current_evaluation
from app.modules.drl.scores import (
    add_score_entry,
    delete_score_entry,
    get_admin_drl_confirmation_stats,
    get_score_summary,
    list_score_entries,
    reset_term_scores,
    score_term_ids,
    set_target,
    update_score_entry,
)

SHORT_CATEGORY_NAMES: dict[str, str] = {
    "C1": "Nội quy và pháp luật",
    "C2": "Trách nhiệm học tập",
    "C3": "Hoạt động chính trị – xã hội",
    "C4": "Trách nhiệm với cộng đồng",
    "C5": "Công tác tập thể, thành tích",
}
_SEMESTER_OPTIONS: list[tuple[str, str]] = [
    ("HK1", "Học kỳ 1"),
    ("HK2", "Học kỳ 2"),
    ("HK3", "Học kỳ 3"),
]

router = APIRouter(tags=["drl"])


def _get_active_regulation(db: Session) -> RegulationDTO | None:
    get_active = getattr(regulation_mod, "get_active_regulation", None)
    if not callable(get_active):
        return None
    return get_active(db)


def _resolve_term_id(db: Session, term_id: UUID | None) -> UUID:
    if term_id is not None:
        return term_id
    return profile_service.get_current_term(db).id


def _score_status_label(entry: ScoreEntryDTO) -> str:
    if entry.source_type == ScoreSource.OFFICIAL:
        return "Đã xác nhận"
    if entry.source_type == ScoreSource.SELF_REPORTED:
        return "Tự nhập"
    if entry.stage == ScoreStage.ATTENDED:
        return "Ước tính (Đã tham gia)"
    if entry.stage == ScoreStage.PLANNED:
        return "Ước tính (Tiềm năng)"
    return "Ước tính"


def _score_points_label(entry: ScoreEntryDTO) -> str:
    if entry.points_max is not None and entry.points_max > entry.points:
        return f"+{_format_number(entry.points)}–{_format_number(entry.points_max)}"
    return f"+{_format_number(entry.points)}"


def _build_score_history(
    db: Session,
    user_id: UUID,
    entries: list[ScoreEntryDTO],
    category_names: dict[str, str],
) -> list[dict[str, object]]:
    """Build score history rows (newest first) linked to participation activities when available."""
    participation_map: dict[UUID, tuple[UUID, str]] = {}
    if any(e.participation_id is not None for e in entries):
        list_parts = getattr(tracker_service, "list_participations", None)
        if callable(list_parts):
            for p in list_parts(db, user_id):
                participation_map[p.id] = (p.activity.id, p.activity.title)

    history_rows: list[dict[str, object]] = []
    for entry in reversed(entries):
        act_info = participation_map.get(entry.participation_id) if entry.participation_id else None
        history_rows.append(
            {
                "entry": entry,
                "category_name": category_names.get(entry.category_code, entry.category_code),
                "status_label": _score_status_label(entry),
                "points_label": _score_points_label(entry),
                "activity_id": act_info[0] if act_info else None,
                "activity_title": act_info[1] if act_info else None,
            }
        )
    return history_rows


def _group_contributors_by_category(
    history_rows: list[dict[str, object]],
) -> dict[str, list[dict[str, object]]]:
    """Group non-superseded score rows by category code so each category lists its contributors."""
    grouped: dict[str, list[dict[str, object]]] = {}
    for row in history_rows:
        entry = row["entry"]
        assert isinstance(entry, ScoreEntryDTO)
        if entry.superseded:
            continue
        grouped.setdefault(entry.category_code, []).append(row)
    return grouped


def _score_form_context(
    db: Session,
    user_id: UUID,
    term_id: UUID,
    *,
    error_vi: str | None = None,
    selected_category_code: str | None = None,
    entered_points: float | None = None,
    selected_source_type: ScoreSource | None = None,
    entered_note: str | None = None,
) -> dict[str, object]:
    reg = _get_active_regulation(db)
    entries: list[ScoreEntryDTO] = list_score_entries(db, user_id, term_id) if reg else []
    categories = reg.categories if reg else []
    category_names = {c.code: c.name for c in categories}
    history_rows = _build_score_history(db, user_id, entries, category_names)

    return {
        "term_id": term_id,
        "categories": categories,
        "category_names": category_names,
        "entries": entries,
        "history_rows": history_rows,
        "error_vi": error_vi,
        "selected_category_code": selected_category_code,
        "entered_points": entered_points,
        "selected_source_type": selected_source_type.value if selected_source_type else None,
        "entered_note": entered_note,
    }


def _format_number(value: float) -> str:
    return f"{value:g}"


def _format_rule_points(rule: RuleDTO) -> str:
    if rule.points_min is None and rule.points_max is None:
        return "Chưa rõ"
    if rule.points_min is not None and rule.points_max is not None:
        if rule.points_min == rule.points_max:
            return f"{_format_number(rule.points_min)} điểm"
        return f"{_format_number(rule.points_min)}–{_format_number(rule.points_max)} điểm"
    single = rule.points_min if rule.points_min is not None else rule.points_max
    assert single is not None
    return f"{_format_number(single)} điểm"


def _regulation_page_context(
    user: CurrentUser,
    reg: RegulationDTO | None,
) -> dict[str, object]:
    if reg is None:
        return {
            "user": user,
            "active_regulation": None,
            "term_scope_label": None,
            "category_sections": [],
            "category_sum": 0.0,
        }

    ordered_categories: list[CategoryDTO] = sorted(reg.categories, key=lambda c: c.position)
    rules_by_cat: dict[str, list[dict[str, object]]] = {c.code: [] for c in ordered_categories}
    for rule in sorted(reg.rules, key=lambda r: (r.category_code, r.code)):
        rules_by_cat.setdefault(rule.category_code, []).append(
            {
                "code": rule.code,
                "description": rule.description,
                "points_label": _format_rule_points(rule),
                "is_unknown_points": rule.points_min is None and rule.points_max is None,
                "per_term_cap": (
                    f"Tối đa {_format_number(rule.per_term_cap)} điểm/kỳ"
                    if rule.per_term_cap is not None
                    else None
                ),
                "citation": rule.citation,
                "source_text": rule.source_text,
            }
        )

    sections = [
        {"category": cat, "rules": rules_by_cat.get(cat.code, [])} for cat in ordered_categories
    ]
    term_scope_label = "Theo học kỳ" if reg.term_scope == TermScope.SEMESTER else "Theo năm học"
    return {
        "user": user,
        "active_regulation": reg,
        "term_scope_label": term_scope_label,
        "category_sections": sections,
        "category_sum": sum(c.max_points for c in ordered_categories),
    }


@router.get("/regulation", response_class=HTMLResponse)
def regulation_page(
    request: Request,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the active ĐRL regulation page with categories, rules and citations (T4.7)."""
    reg = _get_active_regulation(db)
    return templates.TemplateResponse(
        request,
        "drl/regulation.html",
        _regulation_page_context(user, reg),
    )


@router.get("/partials/drl-panel/{activity_id}", response_class=HTMLResponse)
def drl_panel_partial(
    request: Request,
    activity_id: UUID,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the ĐRL evaluation panel partial for an activity detail page (DRL-04)."""
    activity = catalog_service.get_activity(db, activity_id, viewer_user_id=user.id)
    evaluation = get_current_evaluation(db, activity_id)
    has_regulation = evaluation is not None or _get_active_regulation(db) is not None
    user_confirmed_explicit = (
        activity.field_sources.get(ActivityField.EXPLICIT_DRL) == ValueSource.USER
    )
    return templates.TemplateResponse(
        request,
        "components/drl_panel.html",
        {
            "activity": activity,
            "evaluation": evaluation,
            "has_regulation": has_regulation,
            "user_confirmed_explicit": user_confirmed_explicit,
        },
    )


def _dashboard_years(request: Request, db: Session, user_id: UUID) -> list[str]:
    today = timeutil.to_local(timeutil.now()).date()
    created_at = getattr(request.state, "account_created_at", None)
    joined = timeutil.to_local(created_at).date() if created_at else today
    return profile_service.list_academic_years(
        db, joined, today, score_term_ids(db, user_id), user_id=user_id
    )


@router.post("/dashboard/term")
def select_dashboard_term(
    request: Request,
    semester: str = Form(...),
    academic_year: str = Form(...),
    _user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db, scope="function"),
) -> RedirectResponse:
    """Open a score ledger without changing the active semester for other pages."""
    if academic_year not in _dashboard_years(request, db, _user.id):
        raise ValidationError("Hãy chọn một năm học trong danh sách.")
    term = profile_service.get_or_create_term_by_period(db, semester, academic_year)
    return RedirectResponse(f"/dashboard?term_id={term.id}", status_code=303)


SCORE_HISTORY_PAGE_SIZE = 15


@router.get("/dashboard", response_class=HTMLResponse)
def drl_dashboard(
    request: Request,
    semester: str | None = Query(default=None),
    academic_year: str | None = Query(default=None),
    term_id: UUID | None = Query(default=None),
    history_page: int = Query(default=1, ge=1),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the student's ĐRL score dashboard for a term (PRO-02, PRO-03, TRK-02)."""
    error_vi: str | None = None
    if term_id is None and semester and academic_year:
        term_dto = profile_service.find_term_by_period(db, semester, academic_year)
        if not term_dto:
            raise ValidationError("Chưa có bảng điểm cho học kỳ này.")
        resolved_term_id = term_dto.id
    else:
        resolved_term_id = _resolve_term_id(db, term_id)
        term_dto = profile_service.get_term_by_id(db, resolved_term_id)

    today = timeutil.to_local(timeutil.now()).date()
    selected_semester, selected_academic_year = profile_service.parse_term_code(
        getattr(term_dto, "code", "") or "",
        fallback_day=term_dto.start_date if term_dto else today,
    )
    academic_year_options = _dashboard_years(request, db, user.id)
    if term_dto and selected_academic_year not in academic_year_options:
        raise ValidationError("Hãy chọn một năm học trong danh sách.")

    reg = _get_active_regulation(db)
    summary: ScoreSummary | None = None
    entries: list[ScoreEntryDTO] = []

    if reg is None:
        error_vi = "Chưa có quy định ĐRL được kích hoạt."
    else:
        summary = get_score_summary(db, user.id, resolved_term_id)
        entries = list_score_entries(db, user.id, resolved_term_id)

    categories = reg.categories if reg else []
    category_names = {c.code: c.name for c in categories}
    all_history_rows = _build_score_history(db, user.id, entries, category_names)
    history_total = len(all_history_rows)
    total_history_pages = max(
        1, (history_total + SCORE_HISTORY_PAGE_SIZE - 1) // SCORE_HISTORY_PAGE_SIZE
    )
    current_history_page = min(history_page, total_history_pages)
    start = (current_history_page - 1) * SCORE_HISTORY_PAGE_SIZE
    paged_history_rows = all_history_rows[start : start + SCORE_HISTORY_PAGE_SIZE]
    history_pagination_params: dict[str, object] = {}
    if term_id is not None:
        history_pagination_params["term_id"] = str(term_id)
    elif semester and academic_year:
        history_pagination_params["semester"] = semester
        history_pagination_params["academic_year"] = academic_year
    return templates.TemplateResponse(
        request,
        "drl/dashboard.html",
        {
            "user": user,
            "term_id": resolved_term_id,
            "selected_semester": selected_semester,
            "selected_academic_year": selected_academic_year,
            "semester_options": _SEMESTER_OPTIONS,
            "academic_year_options": academic_year_options,
            "regulation": reg,
            "summary": summary,
            "entries": entries,
            "history_rows": paged_history_rows,
            "history_total": history_total,
            "history_pagination": {
                "total": history_total,
                "page": current_history_page,
                "page_size": SCORE_HISTORY_PAGE_SIZE,
            },
            "history_pagination_params": history_pagination_params,
            "category_contributors": _group_contributors_by_category(all_history_rows),
            "categories": categories,
            "category_names": category_names,
            "short_category_names": SHORT_CATEGORY_NAMES,
            "error_vi": error_vi,
        },
    )


@router.get("/partials/score-form", response_class=HTMLResponse)
def score_form_partial(
    request: Request,
    term_id: UUID | None = Query(default=None),
    next: str | None = Query(default=None),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the score-entry form partial (dashboard & onboarding step 2)."""
    resolved_term_id = _resolve_term_id(db, term_id)
    ctx = _score_form_context(db, user.id, resolved_term_id)
    if next is not None:
        summary = get_score_summary(db, user.id, resolved_term_id)
        ctx["include_target"] = True
        ctx["target_total"] = summary.target_total
    return templates.TemplateResponse(request, "components/score_form.html", ctx)


@router.post("/scores", response_class=HTMLResponse)
def create_score_entry(
    request: Request,
    term_id: UUID = Form(...),
    category_code: str = Form(...),
    points: float = Form(...),
    source_type: ScoreSource = Form(ScoreSource.SELF_REPORTED),
    note: str | None = Form(default=None),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db, scope="function"),
) -> HTMLResponse:
    """Add a self-reported or official score entry and trigger HTMX refresh."""
    try:
        add_score_entry(db, user.id, term_id, category_code, points, source_type, note)
    except AppError as exc:
        ctx = _score_form_context(
            db,
            user.id,
            term_id,
            error_vi=exc.message_vi,
            selected_category_code=category_code,
            entered_points=points,
            selected_source_type=source_type,
            entered_note=note,
        )
        return templates.TemplateResponse(
            request, "components/score_form.html", ctx, status_code=exc.status
        )
    ctx = _score_form_context(db, user.id, term_id)
    return templates.TemplateResponse(
        request,
        "components/score_form.html",
        ctx,
        headers={"HX-Trigger": "scoresSaved"},
    )


@router.post("/scores/reset")
def reset_scores(
    term_id: UUID = Form(...),
    semester: str | None = Form(default=None),
    academic_year: str | None = Form(default=None),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Delete all user-entered ĐRL scores for the selected term and redirect back."""
    reset_term_scores(db, user.id, term_id)
    if semester and academic_year:
        query = urlencode({"semester": semester, "academic_year": academic_year})
        url = f"/dashboard?{query}"
    else:
        url = f"/dashboard?term_id={term_id}"
    return RedirectResponse(url, status_code=303)


@router.post("/scores/{entry_id}", response_class=HTMLResponse)
def edit_score_entry(
    request: Request,
    entry_id: UUID,
    term_id: UUID = Form(...),
    points: float = Form(...),
    note: str | None = Form(default=None),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db, scope="function"),
) -> HTMLResponse:
    """Update an existing score entry and trigger HTMX refresh."""
    try:
        update_score_entry(db, user.id, entry_id, points, note)
    except AppError as exc:
        ctx = _score_form_context(db, user.id, term_id, error_vi=exc.message_vi)
        return templates.TemplateResponse(
            request, "components/score_form.html", ctx, status_code=exc.status
        )
    ctx = _score_form_context(db, user.id, term_id)
    return templates.TemplateResponse(
        request,
        "components/score_form.html",
        ctx,
        headers={"HX-Trigger": "scoresSaved"},
    )


@router.post("/scores/{entry_id}/delete", response_class=HTMLResponse)
def remove_score_entry(
    request: Request,
    entry_id: UUID,
    term_id: UUID = Form(...),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db, scope="function"),
) -> HTMLResponse:
    """Delete a score entry and trigger HTMX refresh."""
    try:
        delete_score_entry(db, user.id, entry_id)
    except AppError as exc:
        ctx = _score_form_context(db, user.id, term_id, error_vi=exc.message_vi)
        return templates.TemplateResponse(
            request, "components/score_form.html", ctx, status_code=exc.status
        )
    ctx = _score_form_context(db, user.id, term_id)
    return templates.TemplateResponse(
        request,
        "components/score_form.html",
        ctx,
        headers={"HX-Trigger": "scoresSaved"},
    )


@router.post("/target", response_class=HTMLResponse)
def update_target(
    request: Request,
    term_id: UUID = Form(...),
    target_total: float = Form(...),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db, scope="function"),
) -> HTMLResponse:
    """Save the student's ĐRL target for the term and trigger HTMX refresh."""
    try:
        set_target(db, user.id, term_id, target_total)
    except AppError as exc:
        return templates.TemplateResponse(
            request,
            "components/target_form.html",
            {"term_id": term_id, "target_total": target_total, "error_vi": exc.message_vi},
            status_code=exc.status,
        )
    return templates.TemplateResponse(
        request,
        "components/target_form.html",
        {"term_id": term_id, "target_total": target_total, "saved": True, "error_vi": None},
        headers={"HX-Trigger": "targetSaved"},
    )


@router.get("/admin/analytics", response_class=HTMLResponse)
def admin_analytics(
    request: Request,
    _admin: CurrentUser = Depends(require_admin),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render ingestion funnel, 14-day trend, and ĐRL distribution for the admin dashboard."""
    days = 14
    ing = ingestion_service.get_ingestion_analytics(db, days=days)
    cat = catalog_service.get_catalog_analytics(db, days=days)
    drl = get_admin_drl_confirmation_stats(db)
    reg = _get_active_regulation(db)

    total_posts: int = ing["total_posts"]  # type: ignore[assignment]
    valid_total: int = cat["valid_total"]  # type: ignore[assignment]
    filtered_out = max(0, total_posts - valid_total)
    valid_pct = round(valid_total * 100 / total_posts) if total_posts > 0 else 0

    start_day = ing["start_day"]
    daily_posts = ing["daily_posts"]
    daily_valid = cat["daily_valid"]
    ingestion_trend = []
    max_day = 1
    for offset in range(days):
        day = start_day + timedelta(days=offset)  # type: ignore[operator]
        posts_cnt = daily_posts.get(day, 0)  # type: ignore[attr-defined]
        valid_cnt = daily_valid.get(day, 0)  # type: ignore[attr-defined]
        max_day = max(max_day, posts_cnt, valid_cnt)
        ingestion_trend.append(
            {
                "label": day.strftime("%d/%m"),
                "posts": posts_cnt,
                "activities": valid_cnt,
            }
        )
    for item in ingestion_trend:
        item["posts_pct"] = round(item["posts"] * 100 / max_day)
        item["activities_pct"] = round(item["activities"] * 100 / max_day)

    act_by_cat: dict[str, int] = cat["category_counts"]  # type: ignore[assignment]
    conf_by_cat: dict[str, int] = drl["by_category"]  # type: ignore[assignment]
    categories = sorted(reg.categories, key=lambda c: c.position) if reg else []
    max_cat = max((act_by_cat.get(c.code, 0) for c in categories), default=1) or 1
    drl_categories = [
        {
            "code": c.code,
            "name": c.name,
            "activities": act_by_cat.get(c.code, 0),
            "confirmed": conf_by_cat.get(c.code, 0),
            "pct": round(act_by_cat.get(c.code, 0) * 100 / max_cat),
        }
        for c in categories
    ]

    return templates.TemplateResponse(
        request,
        "admin/_analytics.html",
        {
            "funnel": {
                "total_posts": total_posts,
                "valid_activities": valid_total,
                "filtered_out": filtered_out,
                "valid_pct": valid_pct,
                "published_total": cat["published_total"],
                "rejected_total": cat["rejected_total"],
            },
            "ingestion_trend": ingestion_trend,
            "drl_categories": drl_categories,
            "confirmed_total": drl["confirmed_count"],
        },
    )
