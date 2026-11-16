"""App factory create_app(): routers, static files, middleware, event handler and job registration.

Owner: M1 | Layer: edge | Status: minimal (T1.1: GET /health only; T1.4/T1.5 add routers, middleware, handlers, jobs)
Composition root / edge code.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from typing import Literal

from fastapi import FastAPI, Response
from pydantic import BaseModel, ConfigDict

from app.config import Settings, get_settings
from app.db import ping_db


class HealthResponse(BaseModel):
    """Body of GET /health (docs/03 §8)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ok", "degraded"]
    db: Literal["ok", "error"]
    llm_mode: str
    calendar_mode: str


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the FastAPI app. `uvicorn --factory` calls it without arguments."""
    cfg = settings or get_settings()
    app = FastAPI(title="CampusQuest Assistant")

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
            calendar_mode=cfg.google_calendar_mode,
        )

    return app
