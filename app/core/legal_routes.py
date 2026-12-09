"""Public legal pages: /privacy and /terms (Plan 2).

Owner: M1 / M7 | Layer: L0 (edge public routes)
Serves static informational templates with ``show_regulation_footer=False`` so anonymous visits
perform zero database queries.
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.templating import templates

router = APIRouter(tags=["legal"])


@router.get("/privacy", response_class=HTMLResponse)
def privacy_page(request: Request) -> HTMLResponse:
    """GET /privacy — public privacy policy and Google Calendar API disclosure."""
    return templates.TemplateResponse(
        request,
        "legal/privacy.html",
        {"show_regulation_footer": False},
    )


@router.get("/about", response_class=HTMLResponse)
def about_page(request: Request) -> HTMLResponse:
    """GET /about — public About Us page (Về CampusQuest)."""
    return templates.TemplateResponse(
        request,
        "legal/about.html",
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
