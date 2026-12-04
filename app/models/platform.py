"""ORM models: users, llm_call_logs, llm_cache.

Owner: M1 | Layer: L0 | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, text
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

    __table_args__ = (
        # docs/02: email is stored lowercase. The login code lowercases it (M01 §7); this CHECK
        # makes a code path that forgets to do so fail instead of creating "A@x" next to "a@x".
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint("role IN ('user', 'admin')", name="role"),
    )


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
