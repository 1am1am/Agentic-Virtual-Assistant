"""/regulation (M4); /dashboard, ĐRL panel, score and target forms (M5).

Owner: M4 + M5 | Layer: L4 | Status: partial (T5.6 /partials/drl-panel/{id} implemented)
Routes and partials of this module. Edge layer: may call any module's service.py.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

import app.modules.catalog.service as catalog_service
import app.modules.drl.regulation as regulation_mod
from app.contracts.common import CurrentUser
from app.contracts.enums import ActivityField, ValueSource
from app.core.deps import get_db, require_user
from app.core.templating import templates
from app.modules.drl.evaluation import get_current_evaluation

router = APIRouter(tags=["drl"])


def _has_active_regulation(db: Session) -> bool:
    get_active = getattr(regulation_mod, "get_active_regulation", None)
    if not callable(get_active):
        return False
    return get_active(db) is not None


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
    has_regulation = evaluation is not None or _has_active_regulation(db)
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
