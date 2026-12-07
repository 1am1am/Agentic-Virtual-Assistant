"""Scheduler đơn giản: mỗi nguồn có schedule_minutes (0 = chỉ chạy tay).
Nút "Cào ngay" không phụ thuộc vào đây; nó gọi thẳng JobManager.run_now()."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from .config_store import ConfigStore
from .jobs import AlreadyRunning, JobManager


class Scheduler:
    def __init__(self, store: ConfigStore, jobs: JobManager, tick_sec: float = 20):
        self.store, self.jobs, self.tick_sec = store, jobs, tick_sec
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="crawler-scheduler")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def next_run(self, source_id: str) -> str | None:
        src = self.store.get_source(source_id)
        if not src.enabled or src.schedule_minutes == 0:
            return None
        last = self.jobs.last_finished(source_id)
        if not last:
            return datetime.now(timezone.utc).isoformat(timespec="seconds")
        return (datetime.fromisoformat(last) + timedelta(minutes=src.schedule_minutes)).isoformat(timespec="seconds")

    def tick(self) -> list[int]:
        cfg = self.store.load()
        if not cfg.settings.scheduler_enabled:
            return []
        started, now = [], datetime.now(timezone.utc)
        for s in cfg.sources:
            if not s.enabled or s.schedule_minutes == 0 or self.jobs.is_running(s.id):
                continue
            nxt = self.next_run(s.id)
            if nxt and datetime.fromisoformat(nxt) <= now:
                try:
                    started.append(self.jobs.run_now(s.id, trigger="schedule"))
                except AlreadyRunning:
                    pass
        return started

    def _loop(self) -> None:
        while not self._stop.wait(self.tick_sec):
            try:
                self.tick()
            except Exception as e:  # không để scheduler chết vì 1 lỗi
                print(f"[scheduler] lỗi: {e}")
