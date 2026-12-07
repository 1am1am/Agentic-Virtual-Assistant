"""Add schedule_postponed flag on activities for postponement without a new date.

Owner: M6 | Layer: edge | Status: implemented
Revision ID: 0005
Revises: 0004
Create Date: 2026-12-06
"""

import sqlalchemy as sa

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add activities.schedule_postponed (NOT NULL DEFAULT false)."""
    op.add_column(
        "activities",
        sa.Column(
            "schedule_postponed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    """Drop activities.schedule_postponed."""
    op.drop_column("activities", "schedule_postponed")
