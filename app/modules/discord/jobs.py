"""Single Discord scheduler entry point for the shared provider rate limit."""

import logging
from collections.abc import Callable

from app.config import Settings
from app.db import get_session_factory
from app.modules.discord import feed, links, personal
from app.modules.discord.client import DiscordClient

logger = logging.getLogger(__name__)


def enabled(settings: Settings) -> bool:
    return feed.feed_ready(settings) or links.link_ready(settings)


def runner(settings: Settings) -> Callable[[], None]:
    client = DiscordClient(settings)

    def run() -> None:
        factory = get_session_factory()
        try:
            feed.dispatch(factory, settings, client)
        except Exception as exc:
            logger.warning("Discord feed dispatch failed (%s)", type(exc).__name__)
        if links.link_ready(settings):
            with factory.begin() as db:
                links.purge(db)
        personal.dispatch(factory, settings, client)

    return run
