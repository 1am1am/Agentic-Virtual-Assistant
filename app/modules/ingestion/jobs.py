"""Scheduled jobs of the ingestion module: the source-link monitor (ING-03, option C).

Owner: M9 | Layer: L5 | Status: implemented (ING-03 option C, written by M3 with M9's agreement)
Registered by `app/jobs.py` (composition root): every `interval_hours` and once at start-up.
"""

from __future__ import annotations

from datetime import datetime

from app.modules.ingestion.sources import load_sources_config, refresh_sources


def source_links_interval_hours() -> int:
    """Hours between two checks of the listing pages (`data/config/sources.yaml`, default 3)."""
    return load_sources_config().interval_hours


def refresh_source_links(now: datetime) -> int:
    """[background] Read every enabled listing page once and keep the newest article links.

    Network only: no database write and no LLM call. Returns the number of links found.
    """
    return refresh_sources(now)
