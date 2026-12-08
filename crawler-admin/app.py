"""Admin dashboard cho crawler.
Chạy:  ADMIN_TOKEN=doi-mat-khau FB_PAGE_ACCESS_TOKEN=... uvicorn app:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from core.config_store import ConfigStore, GlobalSettings, SourceIn
from core.crawlers import graph_token
from core.jobs import AlreadyRunning, JobManager
from core.scheduler import Scheduler
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

BASE = Path(__file__).parent
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")

store = ConfigStore(BASE / "crawler_config.json")
jobs = JobManager(store, BASE / "jobs.db")
scheduler = Scheduler(store, jobs)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not ADMIN_TOKEN:
        print("⚠️  Chưa đặt ADMIN_TOKEN: API admin đang mở cho bất kỳ ai truy cập được cổng này.")
    scheduler.start()
    yield
    scheduler.stop()
    jobs.shutdown()


app = FastAPI(title="Crawler Admin", lifespan=lifespan)


def require_admin(x_admin_token: str = Header(default="")) -> None:
    if ADMIN_TOKEN and not secrets.compare_digest(x_admin_token, ADMIN_TOKEN):
        raise HTTPException(401, "Sai admin token")


admin = [Depends(require_admin)]


@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")


@app.get("/api/status", dependencies=admin)
def status():
    cfg = store.load()
    return {
        "scheduler_enabled": cfg.settings.scheduler_enabled,
        "fb_token_set": graph_token() is not None,
        "running": len([s for s in cfg.sources if jobs.is_running(s.id)]),
    }


@app.get("/api/config", dependencies=admin)
def get_config():
    cfg = store.load()
    sources = []
    for s in cfg.sources:
        d = s.model_dump()
        d["running"] = jobs.is_running(s.id)
        d["next_run"] = scheduler.next_run(s.id)
        sources.append(d)
    return {"settings": cfg.settings.model_dump(), "sources": sources}


@app.put("/api/settings", dependencies=admin)
def put_settings(settings: GlobalSettings):
    return store.update_settings(settings).settings


@app.post("/api/sources", dependencies=admin)
def add_source(data: SourceIn):
    return store.add_source(data)


@app.put("/api/sources/{source_id}", dependencies=admin)
def update_source(source_id: str, data: SourceIn):
    try:
        return store.update_source(source_id, data)
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy nguồn") from exc


@app.delete("/api/sources/{source_id}", dependencies=admin)
def delete_source(source_id: str):
    if jobs.is_running(source_id):
        raise HTTPException(409, "Nguồn đang chạy, dừng job trước khi xoá")
    try:
        store.delete_source(source_id)
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy nguồn") from exc
    return {"ok": True}


class RunRequest(BaseModel):
    source_id: str | None = None  # None = tất cả nguồn đang bật


@app.post("/api/crawl/run", dependencies=admin)
def crawl_now(req: RunRequest):
    """Nút 'Cào ngay': chạy lập tức, không chờ lịch."""
    if req.source_id is None:
        return jobs.run_all_now()
    try:
        return {"job_ids": [jobs.run_now(req.source_id)], "skipped_running": []}
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy nguồn") from exc
    except AlreadyRunning as exc:
        raise HTTPException(409, "Nguồn này đang được cào") from exc


@app.post("/api/jobs/{job_id}/stop", dependencies=admin)
def stop_job(job_id: int):
    if not jobs.stop(job_id):
        raise HTTPException(404, "Job không chạy")
    return {"ok": True}


@app.get("/api/jobs", dependencies=admin)
def list_jobs(limit: int = 50):
    return jobs.list_jobs(min(limit, 200))
