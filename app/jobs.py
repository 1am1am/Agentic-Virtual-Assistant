"""APScheduler registry: every module's jobs are registered here and run once at start-up when required.

Owner: M1 | Layer: edge | Status: partial (T1.4 part 2: scheduler lifespan, hourly ``drl.jobs.sweep_unevaluated`` and its start-up run; bug bash #12: start-up check of SECRET_KEY; bug bash #2: hourly ``verification.jobs.expire_tasks`` and its start-up run; T1.4 part 3: ``notifications.service.deliver_due_notifications`` every minute and at start-up (``startup=True``); ING-03: ``ingestion.jobs.refresh_source_links`` every 3 hours and at start-up; Plan 4B: ``ingestion.jobs.process_ingest_queue`` every ``facebook_queue.interval_minutes``; change emails: ``notifications.jobs.send_change_emails`` every minute, only when switched on; the jobs of calendar and recommendation are added when their owners implement them)
Composition root / edge code.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Rules
- The scheduler lives in the FastAPI ``lifespan`` (``create_app(lifespan=...)``): it starts under
  ``uvicorn`` only. ``TestClient(app)`` without ``with`` never runs the lifespan, so tests start no
  scheduler and no thread (M01 §7: start-up jobs must not block the first page).
- Every scheduled function goes through ``_run_safely``: a job never raises to the scheduler (IO-19)
  and only the exception class is logged (no message, it may hold user data).
- Start-up jobs run once in a daemon thread, after the scheduler has started, in this order: drl sweep, verification
  expiry, notification delivery (the last one with ``startup=True``: it first cancels reminders of activities that
  already ended, M04 §7).
- The notification job is imported from M4's ``service.py`` (a re-export of ``delivery.deliver_due_notifications``), the only
  file of the package ``test_layering`` lets the composition root import for a job.
- Fail fast (bug bash #12): the lifespan first calls ``check_startup_config``. A missing or too short
  ``SECRET_KEY`` stops uvicorn with one clear error instead of a 500 on every page with a form. It
  lives here because the lifespan runs under uvicorn only: ``TestClient(app)`` without ``with`` and
  ``create_app()`` itself never fail (many tests build ``Settings`` without a key). ``/health`` is unchanged.
"""

import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.contracts.enums import ParticipationStatus
from app.contracts.notifications import NotificationDTO
from app.core import timeutil
from app.core.accounts import purge_expired_auth_state
from app.core.errors import NotFoundError
from app.core.security import MIN_SECRET_KEY_LENGTH
from app.modules.calendar import jobs as calendar_jobs
from app.modules.catalog import service as catalog_service
from app.modules.discord import jobs as discord_jobs
from app.modules.drl import jobs as drl_jobs
from app.modules.ingestion import jobs as ingestion_jobs
from app.modules.notifications import jobs as notification_jobs
from app.modules.notifications import service as notifications_service
from app.modules.tracker import service as tracker_service
from app.modules.verification import jobs as verification_jobs

logger = logging.getLogger(__name__)

AUTH_CLEANUP_JOB_ID = "auth-cleanup-expired"
DRL_SWEEP_JOB_ID = "drl-sweep-unevaluated"
SOURCE_LINKS_JOB_ID = "ingestion-source-links"
CALENDAR_SYNC_JOB_ID = "calendar-sync-stale"
CALENDAR_PUSH_JOB_ID = "calendar-push-events"
VERIFICATION_EXPIRE_JOB_ID = "verification-expire-tasks"
NOTIFICATIONS_DELIVER_JOB_ID = "notifications-deliver-due"
INGEST_QUEUE_JOB_ID = "process-ingest-queue"
CHANGE_EMAIL_JOB_ID = "notifications-change-emails"


def check_startup_config(settings: Settings) -> None:
    """Raise ``RuntimeError`` when the app could not serve its forms (bug bash #12).

    Today the only check is ``SECRET_KEY``: the session cookie and the CSRF token are signed with it,
    so a missing or shorter than ``MIN_SECRET_KEY_LENGTH`` key makes every login and form fail.
    The message never contains the key itself.
    """
    if len(settings.secret_key) < MIN_SECRET_KEY_LENGTH:
        logger.error("startup check failed: SECRET_KEY is missing or too short")
        raise RuntimeError(
            f"SECRET_KEY is missing or shorter than {MIN_SECRET_KEY_LENGTH} characters. Set it in .env "
            '(README step 2: uv run python -c "import secrets; print(secrets.token_urlsafe(48))").'
        )


def _run_safely(name: str, work: Callable[[], object]) -> bool:
    """Run ``work``; log and swallow every exception. True when it finished without one."""
    try:
        work()
    except Exception as exc:
        logger.error("job %s failed: %s", name, type(exc).__name__)
        return False
    return True


def run_auth_cleanup() -> bool:
    return _run_safely(AUTH_CLEANUP_JOB_ID, purge_expired_auth_state)


def run_drl_sweep() -> bool:
    """[background] Evaluate published activities without a current evaluation (M5, hourly)."""
    return _run_safely(DRL_SWEEP_JOB_ID, lambda: drl_jobs.sweep_unevaluated(timeutil.now()))


def run_expire_tasks() -> bool:
    """[background] Expire open verification tasks past ``expires_at`` (M9, hourly and at start-up)."""
    return _run_safely(
        VERIFICATION_EXPIRE_JOB_ID, lambda: verification_jobs.expire_tasks(timeutil.now())
    )


def _resolve_reminder_expiry(
    db: Session, user_id: UUID, notification: NotificationDTO
) -> datetime | None:
    """Resolve a stored reminder against the current public activity and the recipient's plan."""
    if notification.activity_id is None:
        return None
    try:
        activity = catalog_service.get_activity(db, notification.activity_id, viewer_user_id=None)
    except NotFoundError:
        return None
    return tracker_service.current_reminder_expiry(db, user_id, activity, notification)


def run_deliver_notifications(*, startup: bool = False) -> bool:
    """[background] Deliver due notifications every minute and at start-up.

    ``now`` is read at each run, never at registration (IO-19, IO-32). The scheduler calls this with no
    arguments, so ``startup`` stays ``False`` there.
    """
    return _run_safely(
        NOTIFICATIONS_DELIVER_JOB_ID,
        lambda: notifications_service.deliver_due_notifications(
            timeutil.now(), startup=startup, reminder_expiry=_resolve_reminder_expiry
        ),
    )


def _still_planned(db: Session, user_id: UUID, activity_id: UUID) -> bool:
    """Same recipient rule as the change notification: the activity is planned or registered."""
    statuses = [ParticipationStatus.PLANNED, ParticipationStatus.REGISTERED]
    return user_id in tracker_service.list_tracker_user_ids(db, activity_id, statuses)


def run_change_emails(settings: Settings) -> bool:
    """[background] Email unread activity changes (every minute, only when switched on)."""
    return _run_safely(
        CHANGE_EMAIL_JOB_ID,
        lambda: notification_jobs.send_change_emails(
            timeutil.now(), settings=settings, still_planned=_still_planned
        ),
    )


def run_source_links() -> bool:
    """[background] Read the public HCMUS listing pages and keep the newest article links (M9, ING-03)."""
    return _run_safely(
        SOURCE_LINKS_JOB_ID, lambda: ingestion_jobs.refresh_source_links(timeutil.now())
    )


def run_ingest_queue() -> bool:
    """[background] Process pushed Facebook posts waiting in the queue (M9, Plan 4B)."""
    return _run_safely(INGEST_QUEUE_JOB_ID, ingestion_jobs.process_ingest_queue)


def run_calendar_sync() -> bool:
    """[background] Sync stale active Google Calendar connections at start-up (M7)."""
    return _run_safely(
        CALENDAR_SYNC_JOB_ID, lambda: calendar_jobs.sync_stale_connections(timeutil.now())
    )


def run_calendar_push() -> bool:
    """[background] Send queued activity events to students' CampusQuest calendars (M7, Plan 6)."""
    return _run_safely(
        CALENDAR_PUSH_JOB_ID, lambda: calendar_jobs.push_pending_events(timeutil.now())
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
        run_auth_cleanup,
        "interval",
        hours=1,
        id=AUTH_CLEANUP_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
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
        run_expire_tasks,
        "interval",
        hours=1,
        id=VERIFICATION_EXPIRE_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        run_deliver_notifications,
        "interval",
        minutes=1,
        id=NOTIFICATIONS_DELIVER_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # The listing pages are read at fixed hours of the Vietnam day (sources.yaml `run_at_hours`).
    scheduler.add_job(
        run_source_links,
        "cron",
        hour=",".join(str(h) for h in ingestion_jobs.source_links_run_hours()),
        minute=0,
        timezone=timeutil.LOCAL_TZ,
        id=SOURCE_LINKS_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        run_ingest_queue,
        "interval",
        minutes=ingestion_jobs.ingest_queue_interval_minutes(),
        id=INGEST_QUEUE_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        run_calendar_push,
        "interval",
        minutes=5,
        id=CALENDAR_PUSH_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )


def run_startup_jobs() -> None:
    """[background] Jobs that must also run once at start-up (M01 §7). Never raises."""
    run_drl_sweep()
    run_expire_tasks()
    # The links live in memory only: read the listing pages again after every start.
    run_source_links()
    run_calendar_sync()
    run_calendar_push()
    run_deliver_notifications(startup=True)


def start_startup_jobs() -> threading.Thread:
    """Run ``run_startup_jobs`` in a daemon thread so the first page is not blocked."""
    thread = threading.Thread(target=run_startup_jobs, name="startup-jobs", daemon=True)
    thread.start()
    return thread


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Check the configuration, start the scheduler and the start-up jobs; stop the scheduler on shutdown."""
    settings = getattr(getattr(app, "state", None), "settings", None) or get_settings()
    check_startup_config(settings)
    scheduler = build_scheduler()
    register_jobs(scheduler)
    if discord_jobs.enabled(settings):
        run_discord = discord_jobs.runner(settings)
        scheduler.add_job(
            lambda: _run_safely("discord-dispatch", run_discord),
            "interval",
            seconds=10,
            id="discord-dispatch",
            max_instances=1,
            coalesce=True,
        )
    change_emails = notification_jobs.enabled(settings)
    logger.info("change emails: %s", "on" if change_emails else "off")
    if change_emails:
        scheduler.add_job(
            run_change_emails,
            "interval",
            args=[settings],
            minutes=1,
            id=CHANGE_EMAIL_JOB_ID,
            max_instances=1,
            coalesce=True,
        )
    scheduler.start()
    start_startup_jobs()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
