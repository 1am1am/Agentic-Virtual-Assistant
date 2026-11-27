"""/regulation (M4); /dashboard, ĐRL panel, score and target forms (M5).

Owner: M4 + M5 | Layer: L4 | Status: implemented (T4.7 + T5.6 + T5.7)
Routes and partials of this module. Edge layer: may call any module's service.py.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

import app.modules.catalog.service as catalog_service
import app.modules.drl.regulation as regulation_mod
import app.modules.profile.service as profile_service
from app.contracts.common import CurrentUser
from app.contracts.drl import CategoryDTO, RegulationDTO, RuleDTO, ScoreEntryDTO, ScoreSummary
from app.contracts.enums import ActivityField, ScoreSource, TermScope, ValueSource
from app.core.deps import get_db, require_user
from app.core.errors import AppError
from app.core.templating import templates
from app.modules.drl.evaluation import get_current_evaluation
from app.modules.drl.scores import (
    add_score_entry,
    delete_score_entry,
    get_score_summary,
    list_score_entries,
    set_target,
    update_score_entry,
)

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
    return {
        "term_id": term_id,
        "categories": categories,
        "category_names": {c.code: c.name for c in categories},
        "entries": entries,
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


@router.get("/dashboard", response_class=HTMLResponse)
def drl_dashboard(
    request: Request,
    term_id: UUID | None = Query(default=None),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the student's ĐRL score dashboard for a term (PRO-02, PRO-03, TRK-02)."""
    resolved_term_id = _resolve_term_id(db, term_id)
    reg = _get_active_regulation(db)
    summary: ScoreSummary | None = None
    entries: list[ScoreEntryDTO] = []
    error_vi: str | None = None

    if reg is None:
        error_vi = "Chưa có quy định ĐRL được kích hoạt."
    else:
        summary = get_score_summary(db, user.id, resolved_term_id)
        entries = list_score_entries(db, user.id, resolved_term_id)

    categories = reg.categories if reg else []
    return templates.TemplateResponse(
        request,
        "drl/dashboard.html",
        {
            "user": user,
            "term_id": resolved_term_id,
            "regulation": reg,
            "summary": summary,
            "entries": entries,
            "categories": categories,
            "category_names": {c.code: c.name for c in categories},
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
    db: Session = Depends(get_db),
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


@router.post("/scores/{entry_id}", response_class=HTMLResponse)
def edit_score_entry(
    request: Request,
    entry_id: UUID,
    term_id: UUID = Form(...),
    points: float = Form(...),
    note: str | None = Form(default=None),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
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
    db: Session = Depends(get_db),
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
    db: Session = Depends(get_db),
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
