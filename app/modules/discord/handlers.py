"""Queue public feed jobs after the producer's transaction commits."""

import logging

from app.config import Settings, get_settings
from app.contracts.events import (
    ActivityCancelled,
    ActivityChanged,
    ActivityMerged,
    ActivityPublished,
)
from app.core import events
from app.db import get_session_factory
from app.modules.discord.feed import FeedEvent, enqueue, feed_ready

logger = logging.getLogger(__name__)


def _record(event: FeedEvent) -> None:
    settings = get_settings()
    if not feed_ready(settings):
        return
    try:
        with get_session_factory().begin() as db:
            enqueue(db, settings, event)
    except Exception as exc:
        logger.warning("Discord feed enqueue failed (%s)", type(exc).__name__)


def register(settings: Settings) -> None:
    """The deployment uses one process-wide configuration and one target guild."""
    if feed_ready(settings):
        events.subscribe(ActivityPublished, _record)
        events.subscribe(ActivityChanged, _record)
        events.subscribe(ActivityCancelled, _record)
        events.subscribe(ActivityMerged, _record)
