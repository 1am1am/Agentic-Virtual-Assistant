"""Calendar reminders: the student's own time for the same-day popup.

Owner: M7 (written by M1) | Layer: edge | Status: implemented (needs M7 review)
Revision ID: 0010
Revises: 0009
Create Date: 2026-12-11

- calendar_connections.morning_reminder_time: Vietnam local wall-clock time, 06:30 by default.
  Existing rows get the default.
"""

import sqlalchemy as sa

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "calendar_connections",
        sa.Column(
            "morning_reminder_time",
            sa.Time(),
            server_default=sa.text("'06:30:00'"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("calendar_connections", "morning_reminder_time")
