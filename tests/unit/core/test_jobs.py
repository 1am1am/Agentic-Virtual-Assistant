"""Scheduler registry of app/jobs.py (T1.4 part 2; IO-19). No database, no real scheduler thread.

Owner: M1 | Layer: test
"""

import asyncio
import threading
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app import jobs
from app.config import Settings
from app.core import timeutil


class FakeScheduler:
    """Records what the app asks of a scheduler."""

    def __init__(self) -> None:
        self.added: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.started = False
        self.shutdown_args: dict[str, Any] | None = None

    def add_job(self, *args: Any, **kwargs: Any) -> None:
        self.added.append((args, kwargs))

    def start(self) -> None:
        self.started = True

    def shutdown(self, **kwargs: Any) -> None:
        self.shutdown_args = kwargs


def test_register_jobs_adds_each_job_once_per_id() -> None:
    scheduler = FakeScheduler()
    jobs.register_jobs(scheduler)
    assert len(scheduler.added) == 7
    expected = [
        (jobs.run_auth_cleanup, jobs.AUTH_CLEANUP_JOB_ID, {"hours": 1}),
        (jobs.run_drl_sweep, jobs.DRL_SWEEP_JOB_ID, {"hours": 1}),
        (jobs.run_expire_tasks, jobs.VERIFICATION_EXPIRE_JOB_ID, {"hours": 1}),
        (jobs.run_deliver_notifications, jobs.NOTIFICATIONS_DELIVER_JOB_ID, {"minutes": 1}),
    ]
    for (args, kwargs), (function, job_id, interval) in zip(
        scheduler.added[:4], expected, strict=True
    ):
        assert args == (function, "interval")
        assert kwargs == {
            **interval,
            "id": job_id,
            "replace_existing": True,
            "max_instances": 1,
            "coalesce": True,
        }
    ids = [kwargs["id"] for _, kwargs in scheduler.added]
    assert len(set(ids)) == 7


def test_register_jobs_reads_the_sources_at_7_13_and_19_vietnam_time() -> None:
    """ING-03 option C: the listing pages are read at `run_at_hours` of sources.yaml, Vietnam time."""
    scheduler = FakeScheduler()
    jobs.register_jobs(scheduler)
    args, kwargs = scheduler.added[4]
    assert args == (jobs.run_source_links, "cron")
    assert kwargs == {
        "hour": "7,13,19",
        "minute": 0,
        "timezone": timeutil.LOCAL_TZ,
        "id": jobs.SOURCE_LINKS_JOB_ID,
        "replace_existing": True,
        "max_instances": 1,
        "coalesce": True,
    }


def test_register_jobs_adds_the_ingest_queue_every_two_minutes() -> None:
    """Plan 4B: pushed posts are processed every `facebook_queue.interval_minutes` (2)."""
    scheduler = FakeScheduler()
    jobs.register_jobs(scheduler)
    args, kwargs = scheduler.added[-2]
    assert args == (jobs.run_ingest_queue, "interval")
    assert kwargs == {
        "minutes": 2,
        "id": jobs.INGEST_QUEUE_JOB_ID,
        "replace_existing": True,
        "max_instances": 1,
        "coalesce": True,
    }


def test_register_jobs_adds_the_calendar_push_every_five_minutes() -> None:
    """Plan 6: queued activity events are sent to Google every 5 minutes."""
    scheduler = FakeScheduler()
    jobs.register_jobs(scheduler)
    args, kwargs = scheduler.added[-1]
    assert args == (jobs.run_calendar_push, "interval")
    assert kwargs == {
        "minutes": 5,
        "id": "calendar-push-events",
        "replace_existing": True,
        "max_instances": 1,
        "coalesce": True,
    }


def test_the_ingest_queue_job_never_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> int:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(jobs.ingestion_jobs, "process_ingest_queue", broken)
    assert jobs.run_ingest_queue() is False
    assert "RuntimeError" in caplog.text and "secret detail" not in caplog.text


def test_the_source_links_job_gets_the_clock_and_never_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[object] = []
    monkeypatch.setattr(
        jobs.ingestion_jobs, "refresh_source_links", lambda now: seen.append(now) or 5
    )
    assert jobs.run_source_links() is True
    assert seen[0].tzinfo is not None

    def boom(now: object) -> int:
        raise RuntimeError("page text in the message")

    monkeypatch.setattr(jobs.ingestion_jobs, "refresh_source_links", boom)
    with caplog.at_level("ERROR", logger="app.jobs"):
        assert jobs.run_source_links() is False
    assert "RuntimeError" in caplog.text and "page text" not in caplog.text


def test_build_scheduler_is_utc_and_not_started() -> None:
    scheduler = jobs.build_scheduler()
    assert str(scheduler.timezone) == "UTC"
    assert not scheduler.running


def test_the_sweep_gets_the_clock_and_reports_success(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(jobs.drl_jobs, "sweep_unevaluated", lambda now: seen.append(now) or 3)
    assert jobs.run_drl_sweep() is True
    assert len(seen) == 1
    assert seen[0].tzinfo is not None  # aware UTC from timeutil.now() (IO-31)


def test_a_failing_job_never_raises_and_logs_only_the_class(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(now: object) -> int:
        raise RuntimeError("secret user data in the message")

    monkeypatch.setattr(jobs.drl_jobs, "sweep_unevaluated", boom)
    with caplog.at_level("ERROR", logger="app.jobs"):
        assert jobs.run_drl_sweep() is False
    assert "RuntimeError" in caplog.text
    assert "secret user data" not in caplog.text


def test_the_expire_job_gets_the_clock_and_reports_success(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(jobs.verification_jobs, "expire_tasks", lambda now: seen.append(now) or 2)
    assert jobs.run_expire_tasks() is True
    assert len(seen) == 1
    assert seen[0].tzinfo is not None  # aware UTC from timeutil.now() (IO-31)


def test_a_failing_expire_job_never_raises_and_logs_only_the_class(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(now: object) -> int:
        raise RuntimeError("secret user data in the message")

    monkeypatch.setattr(jobs.verification_jobs, "expire_tasks", boom)
    with caplog.at_level("ERROR", logger="app.jobs"):
        assert jobs.run_expire_tasks() is False
    assert "RuntimeError" in caplog.text
    assert "secret user data" not in caplog.text


def test_the_notification_job_gets_the_clock_every_run_and_reports_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[object, bool]] = []
    monkeypatch.setattr(
        jobs.notifications_service,
        "deliver_due_notifications",
        lambda now, *, startup=False, reminder_expiry=None: seen.append((now, startup)) or 4,
    )
    assert jobs.run_deliver_notifications() is True
    assert jobs.run_deliver_notifications(startup=True) is True
    assert [startup for _, startup in seen] == [
        False,
        True,
    ]  # the scheduler calls it with no argument
    assert all(now.tzinfo is not None for now, _ in seen)  # aware UTC (IO-31)


def test_the_notification_job_reads_the_clock_at_run_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """A frozen clock must reach the job: ``now`` is not captured when the job is registered."""
    seen: list[object] = []
    monkeypatch.setattr(
        jobs.notifications_service,
        "deliver_due_notifications",
        lambda now, *, startup=False, reminder_expiry=None: seen.append(now) or 0,
    )
    frozen = jobs.timeutil.now() + timedelta(days=1000)
    monkeypatch.setattr(jobs.timeutil, "now", lambda: frozen)
    jobs.register_jobs(FakeScheduler())  # registering must not read the clock for the job
    jobs.run_deliver_notifications()
    assert seen == [frozen]


def test_a_failing_notification_job_never_raises_and_logs_only_the_class(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(now: object, *, startup: bool = False, reminder_expiry=None) -> int:
        raise RuntimeError("secret user data in the message")

    monkeypatch.setattr(jobs.notifications_service, "deliver_due_notifications", boom)
    with caplog.at_level("ERROR", logger="app.jobs"):
        assert jobs.run_deliver_notifications() is False
    assert "RuntimeError" in caplog.text
    assert "secret user data" not in caplog.text


def test_startup_jobs_run_each_job_once_notifications_last_with_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(jobs, "run_drl_sweep", lambda: calls.append("sweep") or True)
    monkeypatch.setattr(jobs, "run_expire_tasks", lambda: calls.append("expire") or True)
    monkeypatch.setattr(jobs, "run_source_links", lambda: calls.append("sources") or True)
    monkeypatch.setattr(jobs, "run_calendar_sync", lambda: calls.append("calendar") or True)
    monkeypatch.setattr(jobs, "run_calendar_push", lambda: calls.append("push") or True)
    monkeypatch.setattr(
        jobs,
        "run_deliver_notifications",
        lambda *, startup=False: calls.append(f"notifications:{startup}") or True,
    )
    jobs.run_startup_jobs()
    assert calls == ["sweep", "expire", "sources", "calendar", "push", "notifications:True"]


def test_the_calendar_sync_job_gets_the_clock_and_never_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[object] = []
    monkeypatch.setattr(
        jobs.calendar_jobs, "sync_stale_connections", lambda now: seen.append(now) or 1
    )
    assert jobs.run_calendar_sync() is True
    assert len(seen) == 1
    assert seen[0].tzinfo is not None

    def boom(now: object) -> int:
        raise RuntimeError("refresh token leaked")

    monkeypatch.setattr(jobs.calendar_jobs, "sync_stale_connections", boom)
    with caplog.at_level("ERROR", logger="app.jobs"):
        assert jobs.run_calendar_sync() is False
    assert "RuntimeError" in caplog.text and "refresh token leaked" not in caplog.text


def test_one_failing_startup_job_does_not_stop_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(now: object) -> int:
        raise RuntimeError("x")

    ran: list[object] = []
    delivered: list[bool] = []
    monkeypatch.setattr(jobs.drl_jobs, "sweep_unevaluated", boom)
    monkeypatch.setattr(jobs.verification_jobs, "expire_tasks", boom)
    monkeypatch.setattr(jobs.calendar_jobs, "sync_stale_connections", boom)
    monkeypatch.setattr(
        jobs.notifications_service,
        "deliver_due_notifications",
        lambda now, *, startup=False, reminder_expiry=None: (
            delivered.append(startup) or ran.append(now) or 0
        ),
    )
    monkeypatch.setattr(jobs, "run_source_links", lambda: True)
    jobs.run_startup_jobs()
    assert delivered == [True]
    assert len(ran) == 1


def test_startup_jobs_run_in_a_daemon_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[threading.Thread] = []
    monkeypatch.setattr(jobs, "run_startup_jobs", lambda: ran.append(threading.current_thread()))
    thread = jobs.start_startup_jobs()
    thread.join(timeout=5)
    assert thread.daemon is True
    assert ran == [thread]


def test_lifespan_starts_and_stops_the_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    scheduler = FakeScheduler()
    started: list[bool] = []
    monkeypatch.setattr(jobs, "build_scheduler", lambda: scheduler)
    monkeypatch.setattr(jobs, "start_startup_jobs", lambda: started.append(True))

    async def run() -> None:
        async with jobs.lifespan(_app_with("s" * 32)):
            assert scheduler.started
            assert scheduler.shutdown_args is None
            assert len(scheduler.added) == 7

    asyncio.run(run())
    assert started == [True]
    assert scheduler.shutdown_args == {"wait": False}


# --- start-up check of SECRET_KEY (bug bash #12) -------------------------------------------------


def _app_with(secret_key: str) -> Any:
    """A stand-in for the FastAPI app: the lifespan only reads ``app.state.settings``."""
    return SimpleNamespace(
        state=SimpleNamespace(settings=Settings(_env_file=None, secret_key=secret_key))
    )


@pytest.mark.parametrize("secret_key", ["", "short", "x" * 15])
def test_lifespan_refuses_to_start_without_a_usable_secret_key(
    monkeypatch: pytest.MonkeyPatch, secret_key: str
) -> None:
    built: list[bool] = []
    monkeypatch.setattr(jobs, "build_scheduler", lambda: built.append(True))

    async def run() -> None:
        async with jobs.lifespan(_app_with(secret_key)):
            pass

    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        asyncio.run(run())
    assert built == []  # nothing was started


def test_the_startup_error_never_contains_the_key() -> None:
    with pytest.raises(RuntimeError) as caught:
        jobs.check_startup_config(Settings(_env_file=None, secret_key="abc123"))
    assert "abc123" not in str(caught.value)


def test_a_key_of_exactly_the_minimum_length_is_accepted() -> None:
    jobs.check_startup_config(Settings(_env_file=None, secret_key="k" * 16))
