"""Plan 7: the student's own reminder rules for CampusQuest calendar events.

Owner: M8 | Layer: edge | Status: implemented (Plan 7)
Revision ID: 0010
Revises: 0009
Create Date: 2026-12-11

- calendar_connections.reminder_rules (JSONB, nullable): NULL means the default reminders.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "calendar_connections",
        sa.Column("reminder_rules", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("calendar_connections", "reminder_rules")
