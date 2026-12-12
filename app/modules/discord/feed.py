"""Durable, coalesced public feed work. Provider calls run outside DB transactions."""

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from secrets import token_urlsafe
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.contracts.enums import ActivityField, ActivityStatus
from app.contracts.events import (
    ActivityCancelled,
    ActivityChanged,
    ActivityMerged,
    ActivityPublished,
)
from app.core import timeutil
from app.core.errors import NotFoundError
from app.models.discord import DiscordFeedEntry
from app.modules.catalog import service as catalog
from app.modules.discord.client import DiscordClient, Result
from app.modules.discord.config import ready
from app.modules.discord.rendering import activity_embed, message
from app.modules.discord.security import snowflake

logger = logging.getLogger(__name__)
FeedEvent = ActivityCancelled | ActivityChanged | ActivityMerged | ActivityPublished
SCHEDULE_FIELDS = frozenset({ActivityField.START, ActivityField.END, ActivityField.SESSIONS})
CLAIM_TTL = timedelta(seconds=45)
NONCE_WINDOW = timedelta(seconds=90)
RESCAN_INTERVAL = timedelta(minutes=15)
MAX_ATTEMPTS = 5


def feed_ready(settings: Settings) -> bool:
    activation = settings.discord_feed_activated_at
    return bool(
        ready(settings)
        and settings.discord_bot_token.get_secret_value()
        and activation is not None
        and activation.utcoffset() is not None
    )


def _target(settings: Settings):
    return (
        DiscordFeedEntry.guild_id == settings.discord_guild_id,
        DiscordFeedEntry.channel_id == settings.discord_feed_channel_id,
    )


def entry_for(
    db: Session, settings: Settings, activity_id: UUID, *, lock: bool = False
) -> DiscordFeedEntry | None:
    query = select(DiscordFeedEntry).where(
        *_target(settings), DiscordFeedEntry.activity_id == activity_id
    )
    return db.scalar(query.with_for_update() if lock else query)


def _insert(
    db: Session, settings: Settings, activity_id: UUID, *, missing_mapping: bool = False
) -> None:
    db.execute(
        insert(DiscordFeedEntry)
        .values(
            id=uuid4(),
            guild_id=settings.discord_guild_id,
            channel_id=settings.discord_feed_channel_id,
            activity_id=activity_id,
            state="needs_review" if missing_mapping else "queued",
            outcome="missing_mapping" if missing_mapping else None,
            due_at=timeutil.now(),
            attempts=0,
            generation=0,
            nonce=token_urlsafe(16),
        )
        .on_conflict_do_nothing(index_elements=["guild_id", "channel_id", "activity_id"])
    )


def audit_publications(
    db: Session, settings: Settings, after: tuple[datetime, UUID] | None, *, limit: int = 100
) -> tuple[datetime, UUID] | None:
    """Flag missing mappings for review without automatically posting historical content."""
    activation = settings.discord_feed_activated_at
    if not feed_ready(settings) or activation is None:
        return None
    page = catalog.page_publication_ids(db, activation, after, limit=limit)
    if not page:
        return None
    mapped = set(
        db.scalars(
            select(DiscordFeedEntry.activity_id).where(
                *_target(settings), DiscordFeedEntry.activity_id.in_([aid for _, aid in page])
            )
        )
    )
    for _, activity_id in page:
        if activity_id not in mapped:
            _insert(db, settings, activity_id, missing_mapping=True)
    return page[-1] if len(page) == limit else None


def enqueue(db: Session, settings: Settings, event: FeedEvent) -> None:
    """Record only new publications. Edits affect only the current channel's mapped entries."""
    activation = settings.discord_feed_activated_at
    if not feed_ready(settings) or activation is None or event.occurred_at is None:
        return
    if isinstance(event, ActivityPublished):
        if event.occurred_at >= activation:
            _insert(db, settings, event.activity_id)
        return
    activity_id = event.from_activity_id if isinstance(event, ActivityMerged) else event.activity_id
    row = entry_for(db, settings, activity_id, lock=True)
    if row is None or row.state in {"needs_review", "unavailable"}:
        return
    if isinstance(event, ActivityChanged) and SCHEDULE_FIELDS.intersection(event.changed_fields):
        row.changed_at = max(row.changed_at or event.occurred_at, event.occurred_at)
    row.generation += 1
    if row.state == "posted":
        row.state = "queued"
        row.due_at = timeutil.now()


@dataclass(frozen=True)
class FeedWork:
    id: UUID
    claim: UUID
    generation: int
    channel: str
    message_id: str | None
    nonce: str
    payload: dict
    fingerprint: str
    first_create: bool
    verify_only: bool


def _prepare(db: Session, settings: Settings, row: DiscordFeedEntry) -> FeedWork | None:
    now = timeutil.now()
    if row.message_id is None and row.first_create_at and now - row.first_create_at >= NONCE_WINDOW:
        row.state, row.outcome = "needs_review", "unknown_create"
        return None
    try:
        activity = catalog.get_activity(db, row.activity_id, viewer_user_id=None)
    except NotFoundError:
        activity = None
    if activity is None or activity.status not in {
        ActivityStatus.PUBLISHED,
        ActivityStatus.CANCELLED,
    }:
        if row.message_id is None:
            row.state, row.outcome = (
                ("needs_review", "unknown_create")
                if row.first_create_at
                else ("unavailable", "not_public")
            )
            return None
        payload = message("Hoạt động này hiện không còn công khai trên CampusQuest.", embeds=[])
    elif activity.status is ActivityStatus.CANCELLED and row.message_id is None:
        row.state, row.outcome = (
            ("needs_review", "unknown_create")
            if row.first_create_at
            else ("unavailable", "cancelled_before_post")
        )
        return None
    else:
        notice = (
            "Đã hủy"
            if activity.status is ActivityStatus.CANCELLED
            else "Đã đổi lịch"
            if row.changed_at
            else ""
        )
        payload = message(
            "",
            embeds=[
                activity_embed(
                    activity,
                    settings.public_base_url,
                    location=activity.location_text,
                    notice=notice,
                )
            ],
        )
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    verify_only = bool(row.message_id and row.fingerprint == fingerprint)
    row.claim = uuid4()
    row.lease_until = now + CLAIM_TTL
    row.attempts += 1
    first_create = row.message_id is None and row.first_create_at is None
    if first_create:
        row.first_create_at = now
    return FeedWork(
        row.id,
        row.claim,
        row.generation,
        row.channel_id,
        row.message_id,
        row.nonce,
        payload,
        fingerprint,
        first_create,
        verify_only,
    )


def _claim(db: Session, settings: Settings) -> tuple[bool, FeedWork | None]:
    now = timeutil.now()
    stmt = (
        select(DiscordFeedEntry)
        .where(
            *_target(settings),
            DiscordFeedEntry.state.in_(("queued", "posted")),
            DiscordFeedEntry.due_at <= now,
            or_(DiscordFeedEntry.lease_until.is_(None), DiscordFeedEntry.lease_until <= now),
        )
        .order_by(DiscordFeedEntry.due_at, DiscordFeedEntry.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = db.scalar(stmt)
    return (True, _prepare(db, settings, row)) if row else (False, None)


def _record(db: Session, item: FeedWork, result: Result) -> None:
    row = db.get(DiscordFeedEntry, item.id, with_for_update=True)
    if row is None or row.claim != item.claim:
        return
    row.claim = row.lease_until = None
    now = timeutil.now()
    returned_id = result.body.get("id")
    valid_response = (
        returned_id == item.message_id
        if item.verify_only
        else (item.message_id is not None or snowflake(returned_id))
    )
    if 200 <= result.status < 300 and valid_response:
        changed = row.generation != item.generation
        row.message_id = item.message_id or returned_id
        row.fingerprint = item.fingerprint
        row.state, row.outcome, row.attempts = ("queued" if changed else "posted"), "ok", 0
        row.due_at = now if changed else now + RESCAN_INTERVAL
        return
    if result.status == 429:
        if item.first_create:
            row.first_create_at = None
        row.attempts -= 1
        row.state, row.outcome = "queued", "rate_limited"
        row.due_at = now + timedelta(seconds=max(1, result.retry_after or 5))
        return
    transient = result.status == 0 or result.status >= 500 or 200 <= result.status < 300
    if transient and row.attempts < MAX_ATTEMPTS:
        delay = max(5, min(86400, result.retry_after or 0), 2**row.attempts)
        row.state, row.outcome = "queued", "temporary"
        row.due_at = now + timedelta(seconds=delay)
        return
    missing = item.message_id and result.status == 404 and result.body.get("code") == 10008
    row.state, row.outcome = (
        "needs_review",
        "missing_message" if missing else f"http_{result.status}",
    )
    logger.warning("Discord feed entry needs review (ref=%s status=%s)", row.id, result.status)


def dispatch(
    factory: sessionmaker[Session], settings: Settings, client: DiscordClient, *, limit: int = 12
) -> int:
    """Claim and refresh one card at a time. No retargeting or automatic duplicate creation."""
    if not feed_ready(settings) or client.bot_paused():
        return 0
    sent = 0
    for _ in range(limit):
        with factory.begin() as db:
            found, item = _claim(db, settings)
        if not found:
            break
        if item is None:
            continue
        if item.verify_only:
            result = client.request("GET", f"/channels/{item.channel}/messages/{item.message_id}")
        elif item.message_id:
            result = client.edit(item.channel, item.message_id, item.payload)
        else:
            result = client.send(item.channel, item.payload, item.nonce)
        with factory.begin() as db:
            _record(db, item, result)
        sent += 1
        if result.status in {401, 403, 429}:
            break
    return sent


def reconcile(
    db: Session,
    settings: Settings,
    activity_id: UUID,
    *,
    apply: bool = False,
    inspected_absent: bool = False,
    message_id: str | None = None,
    verified_missing_message: str | None = None,
) -> str:
    """Inspect one activity, or queue a reviewed repair for the single configured channel."""
    try:
        activity = catalog.get_activity(db, activity_id, viewer_user_id=None)
    except NotFoundError:
        return "not_public"
    if activity.status != ActivityStatus.PUBLISHED and not (
        activity.status == ActivityStatus.CANCELLED and message_id is not None
    ):
        return "not_public"
    row = entry_for(db, settings, activity_id, lock=apply)
    if not apply:
        return row.state if row else "missing"
    if row and row.lease_until and row.lease_until > timeutil.now():
        return "in_progress"
    if message_id is None and not inspected_absent:
        return "verify_channel_first"
    if row is None:
        _insert(db, settings, activity_id)
        row = entry_for(db, settings, activity_id, lock=True)
        assert row is not None
    if row.message_id is not None and row.message_id not in (message_id, verified_missing_message):
        return "already_mapped"
    row.message_id, row.fingerprint, row.first_create_at = message_id, None, None
    row.state, row.due_at, row.attempts = "queued", timeutil.now(), 0
    row.claim = row.lease_until = None
    row.nonce = token_urlsafe(16)
    return "queued"
