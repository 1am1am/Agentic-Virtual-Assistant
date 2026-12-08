"""Plan 4B: pushed Facebook posts on raw_announcements, queue claim columns and raw_media.

Owner: M9 | Layer: edge | Status: implemented (Plan 4B, needs the Plan 4B CR and M1 review)
Revision ID: 0008
Revises: 0007
Create Date: 2026-12-08

- raw_announcements: source, source_post_id, source_page_id (nullable: text/URL/poster rows keep
  null), claimed_at, attempts (default 0); unique (source, source_post_id) for pushed rows; a
  partial index for the queue.
- raw_media: post images kept only until the queue has transcribed them (IO-57 exception, CR).
"""

import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("raw_announcements", sa.Column("source", sa.Text(), nullable=True))
    op.add_column("raw_announcements", sa.Column("source_post_id", sa.Text(), nullable=True))
    op.add_column("raw_announcements", sa.Column("source_page_id", sa.Text(), nullable=True))
    op.add_column(
        "raw_announcements",
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "raw_announcements",
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_raw_announcements_source_valid"),
        "raw_announcements",
        "source IN ('facebook')",
    )
    op.create_check_constraint(
        op.f("ck_raw_announcements_source_post_id_with_source"),
        "raw_announcements",
        "(source IS NULL) = (source_post_id IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_raw_announcements_attempts_non_negative"),
        "raw_announcements",
        "attempts >= 0",
    )
    op.create_index(
        "uq_raw_announcements_source_post",
        "raw_announcements",
        ["source", "source_post_id"],
        unique=True,
        postgresql_where=sa.text("source IS NOT NULL"),
    )
    op.create_index(
        "ix_raw_announcements_source_queue",
        "raw_announcements",
        ["status", "created_at"],
        postgresql_where=sa.text("source IS NOT NULL AND status IN ('received', 'processing')"),
    )

    op.create_table(
        "raw_media",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("raw_announcement_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("mime", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "mime IN ('image/jpeg', 'image/png', 'image/webp')",
            name=op.f("ck_raw_media_mime_allowed"),
        ),
        sa.CheckConstraint(
            "position >= 0 AND position < 4", name=op.f("ck_raw_media_position_range")
        ),
        sa.ForeignKeyConstraint(
            ["raw_announcement_id"],
            ["raw_announcements.id"],
            name=op.f("fk_raw_media_raw_announcement_id_raw_announcements"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_raw_media")),
    )
    op.create_index(
        "uq_raw_media_raw_position",
        "raw_media",
        ["raw_announcement_id", "position"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table("raw_media")
    op.drop_index("ix_raw_announcements_source_queue", table_name="raw_announcements")
    op.drop_index("uq_raw_announcements_source_post", table_name="raw_announcements")
    op.drop_constraint(
        op.f("ck_raw_announcements_attempts_non_negative"), "raw_announcements", type_="check"
    )
    op.drop_constraint(
        op.f("ck_raw_announcements_source_post_id_with_source"),
        "raw_announcements",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_raw_announcements_source_valid"), "raw_announcements", type_="check"
    )
    for column in ("attempts", "claimed_at", "source_page_id", "source_post_id", "source"):
        op.drop_column("raw_announcements", column)
