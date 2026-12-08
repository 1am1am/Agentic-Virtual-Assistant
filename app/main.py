"""App factory create_app(): routers, static files, middleware, event handler and job registration.

Owner: M1 | Layer: edge | Status: partial (T1.5 chunks B+C: middleware, error handlers, CSRF, static files, no API docs, auth router; T1.6: /health llm field, /dev/llm-logs router; T1.7 chunk B: template filters and the regulation footer global; T1.4 part 1: profile + tracker routers; T1.4 part 2: catalog read/source/mutation binding, drl router + handlers, scheduler lifespan; bug bash #2: M9 ingestion + verification and M6 catalog routers, catalog upsert binding, optional change-summary hook; T1.4 part 3: M4 notifications router; M7: calendar + recommendation routers & handlers; T1.12.4: no localhost redirect in production)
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
  wraps everything, including the localhost redirect. The localhost redirect is added only outside
  production (T1.12.4): behind the proxy the public host is the domain, and nobody opens the app on
  127.0.0.1 there. The request-ID middleware is always added.
- Catalog runtime: ``_bind_platform()`` binds M6's reads, source IO, mutations and the upsert runtime with M1's
  clock, event queue, error classes, URL canonicalizer, field labels, gateway ``embed_texts``, the dedup config
  (``catalog_service.load_dedup_config``, re-exported by M6) and M6's optional change-summary hook. It runs on every
  ``create_app()``: M6's ``_bind_*`` accept a second call with the SAME objects and raise with different ones, so only
  module-level functions are passed (never a lambda or a closure created per call). It still calls M6's private
  ``_bind_*`` names because M6 has no public wrapper (open item in docs/notes/decisions.md).
- Jobs: ``lifespan`` (app/jobs.py) starts the scheduler under uvicorn only; ``TestClient(app)`` without
  ``with`` never runs it, so tests start no thread.
- Route order matters (first match wins): the ingestion router (``/activities/new``) is included BEFORE the
  catalogue router (``/activities/{id}``, M6): keep ``catalog_web.router`` AFTER ingestion and verification.
- Templates (T1.7): ``create_app`` registers the filters of ``app/web/filters.py`` and the Jinja global
  ``regulation_footer`` on the shared ``templates.env``. The footer lookup never raises: with the database
  down or no active regulation ``base.html`` simply shows "no regulation" (error pages skip it anyway).
"""

import logging
from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml
from fastapi import Depends, FastAPI, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.config import AppEnv, Settings, get_settings
from app.contracts.drl import RegulationDTO
from app.contracts.events import DomainEvent
from app.core import events, timeutil
from app.core.account_routes import router as account_router
from app.core.admin_routes import router as admin_router
from app.core.auth_routes import router as auth_router
from app.core.deps import csrf_protect, require_user
from app.core.dev_routes import router as dev_router
from app.core.errors import InvalidStateError, LLMUnavailableError, NotFoundError, ValidationError
from app.core.legal_routes import router as legal_router
from app.core.logging import configure_logging
from app.core.middleware import (
    LocalhostRedirectMiddleware,
    RequestContextMiddleware,
    register_error_handlers,
)
from app.core.templating import templates
from app.core.urls import canonicalize_url
from app.db import get_session_factory, ping_db
from app.jobs import lifespan
from app.llm.gateway import embed_texts, llm_status
from app.modules.calendar import web as calendar_web
from app.modules.catalog import service as catalog_service
from app.modules.catalog import web as catalog_web
from app.modules.discord import handlers as discord_handlers
from app.modules.discord import web as discord_web
from app.modules.drl import handlers as drl_handlers
from app.modules.drl import regulation as drl_regulation
from app.modules.drl import web as drl_web
from app.modules.ingestion import web as ingestion_web
from app.modules.moderation import service as moderation_service
from app.modules.moderation import web as moderation_web
from app.modules.notifications import web as notifications_web
from app.modules.profile import web as profile_web
from app.modules.recommendation import handlers as recommendation_handlers
from app.modules.recommendation import web as recommendation_web
from app.modules.tracker import handlers as tracker_handlers
from app.modules.tracker import web as tracker_web
from app.modules.verification import handlers as verification_handlers
from app.modules.verification import web as verification_web
from app.web.filters import register_filters

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "web" / "static"
FIELD_LABELS_PATH = Path(__file__).resolve().parents[1] / "data" / "vocab" / "activity_fields.yaml"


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


# The adapters below are module-level functions on purpose: M6's ``_bind_*`` compare what they get
# with ``is``, so a second ``create_app()`` must pass the very same objects (a lambda would be new each time).


def _clock() -> datetime:
    """Catalog clock. Looks ``timeutil.now`` up at call time, so a frozen test clock is honoured."""
    return timeutil.now()


def _queue_event(db: Session, event: DomainEvent) -> None:
    """Catalog event queue: ``publish`` stamps ``occurred_at``; dispatch happens after commit (IO-46)."""
    events.publish(db, event)


def _not_found() -> Exception:
    """Error the catalog raises for a missing or invisible activity (IO-54)."""
    return NotFoundError()


def _invalid_state() -> Exception:
    """Error the catalog raises for an action on an activity in the wrong state."""
    return InvalidStateError()


def _validation_error(message_vi: str, details: dict[str, str]) -> Exception:
    """Error the catalog raises for bad input; ``details`` keys are ``ActivityField`` values."""
    return ValidationError(message_vi, details=details)


def _load_field_labels() -> dict[str, str]:
    """Vietnamese label of every ``ActivityField`` (data/vocab/activity_fields.yaml, IO-27)."""
    return yaml.safe_load(FIELD_LABELS_PATH.read_text(encoding="utf-8"))


def _bind_platform() -> None:
    """Bind the catalog runtime (reads, source IO, mutations) to M1's platform. Safe to call repeatedly.

    - ``use_drl_filter_view=True``: ``overall_basis`` and the category/basis filters come from the view
      ``activity_drl_filter`` (IO-16, migration 0001 creates it).
    - ``drl_filter_mode="same_option"``: one ĐRL option must match category AND basis together
      (assumption, not yet confirmed by M5/M6: decisions.md).
    """
    catalog_service._bind_catalog_reads(
        not_found_error_factory=_not_found,
        use_drl_filter_view=True,
        now_fn=_clock,
        validation_error_factory=_validation_error,
        drl_filter_mode="same_option",
    )
    catalog_service._bind_catalog_source_io(canonicalize_url=canonicalize_url, now_fn=_clock)
    catalog_service._bind_catalog_mutations(
        now_fn=_clock,
        publish=_queue_event,
        validation_error_factory=_validation_error,
        field_labels=_load_field_labels(),
        invalid_state_error_factory=_invalid_state,
        change_summary_fn=catalog_web._configured_change_summary,
    )
    catalog_service._bind_catalog_upsert(
        embed_texts=embed_texts,
        unavailable_errors=(LLMUnavailableError,),
        config=catalog_service.load_dedup_config(),
    )
    catalog_service._bind_catalog_moderation(
        resolve_initial_status=moderation_service.resolve_initial_status,
    )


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
        lifespan=lifespan,
    )
    app.state.settings = cfg
    _bind_platform()
    discord_web.configure(app, cfg)
    discord_handlers.register(cfg)
    register_filters(templates.env)
    templates.env.globals["regulation_footer"] = regulation_footer
    register_error_handlers(app)
    if cfg.app_env != AppEnv.PRODUCTION:  # T1.12.4: the cookie/OAuth host rule is a local-run rule
        app.add_middleware(LocalhostRedirectMiddleware)
    app.add_middleware(RequestContextMiddleware)  # last added = outermost
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(auth_router)  # /login, /register (public) and /logout (require_user)
    app.include_router(account_router)  # email proofs and signed-in account settings
    app.include_router(admin_router)  # /admin/* (require_admin)
    app.include_router(moderation_web.router)  # /admin/moderation* (require_admin)
    app.include_router(legal_router)  # /privacy, /terms (public)
    # /dev/llm-logs: login required here; the route itself answers 404 unless SHOW_LLM_LOG_PAGE.
    app.include_router(dev_router, dependencies=[Depends(require_user)])
    # M8 (profile + tracker): module routers behind the central login check; event subscribers.
    app.include_router(profile_web.router, dependencies=[Depends(require_user)])
    app.include_router(tracker_web.router, dependencies=[Depends(require_user)])
    tracker_handlers.register()
    # M5 (drl): /dashboard, /scores*, /target and the ĐRL partials; re-evaluation subscribers.
    # (/regulation of M4 is not in this router yet: decisions.md.)
    app.include_router(drl_web.router, dependencies=[Depends(require_user)])
    drl_handlers.register()
    # M4 (notifications): /notifications, /partials/bell (polled by the bell slot of base.html) and the two
    # mark-read POSTs. M4 has no handlers.py: nothing to register. Paths do not overlap with any other router.
    app.include_router(notifications_web.router, dependencies=[Depends(require_user)])
    # M7 (calendar): /calendar*, /partials/add-to-calendar/{participation_id}, /activities/{id}/calendar.ics.
    app.include_router(calendar_web.router, dependencies=[Depends(require_user)])
    # M9 (ingestion + verification): /submit*, /submissions/*, /activities/new, /confirm/*, /tasks, /reports/*,
    # /activities/{id}/edit|refetch|feedback and their partials. Ingestion first: /activities/new must come
    # before any future /activities/{id} route (M6).
    app.include_router(ingestion_web.router, dependencies=[Depends(require_user)])
    app.include_router(verification_web.router, dependencies=[Depends(require_user)])
    app.include_router(verification_web.admin_router)  # /admin/activities* (require_admin)
    # M6 (catalog): /activities, /activities/{id}, /partials/revisions/{id}. AFTER ingestion: /activities/new first.
    # Guests may browse the catalogue (team decision 2026-12-08): list + detail, published only.
    app.include_router(catalog_web.public_router)
    app.include_router(catalog_web.router, dependencies=[Depends(require_user)])
    # ING-03 option C (M9 module, written by M3): /sources lists new HCMUS article links; its
    # "Gửi thông báo này" form posts to /submit/url above.
    app.include_router(ingestion_web.sources_router, dependencies=[Depends(require_user)])
    # Plan 4B: POST /internal/ingest/facebook (HMAC, no session) only when INGEST_WEBHOOK_SECRET is set.
    ingestion_web.configure_facebook_ingest(app, cfg)
    app.include_router(ingestion_web.admin_router)  # /admin/crawler (require_admin)
    verification_handlers.register()
    # M7 (recommendation): / (public landing when anonymous, home when signed in),
    # /recommendations, hide / not interested, /partials/for-me/{id}; handlers.
    app.include_router(recommendation_web.public_router)
    app.include_router(recommendation_web.router, dependencies=[Depends(require_user)])
    recommendation_handlers.register()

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
