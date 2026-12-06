"""Plan 4A moderation: add pending_review, admin_rejected, admin_moderation, moderation_decision CHECKs.

Owner: M9, M6 | Layer: edge | Status: implemented (Plan 4A)
Revision ID: 0004
Revises: 0003
Create Date: 2026-12-05
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Update enum CHECK constraints for moderation workflow (Plan 4A)."""
    op.drop_constraint(op.f("ck_activities_status_valid"), "activities", type_="check")
    op.create_check_constraint(
        op.f("ck_activities_status_valid"),
        "activities",
        "status IN ('draft', 'pending_confirmation', 'pending_review', 'published', 'rejected', "
        "'cancelled')",
    )

    op.drop_constraint(op.f("ck_activities_reject_reason_valid"), "activities", type_="check")
    op.create_check_constraint(
        op.f("ck_activities_reject_reason_valid"),
        "activities",
        "reject_reason IN ('not_activity', 'expired', 'merged', 'admin_rejected')",
    )

    op.drop_constraint(
        op.f("ck_activity_revisions_reason_valid"), "activity_revisions", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_activity_revisions_reason_valid"),
        "activity_revisions",
        "reason IN ('merge', 'refetch', 'user_confirmation', 'conflict_resolution', "
        "'report_correction', 'submitter_edit', 'cancellation', 'admin_moderation')",
    )

    op.drop_constraint(op.f("ck_notifications_type_valid"), "notifications", type_="check")
    op.create_check_constraint(
        op.f("ck_notifications_type_valid"),
        "notifications",
        "type IN ('reminder_deadline', 'reminder_start', 'activity_changed', 'time_unknown', "
        "'verification_needed', 'report_received', 'moderation_decision')",
    )


def downgrade() -> None:
    """Restore pre-moderation CHECK constraints."""
    op.drop_constraint(op.f("ck_notifications_type_valid"), "notifications", type_="check")
    op.create_check_constraint(
        op.f("ck_notifications_type_valid"),
        "notifications",
        "type IN ('reminder_deadline', 'reminder_start', 'activity_changed', 'time_unknown', "
        "'verification_needed', 'report_received')",
    )

    op.drop_constraint(
        op.f("ck_activity_revisions_reason_valid"), "activity_revisions", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_activity_revisions_reason_valid"),
        "activity_revisions",
        "reason IN ('merge', 'refetch', 'user_confirmation', 'conflict_resolution', "
        "'report_correction', 'submitter_edit', 'cancellation')",
    )

    op.drop_constraint(op.f("ck_activities_reject_reason_valid"), "activities", type_="check")
    op.create_check_constraint(
        op.f("ck_activities_reject_reason_valid"),
        "activities",
        "reject_reason IN ('not_activity', 'expired', 'merged')",
    )

    op.drop_constraint(op.f("ck_activities_status_valid"), "activities", type_="check")
    op.create_check_constraint(
        op.f("ck_activities_status_valid"),
        "activities",
        "status IN ('draft', 'pending_confirmation', 'published', 'rejected', 'cancelled')",
    )
