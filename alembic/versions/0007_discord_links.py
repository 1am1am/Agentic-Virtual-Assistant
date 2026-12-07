"""Add Discord identity linking, consent and personal-delivery records."""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "discord_oauth_requests",
        sa.Column("digest", sa.Text(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("session_digest", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_discord_id", sa.Text()),
    )
    op.create_index(
        "ix_discord_oauth_requests_expires_at", "discord_oauth_requests", ["expires_at"]
    )
    op.create_table(
        "discord_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("discord_user_id", sa.Text(), nullable=False, unique=True),
        sa.Column("app_id", sa.Text(), nullable=False),
        sa.Column("guild_id", sa.Text(), nullable=False),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changes_since", sa.DateTime(timezone=True)),
        sa.Column("reminders_since", sa.DateTime(timezone=True)),
        sa.Column("test_requested_at", sa.DateTime(timezone=True)),
        sa.Column("test_result", sa.Text()),
        sa.Column("test_result_at", sa.DateTime(timezone=True)),
        sa.Column("scan_delivered_at", sa.DateTime(timezone=True)),
        sa.Column("scan_notification_id", sa.Uuid()),
        sa.Column("scanned_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_discord_links_scan", "discord_links", ["app_id", "guild_id", "scanned_at"])
    op.create_table(
        "discord_dm_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "link_id",
            sa.Uuid(),
            sa.ForeignKey("discord_links.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("notification_id", sa.Uuid()),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text()),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("first_send_at", sa.DateTime(timezone=True)),
        sa.Column("claim", sa.Uuid()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("link_id", "source_key"),
        sa.CheckConstraint(
            "kind IN ('test', 'changes', 'reminders')", name=op.f("ck_discord_dm_jobs_kind_valid")
        ),
        sa.CheckConstraint(
            "state IN ('queued', 'sent', 'stopped')", name=op.f("ck_discord_dm_jobs_state_valid")
        ),
    )
    op.create_index("ix_discord_dm_jobs_due", "discord_dm_jobs", ["state", "due_at"])


def downgrade() -> None:
    op.drop_table("discord_dm_jobs")
    op.drop_table("discord_links")
    op.drop_table("discord_oauth_requests")
