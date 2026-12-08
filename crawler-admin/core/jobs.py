"""Chạy job cào (bằng tay hoặc theo lịch), lưu lịch sử vào SQLite."""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from .config_store import ConfigStore
from .crawlers import CRAWLERS, Fetch, default_fetch


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class AlreadyRunning(Exception):
    pass


class JobManager:
    def __init__(self, store: ConfigStore, db_path: str | Path, fetch: Fetch = default_fetch):
        self.store = store
        self.fetch = fetch
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        self._running: dict[str, int] = {}  # source_id -> job_id
        self._stop_flags: dict[int, threading.Event] = {}
        self._pool = ThreadPoolExecutor(max_workers=store.load().settings.max_concurrent_jobs)
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id TEXT, source_name TEXT, trigger TEXT,
                status TEXT, items INTEGER DEFAULT 0,
                started_at TEXT, finished_at TEXT, error TEXT, output_file TEXT)""")
            # job đang chạy dở khi server tắt => đánh dấu lỗi
            db.execute(
                "UPDATE jobs SET status='failed', error='Server khởi động lại' "
                "WHERE status IN ('queued','running')"
            )

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _update(self, job_id: int, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._db() as db:
            db.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))

    # ---------- API công khai ----------
    def run_now(self, source_id: str, trigger: str = "manual") -> int:
        """Đưa 1 nguồn vào hàng đợi chạy ngay, bỏ qua lịch. Trả về job_id."""
        src = self.store.get_source(source_id)  # KeyError nếu không có
        with self._lock:
            if source_id in self._running:
                raise AlreadyRunning(source_id)
            with self._db() as db:
                cur = db.execute(
                    "INSERT INTO jobs (source_id, source_name, trigger, status, started_at) "
                    "VALUES (?,?,?,?,?)",
                    (src.id, src.name, trigger, "queued", now_iso()),
                )
                job_id = cur.lastrowid
            self._running[source_id] = job_id
            self._stop_flags[job_id] = threading.Event()
        self._pool.submit(self._execute, job_id, source_id)
        return job_id

    def run_all_now(self, trigger: str = "manual") -> dict:
        started, skipped = [], []
        for s in self.store.load().sources:
            if not s.enabled:
                continue
            try:
                started.append(self.run_now(s.id, trigger))
            except AlreadyRunning:
                skipped.append(s.id)
        return {"job_ids": started, "skipped_running": skipped}

    def stop(self, job_id: int) -> bool:
        ev = self._stop_flags.get(job_id)
        if ev:
            ev.set()
            return True
        return False

    def is_running(self, source_id: str) -> bool:
        return source_id in self._running

    def list_jobs(self, limit: int = 50) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def last_finished(self, source_id: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT started_at FROM jobs WHERE source_id=? AND trigger='schedule' "
                "ORDER BY id DESC LIMIT 1",
                (source_id,),
            ).fetchone()
        return row["started_at"] if row else None

    # ---------- chạy thật ----------
    def _execute(self, job_id: int, source_id: str) -> None:
        stop = self._stop_flags[job_id]
        items, out_path = 0, None
        try:
            cfg = self.store.load()
            src = self.store.get_source(source_id)
            out_dir = Path(cfg.settings.output_dir) / src.id
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-job{job_id}.jsonl"
            self._update(job_id, status="running", output_file=str(out_path))
            crawler = CRAWLERS[src.type]
            with out_path.open("w", encoding="utf-8") as f:
                for item in crawler(src, cfg.settings, self.fetch, stop.is_set):
                    f.write(json.dumps(item, ensure_ascii=False) + "\n")
                    items += 1
                    if items % 10 == 0:
                        self._update(job_id, items=items)
            status = "stopped" if stop.is_set() else "success"
            self._update(job_id, status=status, items=items, finished_at=now_iso())
        except Exception as e:
            self._update(
                job_id, status="failed", items=items, finished_at=now_iso(), error=str(e)[:500]
            )
        finally:
            with self._lock:
                self._running.pop(source_id, None)
                self._stop_flags.pop(job_id, None)

    def shutdown(self) -> None:
        for ev in list(self._stop_flags.values()):
            ev.set()
        self._pool.shutdown(wait=True)
