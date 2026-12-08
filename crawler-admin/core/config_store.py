"""Lưu cấu hình crawler vào file JSON, validate bằng pydantic."""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

SourceType = Literal["facebook_graph_page", "web"]


class GlobalSettings(BaseModel):
    max_concurrent_jobs: int = Field(2, ge=1, le=10)
    request_delay_sec: float = Field(1.0, ge=0.2, le=60)
    user_agent: str = "HCMUS-CrawlerBot/1.0 (+contact: your-email@example.com)"
    output_dir: str = "data"
    scheduler_enabled: bool = True


class SourceIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    type: SourceType
    # facebook_graph_page: Page ID mà nhóm quản lý; web: URL bắt đầu bằng http(s)
    target: str = Field(..., min_length=1)
    enabled: bool = True
    # 0 = chỉ chạy tay bằng nút "Cào ngay"
    schedule_minutes: int = Field(0, ge=0, le=7 * 24 * 60)
    max_items: int = Field(100, ge=1, le=5000)
    # web: có đi theo link cùng domain không
    follow_links: bool = False

    @field_validator("target")
    @classmethod
    def strip_target(cls, v: str) -> str:
        return v.strip()


class Source(SourceIn):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])


class CrawlerConfig(BaseModel):
    settings: GlobalSettings = GlobalSettings()
    sources: list[Source] = []


class ConfigStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        if not self.path.exists():
            self._save(CrawlerConfig())

    def _save(self, cfg: CrawlerConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def load(self) -> CrawlerConfig:
        with self._lock:
            return CrawlerConfig.model_validate(json.loads(self.path.read_text(encoding="utf-8")))

    def update_settings(self, settings: GlobalSettings) -> CrawlerConfig:
        with self._lock:
            cfg = self.load()
            cfg.settings = settings
            self._save(cfg)
            return cfg

    def add_source(self, data: SourceIn) -> Source:
        with self._lock:
            cfg = self.load()
            src = Source(**data.model_dump())
            cfg.sources.append(src)
            self._save(cfg)
            return src

    def update_source(self, source_id: str, data: SourceIn) -> Source:
        with self._lock:
            cfg = self.load()
            for i, s in enumerate(cfg.sources):
                if s.id == source_id:
                    cfg.sources[i] = Source(id=source_id, **data.model_dump())
                    self._save(cfg)
                    return cfg.sources[i]
            raise KeyError(source_id)

    def delete_source(self, source_id: str) -> None:
        with self._lock:
            cfg = self.load()
            before = len(cfg.sources)
            cfg.sources = [s for s in cfg.sources if s.id != source_id]
            if len(cfg.sources) == before:
                raise KeyError(source_id)
            self._save(cfg)

    def get_source(self, source_id: str) -> Source:
        for s in self.load().sources:
            if s.id == source_id:
                return s
        raise KeyError(source_id)
