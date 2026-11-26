"""Scheduler registry of app/jobs.py (T1.4 part 2; IO-19). No database, no real scheduler thread.

Owner: M1 | Layer: test
"""

import asyncio
import threading
from typing import Any

import pytest

from app import jobs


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


def test_register_jobs_adds_the_hourly_drl_sweep_once_per_id() -> None:
    scheduler = FakeScheduler()
    jobs.register_jobs(scheduler)
    assert len(scheduler.added) == 1
    args, kwargs = scheduler.added[0]
    assert args == (jobs.run_drl_sweep, "interval")
    assert kwargs == {
        "hours": 1,
        "id": jobs.DRL_SWEEP_JOB_ID,
        "replace_existing": True,
        "max_instances": 1,
        "coalesce": True,
    }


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


def test_startup_jobs_run_the_sweep_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(jobs, "run_drl_sweep", lambda: calls.append("sweep") or True)
    jobs.run_startup_jobs()
    assert calls == ["sweep"]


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
        async with jobs.lifespan(object()):  # type: ignore[arg-type]
            assert scheduler.started
            assert scheduler.shutdown_args is None
            assert len(scheduler.added) == 1

    asyncio.run(run())
    assert started == [True]
    assert scheduler.shutdown_args == {"wait": False}
