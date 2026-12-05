"""Add durable Discord public feed mappings and work claims."""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "discord_feed_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("guild_id", sa.Text(), nullable=False),
        sa.Column("channel_id", sa.Text(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("first_create_at", sa.DateTime(timezone=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("claim", sa.Uuid()),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("nonce", sa.Text(), nullable=False),
        sa.Column("message_id", sa.Text()),
        sa.Column("fingerprint", sa.Text()),
        sa.Column("outcome", sa.Text()),
        sa.CheckConstraint(
            "state IN ('queued', 'posted', 'needs_review', 'unavailable')",
            name=op.f("ck_discord_feed_entries_state_valid"),
        ),
    )
    op.create_index(
        "uq_discord_feed_target_activity",
        "discord_feed_entries",
        ["guild_id", "channel_id", "activity_id"],
        unique=True,
    )
    op.create_index(
        "ix_discord_feed_due",
        "discord_feed_entries",
        ["guild_id", "channel_id", "state", "due_at"],
    )


def downgrade() -> None:
    op.drop_table("discord_feed_entries")
