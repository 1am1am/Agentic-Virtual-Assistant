"""Single Discord scheduler entry point for the shared provider rate limit."""

import logging
from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from app.config import Settings
from app.core import timeutil
from app.db import get_session_factory
from app.modules.discord import feed, links, personal
from app.modules.discord.client import DiscordClient

logger = logging.getLogger(__name__)


def enabled(settings: Settings) -> bool:
    return feed.feed_ready(settings) or links.link_ready(settings)


def runner(settings: Settings) -> Callable[[], None]:
    client = DiscordClient(settings)
    cursor: tuple[datetime, UUID] | None = None
    audit_at = timeutil.now()

    def run() -> None:
        nonlocal cursor, audit_at
        factory = get_session_factory()
        try:
            feed.dispatch(factory, settings, client)
        except Exception as exc:
            logger.warning("Discord feed dispatch failed (%s)", type(exc).__name__)
        if links.link_ready(settings):
            with factory.begin() as db:
                links.purge(db)
        personal.dispatch(factory, settings, client)
        if feed.feed_ready(settings) and timeutil.now() >= audit_at:
            with factory.begin() as db:
                next_cursor = feed.audit_publications(db, settings, cursor)
            cursor = next_cursor
            if cursor is None:
                audit_at = timeutil.now() + feed.RESCAN_INTERVAL

    return run
