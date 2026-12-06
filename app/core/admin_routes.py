"""Admin router (/admin) protected by require_admin (Plan 3 RBAC).

Owner: M5 | Layer: edge | Status: implemented (Plan 3 RBAC)
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.contracts.common import CurrentUser
from app.core.deps import require_admin
from app.core.templating import templates

router = APIRouter(tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/admin", response_class=HTMLResponse)
def admin_home(
    request: Request,
    admin: CurrentUser = Depends(require_admin),
) -> HTMLResponse:
    """Render the admin landing page."""
    return templates.TemplateResponse(
        request,
        "admin/index.html",
        {"user": admin},
    )
