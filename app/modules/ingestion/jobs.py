"""Scheduled jobs of the ingestion module: source-link monitor and auto-publish (ING-03, C and B).

Owner: M9 | Layer: L5 | Status: implemented (ING-03, written by M3 with M9's agreement)
Registered by `app/jobs.py` (composition root): every `interval_hours` and once at start-up.
"""

from __future__ import annotations

from datetime import datetime

from app.db import get_session_factory
from app.llm.gateway import llm_status
from app.modules.ingestion.sources import (
    auto_publish_new_links,
    load_sources_config,
    refresh_sources,
)


def source_links_interval_hours() -> int:
    """Hours between two checks of the listing pages (`data/config/sources.yaml`, default 3)."""
    return load_sources_config().interval_hours


def refresh_source_links(now: datetime) -> int:
    """[background] Read every enabled listing page once, then auto-publish new articles (option B).

    The auto-publish step runs only with a real, configured LLM (`llm_status() == "ok"`): with the
    fake or replay mode every new article would fail extraction. Returns the number of links found.
    """
    found = refresh_sources(now)
    if llm_status() == "ok":
        auto_publish_new_links(lambda: get_session_factory()())
    return found
