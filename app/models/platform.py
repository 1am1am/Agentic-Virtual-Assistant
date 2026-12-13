"""ORM models: users, llm_call_logs, llm_cache.

Owner: M1 | Layer: L0 | Status: implemented (T1.3; users.email_change_notices, migration 0011)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.contracts.enums import LLMCallStatus, LLMPurpose
from app.models.base import (
    Base,
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_check,
)


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A user account (student or admin)."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    display_name: Mapped[str | None]
    role: Mapped[str] = mapped_column(server_default=text("'user'"))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    failed_login_count: Mapped[int] = mapped_column(server_default=text("0"))
    locked_until: Mapped[datetime | None]
    email_verified_at: Mapped[datetime | None]
    password_changed_at: Mapped[datetime | None]
    # Opt-out of emails about changes of planned activities (Account page). On by default.
    email_change_notices: Mapped[bool] = mapped_column(server_default=text("true"))

    __table_args__ = (
        # docs/02: email is stored lowercase. The login code lowercases it (M01 §7); this CHECK
        # makes a code path that forgets to do so fail instead of creating "A@x" next to "a@x".
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint("role IN ('user', 'admin')", name="role"),
    )


class AuthSession(Base):
    """A browser session with only the digest of its random handle stored in Postgres."""

    __tablename__ = "auth_sessions"

    digest: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(index=True)

    __table_args__ = (
        CheckConstraint("role IN ('user', 'admin')", name="role"),
        CheckConstraint("length(digest) = 64", name="digest_length"),
    )


class AuthChallenge(Base):
    """A one-use proof of mailbox access for sign-up, recovery or account verification."""

    __tablename__ = "auth_challenges"

    digest: Mapped[str] = mapped_column(primary_key=True)
    purpose: Mapped[str]
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    email: Mapped[str | None]
    expires_at: Mapped[datetime] = mapped_column(index=True)

    __table_args__ = (
        CheckConstraint("length(digest) = 64", name="digest_length"),
        CheckConstraint(
            "(purpose = 'signup' AND user_id IS NULL AND email IS NOT NULL AND email = lower(email))"
            " OR (purpose IN ('reset', 'verify') AND user_id IS NOT NULL AND email IS NULL)",
            name="target",
        ),
        UniqueConstraint("purpose", "email"),
        UniqueConstraint("purpose", "user_id"),
    )


class AuthRateLimit(Base):
    """A fixed time window for a keyed digest of an authentication limit subject."""

    __tablename__ = "auth_rate_limits"

    bucket: Mapped[str] = mapped_column(primary_key=True)
    hits: Mapped[int]
    expires_at: Mapped[datetime] = mapped_column(index=True)

    __table_args__ = (CheckConstraint("hits > 0", name="positive_hits"),)


class LLMCallLog(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """One row per LLM call, append-only (docs/02 §4.1, QA-02). Never holds prompt text."""

    __tablename__ = "llm_call_logs"

    purpose: Mapped[str]
    model_id: Mapped[str]
    prompt_version: Mapped[str | None]
    input_hash: Mapped[str]
    cache_hit: Mapped[bool]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    latency_ms: Mapped[int]
    status: Mapped[str]
    error: Mapped[str | None]
    # SET NULL: deleting a user keeps the usage statistics but removes the link (docs/02 §6).
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        enum_check("purpose", LLMPurpose),
        enum_check("status", LLMCallStatus),
        # docs/02: user_id is set only for `timetable` (P1 rate limiting); IO rules §10.1.
        CheckConstraint(
            f"user_id IS NULL OR purpose = '{LLMPurpose.TIMETABLE.value}'",
            name="user_id_only_timetable",
        ),
        Index("ix_llm_call_logs_created_at", "created_at"),
    )


class LLMCache(CreatedAtMixin, Base):
    """Cache of validated LLM outputs, keyed by the hash of the request (docs/02 §4.1)."""

    __tablename__ = "llm_cache"

    cache_key: Mapped[str] = mapped_column(primary_key=True)
    purpose: Mapped[str]
    model_id: Mapped[str]
    prompt_version: Mapped[str | None]
    response_json: Mapped[Any] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        enum_check("purpose", LLMPurpose),
        # docs/02: `timetable` is never cached (the pasted text is personal data).
        CheckConstraint(f"purpose <> '{LLMPurpose.TIMETABLE.value}'", name="not_timetable"),
    )
