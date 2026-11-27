"""Scheduler registry of app/jobs.py (T1.4 part 2; IO-19). No database, no real scheduler thread.

Owner: M1 | Layer: test
"""

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from app import jobs
from app.config import Settings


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


def test_register_jobs_adds_the_hourly_jobs_once_per_id() -> None:
    scheduler = FakeScheduler()
    jobs.register_jobs(scheduler)
    assert len(scheduler.added) == 3  # 2 hourly jobs + the ING-03 source links
    expected = [
        (jobs.run_drl_sweep, jobs.DRL_SWEEP_JOB_ID),
        (jobs.run_expire_tasks, jobs.VERIFICATION_EXPIRE_JOB_ID),
    ]
    for (args, kwargs), (function, job_id) in zip(scheduler.added[:2], expected, strict=True):
        assert args == (function, "interval")
        assert kwargs == {
            "hours": 1,
            "id": job_id,
            "replace_existing": True,
            "max_instances": 1,
            "coalesce": True,
        }


def test_register_jobs_adds_the_source_links_check_every_three_hours() -> None:
    """ING-03 option C: the listing pages are read every `interval_hours` of sources.yaml (3)."""
    scheduler = FakeScheduler()
    jobs.register_jobs(scheduler)
    args, kwargs = scheduler.added[2]
    assert args == (jobs.run_source_links, "interval")
    assert kwargs == {
        "hours": 3,
        "id": jobs.SOURCE_LINKS_JOB_ID,
        "replace_existing": True,
        "max_instances": 1,
        "coalesce": True,
    }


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


def test_startup_jobs_run_each_job_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(jobs, "run_drl_sweep", lambda: calls.append("sweep") or True)
    monkeypatch.setattr(jobs, "run_expire_tasks", lambda: calls.append("expire") or True)
    monkeypatch.setattr(jobs, "run_source_links", lambda: calls.append("sources") or True)
    jobs.run_startup_jobs()
    assert calls == ["sweep", "expire", "sources"]


def test_one_failing_startup_job_does_not_stop_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(now: object) -> int:
        raise RuntimeError("x")

    ran: list[object] = []
    monkeypatch.setattr(jobs.drl_jobs, "sweep_unevaluated", boom)
    monkeypatch.setattr(jobs.verification_jobs, "expire_tasks", lambda now: ran.append(now) or 0)
    monkeypatch.setattr(jobs, "run_source_links", lambda: True)
    jobs.run_startup_jobs()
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
            assert len(scheduler.added) == 3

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
