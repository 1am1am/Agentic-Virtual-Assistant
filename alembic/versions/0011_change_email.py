"""Change emails: the student's opt-out and the email state of notifications.

Owner: M1 | Layer: edge | Status: implemented
Revision ID: 0011
Revises: 0010
Create Date: 2026-12-12

- users.email_change_notices (boolean, not null, default true): the opt-out on the Account page.
- notifications.email_attempts / email_next_at / email_sent_at / email_done_at: state of the
  email copy of an `activity_changed` notification.
- ix_notifications_email_pending: partial index of the rows the email job still has to look at.

Existing rows are not back-filled: CHANGE_EMAIL_SINCE keeps old notifications from being sent.
"""

import sqlalchemy as sa

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

_INDEX = "ix_notifications_email_pending"


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "email_change_notices", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
    )
    op.add_column(
        "notifications",
        sa.Column("email_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    for name in ("email_next_at", "email_sent_at", "email_done_at"):
        op.add_column("notifications", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        _INDEX,
        "notifications",
        ["delivered_at"],
        postgresql_where=sa.text(
            "type = 'activity_changed' AND email_done_at IS NULL AND NOT cancelled"
        ),
    )


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="notifications")
    for name in ("email_done_at", "email_sent_at", "email_next_at", "email_attempts"):
        op.drop_column("notifications", name)
    op.drop_column("users", "email_change_notices")
