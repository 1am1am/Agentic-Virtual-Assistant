"""Record public feed work atomically with the publisher."""

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.contracts.events import (
    ActivityCancelled,
    ActivityChanged,
    ActivityMerged,
    ActivityPublished,
)
from app.core import events
from app.modules.discord.feed import FeedEvent, enqueue, feed_ready


def _record(db: Session, event: FeedEvent) -> None:
    enqueue(db, get_settings(), event)


def register(settings: Settings) -> None:
    """The deployment uses one process-wide configuration and one target guild."""
    if feed_ready(settings):
        events.subscribe_in_transaction(ActivityPublished, _record)
        events.subscribe_in_transaction(ActivityChanged, _record)
        events.subscribe_in_transaction(ActivityCancelled, _record)
        events.subscribe_in_transaction(ActivityMerged, _record)
