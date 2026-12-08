"""Scheduled jobs of the ingestion module: source-link monitor and auto-publish (ING-03, C and B), pushed-post queue (Plan 4B).

Owner: M9 | Layer: L5 | Status: implemented (ING-03, written by M3 with M9's agreement; Plan 4B)
Registered by `app/jobs.py` (composition root): the source links at each hour of `run_at_hours`
(Vietnam time) and once at start-up; the pushed-post queue every `facebook_queue.interval_minutes`.
"""

from __future__ import annotations

from datetime import datetime

from app.db import get_session_factory
from app.llm.gateway import llm_status
from app.modules.ingestion import service as _service
from app.modules.ingestion.facebook import load_queue_config
from app.modules.ingestion.sources import (
    auto_publish_new_links,
    load_sources_config,
    refresh_sources,
)


def source_links_run_hours() -> list[int]:
    """Hours of the day, in Vietnam time, when the listing pages are read (`run_at_hours`, sources.yaml)."""
    return load_sources_config().run_at_hours


def refresh_source_links(now: datetime) -> int:
    """[background] Read every enabled listing page once, then auto-publish new articles (option B).

    The auto-publish step runs only with a real, configured LLM (`llm_status() == "ok"`): with the
    fake or replay mode every new article would fail extraction. Returns the number of links found.
    """
    found = refresh_sources(now)
    if llm_status() == "ok":
        auto_publish_new_links(lambda: get_session_factory()())
    return found


def ingest_queue_interval_minutes() -> int:
    """Minutes between two runs of `process-ingest-queue` (`facebook_queue` in ingestion.yaml)."""
    return load_queue_config().interval_minutes


def process_ingest_queue() -> int:
    """[background] One run of the pushed-post queue (Plan 4B); returns the posts finished.

    Like the auto-publish step, it runs only with a real, configured LLM: in fake or replay mode
    every post would fail transcription or extraction and burn its attempts.
    """
    if llm_status() != "ok":
        return 0
    return _service.process_ingest_queue(lambda: get_session_factory()())
