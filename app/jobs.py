"""APScheduler registry: every module's jobs are registered here and run once at start-up when required.

Owner: M1 | Layer: edge | Status: partial (T1.4 part 2: scheduler lifespan, hourly ``drl.jobs.sweep_unevaluated`` and its start-up run;
ING-03 option C: ``ingestion.jobs.refresh_source_links`` every 3 hours and at start-up; the jobs of calendar, notifications and verification are added when their owners implement them)
Composition root / edge code.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Rules
- The scheduler lives in the FastAPI ``lifespan`` (``create_app(lifespan=...)``): it starts under
  ``uvicorn`` only. ``TestClient(app)`` without ``with`` never runs the lifespan, so tests start no
  scheduler and no thread (M01 §7: start-up jobs must not block the first page).
- Every scheduled function goes through ``_run_safely``: a job never raises to the scheduler (IO-19)
  and only the exception class is logged (no message, it may hold user data).
- Start-up jobs run once in a daemon thread, after the scheduler has started.
"""

import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI

from app.core import timeutil
from app.modules.drl import jobs as drl_jobs
from app.modules.ingestion import jobs as ingestion_jobs

logger = logging.getLogger(__name__)

DRL_SWEEP_JOB_ID = "drl-sweep-unevaluated"
SOURCE_LINKS_JOB_ID = "ingestion-source-links"


def _run_safely(name: str, work: Callable[[], object]) -> bool:
    """Run ``work``; log and swallow every exception. True when it finished without one."""
    try:
        work()
    except Exception as exc:
        logger.error("job %s failed: %s", name, type(exc).__name__)
        return False
    return True


def run_drl_sweep() -> bool:
    """[background] Evaluate published activities without a current evaluation (M5, hourly)."""
    return _run_safely(DRL_SWEEP_JOB_ID, lambda: drl_jobs.sweep_unevaluated(timeutil.now()))


def run_source_links() -> bool:
    """[background] Read the public HCMUS listing pages and keep the newest article links (M9, ING-03)."""
    return _run_safely(
        SOURCE_LINKS_JOB_ID, lambda: ingestion_jobs.refresh_source_links(timeutil.now())
    )


def build_scheduler() -> BackgroundScheduler:
    """A scheduler in UTC (times are stored in UTC, IO-31). Not started and without jobs."""
    return BackgroundScheduler(timezone=UTC)


def register_jobs(scheduler: Any) -> None:
    """Register every module's recurring jobs once, before ``scheduler.start()``.

    Every job has a fixed id and ``replace_existing=True``; on a scheduler that is already started a
    second call replaces the jobs. (On a scheduler that is not started APScheduler keeps both pending.)
    """
    scheduler.add_job(
        run_drl_sweep,
        "interval",
        hours=1,
        id=DRL_SWEEP_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        run_source_links,
        "interval",
        hours=ingestion_jobs.source_links_interval_hours(),
        id=SOURCE_LINKS_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )


def run_startup_jobs() -> None:
    """[background] Jobs that must also run once at start-up (M01 §7). Never raises."""
    run_drl_sweep()
    # The links live in memory only: read the listing pages again after every start.
    run_source_links()


def start_startup_jobs() -> threading.Thread:
    """Run ``run_startup_jobs`` in a daemon thread so the first page is not blocked."""
    thread = threading.Thread(target=run_startup_jobs, name="startup-jobs", daemon=True)
    thread.start()
    return thread


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start the scheduler and the start-up jobs with the app; stop the scheduler on shutdown."""
    scheduler = build_scheduler()
    register_jobs(scheduler)
    scheduler.start()
    start_startup_jobs()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
