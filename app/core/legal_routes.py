"""Public legal pages: /privacy and /terms (Plan 2).

Owner: M1 / M7 | Layer: L0 (edge public routes)
Serves static informational templates. Optional authentication preserves the signed-in
navigation. Visits without a signed cookie naming a user perform zero database queries.
"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.core.deps import optional_user
from app.core.templating import templates

router = APIRouter(tags=["legal"], dependencies=[Depends(optional_user)])


@router.get("/privacy", response_class=HTMLResponse)
def privacy_page(request: Request) -> HTMLResponse:
    """GET /privacy — public privacy policy and Google Calendar API disclosure."""
    return templates.TemplateResponse(
        request,
        "legal/privacy.html",
        {"show_regulation_footer": False},
    )


@router.get("/terms", response_class=HTMLResponse)
def terms_page(request: Request) -> HTMLResponse:
    """GET /terms — public terms of service."""
    return templates.TemplateResponse(
        request,
        "legal/terms.html",
        {"show_regulation_footer": False},
    )
