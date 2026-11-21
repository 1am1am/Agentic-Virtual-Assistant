"""Route /dev/llm-logs: the LLM call log without any content (docs/03 §8, QA-02).

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk D)
Shared platform code (owner M1). Included by app/main.py with ``dependencies=[Depends(require_user)]``.
Contract: docs/03 §8 (flag SHOW_LLM_LOG_PAGE); docs/handoff/Module_IO_Rules.md IO-65
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Behaviour
- The route always exists and needs a login (the IO-65 sweep checks that). With
  ``SHOW_LLM_LOG_PAGE=false`` (the default) a logged-in user gets the normal 404 page, so the page
  does not announce itself.
- Shows, newest first, 50 rows per page: time (Asia/Ho_Chi_Minh), purpose, model, prompt version,
  cache hit, latency, status and the short error description (exception class and HTTP code, never a
  message). It never selects or shows ``input_hash`` or ``user_id``, and the table has no column that
  could hold prompt text or personal data.
"""

from dataclasses import dataclass

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.core.deps import get_app_settings, get_db
from app.core.errors import NotFoundError
from app.core.templating import templates
from app.core.timeutil import to_local
from app.models.platform import LLMCallLog

PAGE_SIZE = 50
MAX_PAGE = 100_000
router = APIRouter()


@dataclass(frozen=True)
class LogRow:
    """One displayed log row (display strings only)."""

    created_at: str
    purpose: str
    model_id: str
    prompt_version: str | None
    cache_hit: bool
    latency_ms: int
    status: str
    error: str | None


@dataclass(frozen=True)
class LogPage:
    """One page of rows and whether an older page exists."""

    rows: list[LogRow]
    has_next: bool


def load_log_page(db: Session, page: int, *, page_size: int = PAGE_SIZE) -> LogPage:
    """Read page `page` (1-based) of ``llm_call_logs``, newest first.

    Fetches one extra row to learn whether a next page exists.
    """
    statement = (
        select(LLMCallLog)
        .order_by(LLMCallLog.created_at.desc(), LLMCallLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size + 1)
    )
    records = list(db.scalars(statement))
    rows = [
        LogRow(
            created_at=to_local(record.created_at).strftime("%d/%m/%Y %H:%M:%S"),
            purpose=record.purpose,
            model_id=record.model_id,
            prompt_version=record.prompt_version,
            cache_hit=record.cache_hit,
            latency_ms=record.latency_ms,
            status=record.status,
            error=record.error,
        )
        for record in records[:page_size]
    ]
    return LogPage(rows=rows, has_next=len(records) > page_size)


@router.get("/dev/llm-logs")
def llm_logs(
    request: Request,
    page: int = Query(1, ge=1, le=MAX_PAGE),
    db: Session = Depends(get_db),
) -> Response:
    """[route] The LLM call log page (flag ``SHOW_LLM_LOG_PAGE``)."""
    if not get_app_settings(request).show_llm_log_page:
        raise NotFoundError()
    log_page = load_log_page(db, page)
    return templates.TemplateResponse(
        request,
        "dev/llm_logs.html",
        {"rows": log_page.rows, "page": page, "has_next": log_page.has_next},
        headers={"Cache-Control": "no-store"},
    )
