"""Initial schema: every table of docs/02 (P1 tables included), the extensions and the view.

Owner: M1 | Layer: edge | Status: implemented (T1.3)
Migration `0001`: 28 tables, the three extensions and the view `activity_drl_filter`.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Written explicitly (not pasted autogenerate output). It does not import `app.*`: names, types and
every CHECK list are literal, so this revision never changes meaning when a model or an enum
changes later. A later change to the schema is a new revision (docs/02 §7).

Revision ID: 0001
Revises:
Create Date: 2026-11-17
"""

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# The view M6 reads for the ĐRL filter (docs/02 §4.6; `overall_basis` was added in v1.3, CR-20).
ACTIVITY_DRL_FILTER_VIEW = """\
CREATE VIEW activity_drl_filter AS
SELECT e.activity_id, e.overall_basis, c.code AS category_code, o.basis
FROM drl_evaluations e
JOIN drl_award_options o ON o.evaluation_id = e.id
LEFT JOIN drl_categories c ON c.id = o.category_id
WHERE e.is_current"""


def upgrade() -> None:
    """Create the extensions, the tables (parents first), their indexes and the view."""
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    # M1 users
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
        sa.CheckConstraint("email = lower(email)", name=op.f("ck_users_email_lowercase")),
    )

    # M1 llm_call_logs
    op.create_table(
        "llm_call_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("cache_hit", sa.Boolean(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_call_logs")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_llm_call_logs_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            (
                "purpose IN ('extraction', 'drl_tagger', 'embedding', 'regulation_draft', 'poster', "
                "'timetable', 'change_summary')"
            ),
            name=op.f("ck_llm_call_logs_purpose_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'invalid_output', 'error', 'timeout', 'rate_limited')",
            name=op.f("ck_llm_call_logs_status_valid"),
        ),
        sa.CheckConstraint(
            "user_id IS NULL OR purpose = 'timetable'",
            name=op.f("ck_llm_call_logs_user_id_only_timetable"),
        ),
    )
    op.create_index(op.f("ix_llm_call_logs_created_at"), "llm_call_logs", ["created_at"])

    # M1 llm_cache
    op.create_table(
        "llm_cache",
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("response_json", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("cache_key", name=op.f("pk_llm_cache")),
        sa.CheckConstraint("purpose <> 'timetable'", name=op.f("ck_llm_cache_not_timetable")),
        sa.CheckConstraint(
            (
                "purpose IN ('extraction', 'drl_tagger', 'embedding', 'regulation_draft', 'poster', "
                "'timetable', 'change_summary')"
            ),
            name=op.f("ck_llm_cache_purpose_valid"),
        ),
    )

    # M9 raw_announcements
    op.create_table(
        "raw_announcements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("input_type", sa.Text(), nullable=False),
        sa.Column("submitted_by", sa.Uuid(), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.Text(), nullable=True),
        sa.Column("reference_date", sa.Date(), nullable=False),
        sa.Column("extraction_prompt_version", sa.Text(), nullable=True),
        sa.Column("fetch_status", sa.Text(), nullable=False),
        sa.Column("fetch_error", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "outcome", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_raw_announcements")),
        sa.ForeignKeyConstraint(
            ["submitted_by"],
            ["users.id"],
            name=op.f("fk_raw_announcements_submitted_by_users"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "fetch_status IN ('not_applicable', 'ok', 'failed', 'unsupported', 'blocked')",
            name=op.f("ck_raw_announcements_fetch_status_valid"),
        ),
        sa.CheckConstraint(
            "input_type IN ('text', 'url', 'poster')",
            name=op.f("ck_raw_announcements_input_type_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('received', 'processing', 'done', 'failed')",
            name=op.f("ck_raw_announcements_status_valid"),
        ),
    )
    op.create_index(
        op.f("ix_raw_announcements_content_hash"), "raw_announcements", ["content_hash"]
    )
    op.create_index(
        op.f("ix_raw_announcements_submitted_by_created_at"),
        "raw_announcements",
        ["submitted_by", sa.text("created_at DESC")],
    )
    op.create_index(op.f("ix_raw_announcements_url"), "raw_announcements", ["url"])

    # M2 extraction_runs
    op.create_table(
        "extraction_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("raw_announcement_id", sa.Uuid(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("output_json", postgresql.JSONB(), nullable=True),
        sa.Column(
            "normalized_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "warnings", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extraction_runs")),
        sa.ForeignKeyConstraint(
            ["raw_announcement_id"],
            ["raw_announcements.id"],
            name=op.f("fk_extraction_runs_raw_announcement_id_raw_announcements"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'not_activity', 'invalid', 'failed')",
            name=op.f("ck_extraction_runs_status_valid"),
        ),
    )
    op.create_index(
        op.f("ix_extraction_runs_raw_announcement_id"), "extraction_runs", ["raw_announcement_id"]
    )

    # M6 activities
    op.create_table(
        "activities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("organizer", sa.Text(), nullable=True),
        sa.Column("format", sa.Text(), nullable=True),
        sa.Column("location_text", sa.Text(), nullable=True),
        sa.Column("campus_code", sa.Text(), nullable=True),
        sa.Column("online_platform", sa.Text(), nullable=True),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("start_has_time", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "attendance_requirement", sa.Text(), nullable=False, server_default=sa.text("'unknown'")
        ),
        sa.Column("registration_url", sa.Text(), nullable=True),
        sa.Column("registration_deadline", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "eligibility", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "roles_offered",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("required_evidence", sa.Text(), nullable=True),
        sa.Column(
            "tags",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "explicit_drl",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reject_reason", sa.Text(), nullable=True),
        sa.Column("merged_into_id", sa.Uuid(), nullable=True),
        sa.Column("confidence_level", sa.Text(), nullable=False),
        sa.Column(
            "missing_fields",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "warnings", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "uncertain_fields",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("year_inferred", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "field_evidence",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "field_sources",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("confirmed_by", sa.Uuid(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("embedding", Vector(768), nullable=True),
        sa.Column("canonical_url", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("last_retrieved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activities")),
        sa.ForeignKeyConstraint(
            ["confirmed_by"],
            ["users.id"],
            name=op.f("fk_activities_confirmed_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_activities_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["merged_into_id"],
            ["activities.id"],
            name=op.f("fk_activities_merged_into_id_activities"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            (
                "attendance_requirement IN ('all_sessions', 'any_one_session', 'specific_sessions', "
                "'unknown')"
            ),
            name=op.f("ck_activities_attendance_requirement_valid"),
        ),
        sa.CheckConstraint(
            "confidence_level IN ('high', 'medium', 'low')",
            name=op.f("ck_activities_confidence_level_valid"),
        ),
        sa.CheckConstraint(
            "format IN ('offline', 'online', 'hybrid')", name=op.f("ck_activities_format_valid")
        ),
        sa.CheckConstraint(
            "reject_reason IN ('not_activity', 'expired', 'merged')",
            name=op.f("ck_activities_reject_reason_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'pending_confirmation', 'published', 'rejected', 'cancelled')",
            name=op.f("ck_activities_status_valid"),
        ),
    )
    op.create_index(op.f("ix_activities_canonical_url"), "activities", ["canonical_url"])
    op.create_index(op.f("ix_activities_created_by_status"), "activities", ["created_by", "status"])
    op.create_index(
        op.f("ix_activities_embedding"),
        "activities",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(op.f("ix_activities_status_start_at"), "activities", ["status", "start_at"])
    op.create_index(op.f("ix_activities_tags"), "activities", ["tags"], postgresql_using="gin")
    op.create_index(
        op.f("ix_activities_title_trgm"),
        "activities",
        ["title"],
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    )

    # M9 verification_tasks
    op.create_table(
        "verification_tasks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("candidate_activity_id", sa.Uuid(), nullable=True),
        sa.Column("raw_announcement_id", sa.Uuid(), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("answer", postgresql.JSONB(), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_verification_tasks")),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["activities.id"],
            name=op.f("fk_verification_tasks_activity_id_activities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["candidate_activity_id"],
            ["activities.id"],
            name=op.f("fk_verification_tasks_candidate_activity_id_activities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["raw_announcement_id"],
            ["raw_announcements.id"],
            name=op.f("fk_verification_tasks_raw_announcement_id_raw_announcements"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_verification_tasks_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'answered', 'expired')",
            name=op.f("ck_verification_tasks_status_valid"),
        ),
        sa.CheckConstraint(
            (
                "type IN ('uncertain_fields', 'possible_duplicate', 'conflicting_update', "
                "'report_resolution')"
            ),
            name=op.f("ck_verification_tasks_type_valid"),
        ),
    )
    op.create_index(
        op.f("ix_verification_tasks_activity_id"), "verification_tasks", ["activity_id"]
    )
    op.create_index(op.f("ix_verification_tasks_status"), "verification_tasks", ["status"])
    op.create_index(
        op.f("ix_verification_tasks_user_id_status"), "verification_tasks", ["user_id", "status"]
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_verification_tasks_one_open ON verification_tasks (user_id, type, activity_id, coalesce(payload ->> 'report_field', '')) WHERE status = 'open'"
    )

    # M9 activity_feedback
    op.create_table(
        "activity_feedback",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("field", sa.Text(), nullable=False),
        sa.Column("suggested_value", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'open'")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_feedback")),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["activities.id"],
            name=op.f("fk_activity_feedback_activity_id_activities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_activity_feedback_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "user_id",
            "activity_id",
            "field",
            "kind",
            name=op.f("uq_activity_feedback_user_id_activity_id_field_kind"),
        ),
        sa.CheckConstraint(
            (
                "field IN ('title', 'summary', 'organizer', 'format', 'location', 'start', 'end', "
                "'sessions', 'attendance_requirement', 'registration_deadline', 'registration_url', "
                "'eligibility', 'roles_offered', 'required_evidence', 'tags', 'explicit_drl', "
                "'status', 'all')"
            ),
            name=op.f("ck_activity_feedback_field_valid"),
        ),
        sa.CheckConstraint(
            "kind IN ('wrong', 'correct')", name=op.f("ck_activity_feedback_kind_valid")
        ),
        sa.CheckConstraint(
            "status IN ('open', 'applied', 'kept')", name=op.f("ck_activity_feedback_status_valid")
        ),
        sa.CheckConstraint(
            "char_length(suggested_value) <= 300",
            name=op.f("ck_activity_feedback_suggested_value_max_300"),
        ),
    )
    op.create_index(op.f("ix_activity_feedback_activity_id"), "activity_feedback", ["activity_id"])

    # M6 activity_sessions
    op.create_table(
        "activity_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("start_has_time", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("location_text", sa.Text(), nullable=True),
        sa.Column("campus_code", sa.Text(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_sessions")),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["activities.id"],
            name=op.f("fk_activity_sessions_activity_id_activities"),
            ondelete="CASCADE",
        ),
    )
    op.create_index(op.f("ix_activity_sessions_activity_id"), "activity_sessions", ["activity_id"])

    # M6 activity_source_links
    op.create_table(
        "activity_source_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("raw_announcement_id", sa.Uuid(), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_source_links")),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["activities.id"],
            name=op.f("fk_activity_source_links_activity_id_activities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["raw_announcement_id"],
            ["raw_announcements.id"],
            name=op.f("fk_activity_source_links_raw_announcement_id_raw_announcements"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "activity_id",
            "raw_announcement_id",
            name=op.f("uq_activity_source_links_activity_id_raw_announcement_id"),
        ),
    )

    # M6 activity_revisions
    op.create_table(
        "activity_revisions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("changes", postgresql.JSONB(), nullable=False),
        sa.Column("value_source", sa.Text(), nullable=False),
        sa.Column("is_significant", sa.Boolean(), nullable=False),
        sa.Column("drl_relevant", sa.Boolean(), nullable=False),
        sa.Column("change_summary", sa.Text(), nullable=True),
        sa.Column("source_raw_announcement_id", sa.Uuid(), nullable=True),
        sa.Column("changed_by", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_revisions")),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["activities.id"],
            name=op.f("fk_activity_revisions_activity_id_activities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["changed_by"],
            ["users.id"],
            name=op.f("fk_activity_revisions_changed_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_raw_announcement_id"],
            ["raw_announcements.id"],
            name=op.f("fk_activity_revisions_source_raw_announcement_id_raw_an_33d6"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            (
                "reason IN ('merge', 'refetch', 'user_confirmation', 'conflict_resolution', "
                "'report_correction', 'submitter_edit', 'cancellation')"
            ),
            name=op.f("ck_activity_revisions_reason_valid"),
        ),
        sa.CheckConstraint(
            "value_source IN ('ai', 'user')", name=op.f("ck_activity_revisions_value_source_valid")
        ),
    )
    op.create_index(
        op.f("ix_activity_revisions_activity_id"), "activity_revisions", ["activity_id"]
    )

    # M4 regulation_versions
    op.create_table(
        "regulation_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("is_test_fixture", sa.Boolean(), nullable=False),
        sa.Column("document_reference", sa.Text(), nullable=True),
        sa.Column("term_scope", sa.Text(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("approved_by", sa.Text(), nullable=True),
        sa.Column("file_sha256", sa.Text(), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_regulation_versions")),
        sa.UniqueConstraint("code", name=op.f("uq_regulation_versions_code")),
        sa.CheckConstraint(
            "status IN ('draft', 'active', 'archived')",
            name=op.f("ck_regulation_versions_status_valid"),
        ),
        sa.CheckConstraint(
            "term_scope IN ('semester', 'school_year')",
            name=op.f("ck_regulation_versions_term_scope_valid"),
        ),
    )
    op.create_index(
        op.f("uq_regulation_versions_one_active"),
        "regulation_versions",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    # M4 drl_categories
    op.create_table(
        "drl_categories",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("regulation_version_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("max_points", sa.Numeric(5, 2), nullable=False),
        sa.Column(
            "aliases",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_drl_categories")),
        sa.ForeignKeyConstraint(
            ["regulation_version_id"],
            ["regulation_versions.id"],
            name=op.f("fk_drl_categories_regulation_version_id_regulation_versions"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "regulation_version_id",
            "code",
            name=op.f("uq_drl_categories_regulation_version_id_code"),
        ),
    )

    # M4 drl_rules
    op.create_table(
        "drl_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("regulation_version_id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "conditions", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("points_min", sa.Numeric(5, 2), nullable=True),
        sa.Column("points_max", sa.Numeric(5, 2), nullable=True),
        sa.Column("per_term_cap", sa.Numeric(5, 2), nullable=True),
        sa.Column("citation", sa.Text(), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("specificity", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_drl_rules")),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["drl_categories.id"],
            name=op.f("fk_drl_rules_category_id_drl_categories"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["regulation_version_id"],
            ["regulation_versions.id"],
            name=op.f("fk_drl_rules_regulation_version_id_regulation_versions"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "regulation_version_id", "code", name=op.f("uq_drl_rules_regulation_version_id_code")
        ),
        sa.CheckConstraint("points_max >= 0", name=op.f("ck_drl_rules_points_max_nonnegative")),
        sa.CheckConstraint("points_min >= 0", name=op.f("ck_drl_rules_points_min_nonnegative")),
        sa.CheckConstraint("points_max >= points_min", name=op.f("ck_drl_rules_points_range")),
    )

    # M4 regulation_passages
    op.create_table(
        "regulation_passages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("regulation_version_id", sa.Uuid(), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=True),
        sa.Column("heading", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(768), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_regulation_passages")),
        sa.ForeignKeyConstraint(
            ["regulation_version_id"],
            ["regulation_versions.id"],
            name=op.f("fk_regulation_passages_regulation_version_id_regulation_40eb"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["drl_rules.id"],
            name=op.f("fk_regulation_passages_rule_id_drl_rules"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "char_length(text) <= 1200", name=op.f("ck_regulation_passages_text_max_1200")
        ),
    )
    op.create_index(
        op.f("ix_regulation_passages_embedding"),
        "regulation_passages",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    # M4 notifications
    op.create_table(
        "notifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=True),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("title_vi", sa.Text(), nullable=False),
        sa.Column("message_vi", sa.Text(), nullable=False),
        sa.Column(
            "payload", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["activities.id"],
            name=op.f("fk_notifications_activity_id_activities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_notifications_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("dedupe_key", name=op.f("uq_notifications_dedupe_key")),
        sa.CheckConstraint(
            (
                "type IN ('reminder_deadline', 'reminder_start', 'activity_changed', 'time_unknown', "
                "'verification_needed', 'report_received')"
            ),
            name=op.f("ck_notifications_type_valid"),
        ),
    )
    op.create_index(
        op.f("ix_notifications_due_pending"),
        "notifications",
        ["due_at"],
        postgresql_where=sa.text("delivered_at IS NULL AND NOT cancelled"),
    )
    op.create_index(
        op.f("ix_notifications_user_id_delivered_at"),
        "notifications",
        ["user_id", sa.text("delivered_at DESC")],
    )

    # M5 drl_evaluations
    op.create_table(
        "drl_evaluations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("regulation_version_id", sa.Uuid(), nullable=False),
        sa.Column("evaluator_version", sa.Text(), nullable=False),
        sa.Column(
            "drl_features",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("organizer_level", sa.Text(), nullable=False),
        sa.Column("overall_basis", sa.Text(), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_drl_evaluations")),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["activities.id"],
            name=op.f("fk_drl_evaluations_activity_id_activities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["regulation_version_id"],
            ["regulation_versions.id"],
            name=op.f("fk_drl_evaluations_regulation_version_id_regulation_versions"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "organizer_level IN ('university', 'faculty', 'class', 'external', 'unknown')",
            name=op.f("ck_drl_evaluations_organizer_level_valid"),
        ),
        sa.CheckConstraint(
            "overall_basis IN ('explicit', 'estimated', 'mixed', 'unknown')",
            name=op.f("ck_drl_evaluations_overall_basis_valid"),
        ),
    )
    op.create_index(op.f("ix_drl_evaluations_activity_id"), "drl_evaluations", ["activity_id"])
    op.create_index(
        op.f("uq_drl_evaluations_one_current"),
        "drl_evaluations",
        ["activity_id"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )

    # M5 drl_award_options
    op.create_table(
        "drl_award_options",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("evaluation_id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=True),
        sa.Column("basis", sa.Text(), nullable=False),
        sa.Column("points_min", sa.Numeric(5, 2), nullable=True),
        sa.Column("points_max", sa.Numeric(5, 2), nullable=True),
        sa.Column("role_condition", sa.Text(), nullable=True),
        sa.Column("combination_group", sa.Integer(), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("evidence_excerpt", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_drl_award_options")),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["drl_categories.id"],
            name=op.f("fk_drl_award_options_category_id_drl_categories"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_id"],
            ["drl_evaluations.id"],
            name=op.f("fk_drl_award_options_evaluation_id_drl_evaluations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["drl_rules.id"],
            name=op.f("fk_drl_award_options_rule_id_drl_rules"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "basis IN ('explicit', 'estimated', 'unknown')",
            name=op.f("ck_drl_award_options_basis_valid"),
        ),
        sa.CheckConstraint(
            "confidence IN ('high', 'medium', 'low')",
            name=op.f("ck_drl_award_options_confidence_valid"),
        ),
        sa.CheckConstraint(
            "basis <> 'estimated' OR rule_id IS NOT NULL",
            name=op.f("ck_drl_award_options_estimated_requires_rule"),
        ),
        sa.CheckConstraint(
            "points_max >= 0", name=op.f("ck_drl_award_options_points_max_nonnegative")
        ),
        sa.CheckConstraint(
            "points_min >= 0", name=op.f("ck_drl_award_options_points_min_nonnegative")
        ),
        sa.CheckConstraint(
            "points_max >= points_min", name=op.f("ck_drl_award_options_points_range")
        ),
        sa.CheckConstraint(
            "role_condition IN ('participant', 'volunteer', 'organizer', 'competitor', 'other')",
            name=op.f("ck_drl_award_options_role_condition_valid"),
        ),
    )
    op.create_index(
        op.f("ix_drl_award_options_evaluation_id"), "drl_award_options", ["evaluation_id"]
    )

    # M7 hidden_activities
    op.create_table(
        "hidden_activities",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("user_id", "activity_id", name=op.f("pk_hidden_activities")),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["activities.id"],
            name=op.f("fk_hidden_activities_activity_id_activities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_hidden_activities_user_id_users"),
            ondelete="CASCADE",
        ),
    )

    # M7 calendar_connections
    op.create_table(
        "calendar_connections",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("encrypted_refresh_token", sa.LargeBinary(), nullable=False),
        sa.Column(
            "scopes",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "calendar_ids",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "connected_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_calendar_connections")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_calendar_connections_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "provider IN ('google')", name=op.f("ck_calendar_connections_provider_valid")
        ),
        sa.CheckConstraint(
            "status IN ('active', 'expired', 'revoked')",
            name=op.f("ck_calendar_connections_status_valid"),
        ),
    )

    # M7 calendar_busy_intervals
    op.create_table(
        "calendar_busy_intervals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("calendar_id", sa.Text(), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "imported_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_calendar_busy_intervals")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["calendar_connections.user_id"],
            name=op.f("fk_calendar_busy_intervals_user_id_calendar_connections"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "start_at < end_at", name=op.f("ck_calendar_busy_intervals_range_valid")
        ),
    )
    op.create_index(
        op.f("ix_calendar_busy_intervals_user_id"), "calendar_busy_intervals", ["user_id"]
    )

    # M8 terms
    op.create_table(
        "terms",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_terms")),
        sa.UniqueConstraint("code", name=op.f("uq_terms_code")),
        sa.CheckConstraint("start_date <= end_date", name=op.f("ck_terms_date_range")),
    )
    op.create_index(
        op.f("uq_terms_one_current"),
        "terms",
        ["is_current"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )

    # M5 term_targets
    op.create_table(
        "term_targets",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("term_id", sa.Uuid(), nullable=False),
        sa.Column("target_total", sa.Numeric(5, 2), nullable=False, server_default=sa.text("80")),
        sa.Column("per_category", postgresql.JSONB(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("user_id", "term_id", name=op.f("pk_term_targets")),
        sa.ForeignKeyConstraint(
            ["term_id"],
            ["terms.id"],
            name=op.f("fk_term_targets_term_id_terms"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_term_targets_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "target_total BETWEEN 0 AND 100", name=op.f("ck_term_targets_target_total_range")
        ),
    )

    # M8 student_profiles
    op.create_table(
        "student_profiles",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("faculty_code", sa.Text(), nullable=True),
        sa.Column("cohort", sa.Text(), nullable=True),
        sa.Column(
            "preferred_campus_codes",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "preferred_formats",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "interest_tags",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("current_term_id", sa.Uuid(), nullable=True),
        sa.Column(
            "onboarding_completed", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_student_profiles")),
        sa.ForeignKeyConstraint(
            ["current_term_id"],
            ["terms.id"],
            name=op.f("fk_student_profiles_current_term_id_terms"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_student_profiles_user_id_users"),
            ondelete="CASCADE",
        ),
    )

    # M8 busy_slots
    op.create_table(
        "busy_slots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("term_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("weekday", sa.SmallInteger(), nullable=True),
        sa.Column("start_time", sa.Time(), nullable=True),
        sa.Column("end_time", sa.Time(), nullable=True),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_busy_slots")),
        sa.ForeignKeyConstraint(
            ["term_id"], ["terms.id"], name=op.f("fk_busy_slots_term_id_terms"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_busy_slots_user_id_users"), ondelete="CASCADE"
        ),
        sa.CheckConstraint("start_at < end_at", name=op.f("ck_busy_slots_at_range")),
        sa.CheckConstraint(
            (
                "(kind = 'weekly' AND weekday IS NOT NULL AND start_time IS NOT NULL AND end_time IS "
                "NOT NULL AND start_at IS NULL AND end_at IS NULL) OR (kind = 'one_off' AND weekday "
                "IS NULL AND start_time IS NULL AND end_time IS NULL AND start_at IS NOT NULL AND "
                "end_at IS NOT NULL)"
            ),
            name=op.f("ck_busy_slots_kind_fields"),
        ),
        sa.CheckConstraint("kind IN ('weekly', 'one_off')", name=op.f("ck_busy_slots_kind_valid")),
        sa.CheckConstraint(
            "source IN ('manual', 'timetable_import')", name=op.f("ck_busy_slots_source_valid")
        ),
        sa.CheckConstraint("start_time < end_time", name=op.f("ck_busy_slots_time_range")),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name=op.f("ck_busy_slots_weekday_range")),
    )
    op.create_index(op.f("ix_busy_slots_user_id"), "busy_slots", ["user_id"])

    # M8 participations
    op.create_table(
        "participations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("term_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False, server_default=sa.text("'participant'")),
        sa.Column(
            "selected_session_ids",
            postgresql.ARRAY(sa.Uuid()),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
        sa.Column("evaluation_id_at_planning", sa.Uuid(), nullable=True),
        sa.Column("has_evidence", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "status_history",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_participations")),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["activities.id"],
            name=op.f("fk_participations_activity_id_activities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_id_at_planning"],
            ["drl_evaluations.id"],
            name=op.f("fk_participations_evaluation_id_at_planning_drl_evaluations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["term_id"],
            ["terms.id"],
            name=op.f("fk_participations_term_id_terms"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_participations_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "user_id", "activity_id", name=op.f("uq_participations_user_id_activity_id")
        ),
        sa.CheckConstraint(
            "role IN ('participant', 'volunteer', 'organizer', 'competitor', 'other')",
            name=op.f("ck_participations_role_valid"),
        ),
        sa.CheckConstraint(
            (
                "status IN ('interested', 'planned', 'registered', 'attended', 'confirmed', "
                "'not_awarded', 'withdrawn', 'missed')"
            ),
            name=op.f("ck_participations_status_valid"),
        ),
    )

    # M5 score_entries
    op.create_table(
        "score_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("term_id", sa.Uuid(), nullable=False),
        sa.Column("category_code", sa.Text(), nullable=False),
        sa.Column("regulation_version_id", sa.Uuid(), nullable=False),
        sa.Column("source_type", sa.Text(), nullable=False),
        sa.Column("points", sa.Numeric(5, 2), nullable=False),
        sa.Column("points_max", sa.Numeric(5, 2), nullable=True),
        sa.Column("participation_id", sa.Uuid(), nullable=True),
        sa.Column("award_option_id", sa.Uuid(), nullable=True),
        sa.Column("superseded", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("stage", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_score_entries")),
        sa.ForeignKeyConstraint(
            ["award_option_id"],
            ["drl_award_options.id"],
            name=op.f("fk_score_entries_award_option_id_drl_award_options"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["participation_id"],
            ["participations.id"],
            name=op.f("fk_score_entries_participation_id_participations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["regulation_version_id"],
            ["regulation_versions.id"],
            name=op.f("fk_score_entries_regulation_version_id_regulation_versions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["term_id"],
            ["terms.id"],
            name=op.f("fk_score_entries_term_id_terms"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_score_entries_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("points >= 0", name=op.f("ck_score_entries_points_nonnegative")),
        sa.CheckConstraint("points_max >= points", name=op.f("ck_score_entries_points_range")),
        sa.CheckConstraint(
            "source_type IN ('self_reported', 'system_estimated', 'official')",
            name=op.f("ck_score_entries_source_type_valid"),
        ),
        sa.CheckConstraint(
            "stage IS NULL OR source_type = 'system_estimated'",
            name=op.f("ck_score_entries_stage_only_system_estimated"),
        ),
        sa.CheckConstraint(
            "stage IN ('planned', 'attended')", name=op.f("ck_score_entries_stage_valid")
        ),
    )
    op.create_index(
        op.f("ix_score_entries_user_id_term_id_category_code"),
        "score_entries",
        ["user_id", "term_id", "category_code"],
    )
    op.create_index(
        op.f("uq_score_entries_system_estimated"),
        "score_entries",
        ["participation_id", "award_option_id"],
        unique=True,
        postgresql_where=sa.text("source_type = 'system_estimated'"),
    )

    # M8 evidence
    op.create_table(
        "evidence",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("participation_id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("text_or_url", sa.Text(), nullable=True),
        sa.Column("storage_key", sa.Text(), nullable=True),
        sa.Column("mime_type", sa.Text(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evidence")),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("fk_evidence_owner_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["participation_id"],
            ["participations.id"],
            name=op.f("fk_evidence_participation_id_participations"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("kind IN ('note', 'link', 'file')", name=op.f("ck_evidence_kind_valid")),
        sa.CheckConstraint(
            "size_bytes BETWEEN 0 AND 5242880", name=op.f("ck_evidence_size_bytes_range")
        ),
    )

    op.execute(ACTIVITY_DRL_FILTER_VIEW)


def downgrade() -> None:
    """Drop everything this revision created, in reverse order (the view first)."""
    op.execute("DROP VIEW IF EXISTS activity_drl_filter")
    op.drop_table("evidence")
    op.drop_table("score_entries")
    op.drop_table("participations")
    op.drop_table("busy_slots")
    op.drop_table("student_profiles")
    op.drop_table("term_targets")
    op.drop_table("terms")
    op.drop_table("calendar_busy_intervals")
    op.drop_table("calendar_connections")
    op.drop_table("hidden_activities")
    op.drop_table("drl_award_options")
    op.drop_table("drl_evaluations")
    op.drop_table("notifications")
    op.drop_table("regulation_passages")
    op.drop_table("drl_rules")
    op.drop_table("drl_categories")
    op.drop_table("regulation_versions")
    op.drop_table("activity_revisions")
    op.drop_table("activity_source_links")
    op.drop_table("activity_sessions")
    op.drop_table("activity_feedback")
    op.drop_table("verification_tasks")
    op.drop_table("activities")
    op.drop_table("extraction_runs")
    op.drop_table("raw_announcements")
    op.drop_table("llm_cache")
    op.drop_table("llm_call_logs")
    op.drop_table("users")
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
    op.execute("DROP EXTENSION IF EXISTS pgcrypto")
    op.execute("DROP EXTENSION IF EXISTS vector")
