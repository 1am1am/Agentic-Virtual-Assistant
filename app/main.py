"""App factory create_app(): routers, static files, middleware, event handler and job registration.

Owner: M1 | Layer: edge | Status: partial (T1.5 chunks B+C: middleware, error handlers, CSRF, static files, no API docs, auth router; T1.6: /health llm field, /dev/llm-logs router; T1.7 chunk B: template filters and the regulation footer global; module routers, handlers and jobs still to add in T1.4)
Composition root / edge code.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Wiring rules (IO-65)
- ``csrf_protect`` is an app-level dependency: every POST/PUT/PATCH/DELETE of every router is
  checked, nobody has to remember it.
- Every MODULE router is included with ``dependencies=[Depends(require_user)]`` (central login
  check). The public routes (``/login``, ``/register``, ``/health``, ``/static``) are mounted
  without it. A route may still declare ``user: CurrentUser = Depends(require_user)`` to receive the
  user; FastAPI runs the dependency once per request.
- No JSON API in P0 (ADR-02), so ``/docs``, ``/redoc`` and ``/openapi.json`` are switched off
  (they would be unauthenticated pages).
- Middleware order: ``add_middleware`` makes the last one added the outermost, so the request ID
  wraps everything, including the localhost redirect.
- Templates (T1.7): ``create_app`` registers the filters of ``app/web/filters.py`` and the Jinja global
  ``regulation_footer`` on the shared ``templates.env``. The footer lookup never raises: with the database
  down or no active regulation ``base.html`` simply shows "no regulation" (error pages skip it anyway).
"""

import logging
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from app.config import Settings, get_settings
from app.contracts.drl import RegulationDTO
from app.core.auth_routes import router as auth_router
from app.core.deps import csrf_protect, require_user
from app.core.dev_routes import router as dev_router
from app.core.logging import configure_logging
from app.core.middleware import (
    LocalhostRedirectMiddleware,
    RequestContextMiddleware,
    register_error_handlers,
)
from app.core.templating import templates
from app.db import get_session_factory, ping_db
from app.llm.gateway import llm_status
from app.modules.drl import regulation as drl_regulation
from app.modules.profile import web as profile_web
from app.modules.tracker import handlers as tracker_handlers
from app.modules.tracker import web as tracker_web
from app.modules.verification import handlers as verification_handlers
from app.web.filters import register_filters

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "web" / "static"


class HealthResponse(BaseModel):
    """Body of GET /health (docs/03 §8)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ok", "degraded"]
    db: Literal["ok", "error"]
    llm_mode: str
    # T1.6 (M01 §8): "misconfigured" when LLM_MODE=real lacks the key or a model; never calls Gemini.
    llm: Literal["ok", "misconfigured", "fake", "replay"]
    calendar_mode: str


def regulation_footer() -> RegulationDTO | None:
    """Jinja global for ``base.html``: the active regulation, or ``None``. Never raises.

    Opens its own short session (a template has no ``db``) and asks ``drl.regulation`` (an entry file, which
    edge code may call, IO-14). ``None`` when there is no active regulation, when M4 has not delivered
    ``get_active_regulation`` yet, or when anything fails (only the exception type is logged).
    """
    get_active = getattr(drl_regulation, "get_active_regulation", None)
    if get_active is None:
        return None
    try:
        with get_session_factory()() as db:
            return get_active(db)
    except Exception as exc:
        logger.warning("regulation footer unavailable: %s", type(exc).__name__)
        return None


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the FastAPI app. `uvicorn --factory` calls it without arguments."""
    cfg = settings or get_settings()
    configure_logging()
    app = FastAPI(
        title="CampusQuest Assistant",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(csrf_protect)],
    )
    app.state.settings = cfg
    register_filters(templates.env)
    templates.env.globals["regulation_footer"] = regulation_footer
    register_error_handlers(app)
    app.add_middleware(LocalhostRedirectMiddleware)
    app.add_middleware(RequestContextMiddleware)  # last added = outermost
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(auth_router)  # /login, /register (public) and /logout (require_user)
    # /dev/llm-logs: login required here; the route itself answers 404 unless SHOW_LLM_LOG_PAGE.
    app.include_router(dev_router, dependencies=[Depends(require_user)])
    # M8 (profile + tracker): module routers behind the central login check; event subscribers.
    app.include_router(profile_web.router, dependencies=[Depends(require_user)])
    app.include_router(tracker_web.router, dependencies=[Depends(require_user)])
    tracker_handlers.register()
    verification_handlers.register()

    @app.get("/health", response_model=HealthResponse)
    def health(response: Response) -> HealthResponse:
        """200 when the database answers, 503 with `db: error` when it does not."""
        db_ok = ping_db()
        if not db_ok:
            response.status_code = 503
        return HealthResponse(
            status="ok" if db_ok else "degraded",
            db="ok" if db_ok else "error",
            llm_mode=cfg.llm_mode,
            llm=llm_status(cfg),
            calendar_mode=cfg.google_calendar_mode,
        )

    return app
