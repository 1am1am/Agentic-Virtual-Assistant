"""Plan 6: calendar event auto-sync (CampusQuest calendar) columns and calendar_event_links.

Owner: M8 | Layer: edge | Status: implemented (Plan 6, needs the Plan 6 CR and M7 + M1 review)
Revision ID: 0009
Revises: 0008
Create Date: 2026-12-09

- calendar_connections: event_sync_enabled, app_calendar_id, event_sync_error,
  event_sync_pushed_at.
- calendar_event_links: the wanted state of each event the app writes (one row per user x
  activity x session). Only ids and the app-built event body; no event of the student's own.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "calendar_connections",
        sa.Column(
            "event_sync_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.add_column("calendar_connections", sa.Column("app_calendar_id", sa.String(255)))
    op.add_column("calendar_connections", sa.Column("event_sync_error", sa.String(64)))
    op.add_column(
        "calendar_connections",
        sa.Column("event_sync_pushed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "calendar_event_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("session_key", sa.String(36), nullable=False),
        sa.Column("google_event_id", sa.String(64), nullable=False),
        sa.Column("body", postgresql.JSONB(), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=True),
        sa.Column("pushed_hash", sa.String(64), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("restore", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(32), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["calendar_connections.user_id"],
            name=op.f("fk_calendar_event_links_user_id_calendar_connections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_calendar_event_links")),
        sa.UniqueConstraint(
            "user_id", "activity_id", "session_key", name=op.f("uq_calendar_event_link")
        ),
    )
    op.create_index("ix_calendar_event_links_user_id", "calendar_event_links", ["user_id"])
    op.create_index("ix_calendar_event_links_activity_id", "calendar_event_links", ["activity_id"])
    op.create_index(
        "ix_calendar_event_links_pending", "calendar_event_links", ["state", "next_attempt_at"]
    )


def downgrade() -> None:
    op.drop_table("calendar_event_links")
    op.drop_column("calendar_connections", "event_sync_pushed_at")
    op.drop_column("calendar_connections", "event_sync_error")
    op.drop_column("calendar_connections", "app_calendar_id")
    op.drop_column("calendar_connections", "event_sync_enabled")
