"""Discord-owned data. Feed mappings survive removal of the underlying Catalog row."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKeyMixin, values_check


class DiscordFeedEntry(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "discord_feed_entries"
    __table_args__ = (
        Index(
            "uq_discord_feed_target_activity", "guild_id", "channel_id", "activity_id", unique=True
        ),
        Index("ix_discord_feed_due", "guild_id", "channel_id", "state", "due_at"),
        values_check("state", ("queued", "posted", "needs_review", "unavailable")),
    )

    guild_id: Mapped[str]
    channel_id: Mapped[str]
    activity_id: Mapped[UUID]
    state: Mapped[str]
    due_at: Mapped[datetime]
    changed_at: Mapped[datetime | None]
    attempts: Mapped[int]
    first_create_at: Mapped[datetime | None]
    lease_until: Mapped[datetime | None]
    claim: Mapped[UUID | None]
    generation: Mapped[int]
    nonce: Mapped[str]
    message_id: Mapped[str | None]
    fingerprint: Mapped[str | None]
    outcome: Mapped[str | None]


class DiscordOAuthRequest(Base):
    __tablename__ = "discord_oauth_requests"

    digest: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    session_digest: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(index=True)
    verified_discord_id: Mapped[str | None]


class DiscordLink(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "discord_links"
    __table_args__ = (Index("ix_discord_links_scan", "app_id", "guild_id", "scanned_at"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    discord_user_id: Mapped[str] = mapped_column(unique=True)
    app_id: Mapped[str]
    guild_id: Mapped[str]
    linked_at: Mapped[datetime]
    changes_since: Mapped[datetime | None]
    reminders_since: Mapped[datetime | None]
    test_requested_at: Mapped[datetime | None]
    test_result: Mapped[str | None]
    test_result_at: Mapped[datetime | None]
    scan_delivered_at: Mapped[datetime | None]
    scan_notification_id: Mapped[UUID | None]
    scanned_at: Mapped[datetime | None]


class DiscordDMJob(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "discord_dm_jobs"
    __table_args__ = (
        UniqueConstraint("link_id", "source_key"),
        Index("ix_discord_dm_jobs_due", "state", "due_at"),
        values_check("kind", ("test", "changes", "reminders")),
        values_check("state", ("queued", "sent", "stopped")),
    )

    link_id: Mapped[UUID] = mapped_column(ForeignKey("discord_links.id", ondelete="CASCADE"))
    source_key: Mapped[str]
    kind: Mapped[str]
    notification_id: Mapped[UUID | None]
    state: Mapped[str]
    outcome: Mapped[str | None]
    due_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    attempts: Mapped[int]
    first_send_at: Mapped[datetime | None]
    claim: Mapped[UUID | None]
    lease_until: Mapped[datetime | None]
