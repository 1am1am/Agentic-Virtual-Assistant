"""M1 account policy and transaction helpers for sessions, challenges and throttling."""

import hashlib
import hmac
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, Field
from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core import timeutil
from app.core.security import (
    MAX_PASSWORD_LENGTH,
    SESSION_MAX_AGE_SECONDS,
    SessionData,
    hash_password,
    new_auth_handle,
)
from app.db import get_session_factory
from app.models.platform import AuthChallenge, AuthRateLimit, AuthSession, User

Purpose = Literal["signup", "reset", "verify"]


class AuthPolicy(BaseModel):
    """Operational limits checked when the local policy is loaded."""

    new_password_min_length: int = Field(ge=8, le=MAX_PASSWORD_LENGTH)
    signup_minutes: int = Field(ge=5, le=60)
    verify_minutes: int = Field(ge=5, le=60)
    reset_minutes: int = Field(ge=5, le=30)
    sessions_per_user: int = Field(ge=1, le=50)
    admin_session_hours: int = Field(ge=1, le=24)
    requests_per_ip_per_minute: int = Field(ge=5)
    requests_total_per_minute: int = Field(ge=10)
    email_cooldown_seconds: int = Field(ge=30, le=600)
    blocked_passwords: frozenset[str]


@lru_cache
def auth_policy() -> AuthPolicy:
    path = Path(__file__).resolve().parents[2] / "data" / "config" / "auth.yaml"
    return AuthPolicy.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def new_password_error(password: str, confirmation: str) -> str | None:
    """Validate newly set passwords without altering existing password verification."""

    policy = auth_policy()
    minimum = policy.new_password_min_length
    if not minimum <= len(password) <= MAX_PASSWORD_LENGTH:
        return f"Mật khẩu phải có từ {minimum} đến {MAX_PASSWORD_LENGTH} ký tự."
    if not password.strip() or password.casefold() in policy.blocked_passwords:
        return "Mật khẩu quá dễ đoán. Hãy chọn một cụm từ dài và riêng biệt."
    if password != confirmation:
        return "Hai mật khẩu chưa khớp."
    return None


def digest(handle: str) -> str:
    """Hash a high-entropy handle before it reaches persistent storage."""

    return hashlib.sha256(handle.encode("utf-8")).hexdigest()


def start_session(db: Session, user: User) -> str:
    """Create a session while the caller holds the user row lock or has just inserted it."""

    now = timeutil.now()
    previous = (
        select(AuthSession.digest)
        .where(AuthSession.user_id == user.id, AuthSession.expires_at > now)
        .order_by(AuthSession.expires_at.desc(), AuthSession.digest)
        .limit(auth_policy().sessions_per_user - 1)
    )
    db.execute(
        delete(AuthSession).where(
            AuthSession.user_id == user.id,
            AuthSession.digest.not_in(previous),
        )
    )
    handle = new_auth_handle()
    ttl = (
        timedelta(hours=auth_policy().admin_session_hours)
        if user.role == "admin"
        else timedelta(seconds=SESSION_MAX_AGE_SECONDS)
    )
    expires = now + ttl
    db.add(AuthSession(digest=digest(handle), user_id=user.id, role=user.role, expires_at=expires))
    return handle


def account_is_active(db: Session, user_id: UUID) -> bool:
    """Check an account's active state without returning its identity or session details."""
    return (
        db.scalar(select(User.id).where(User.id == user_id, User.is_active.is_(True))) is not None
    )


def session_is_active(db: Session, session: SessionData, user: User) -> bool:
    """Check expiry, owner and role against the current account."""

    if session.handle is None or session.user_id != user.id or not user.is_active:
        return False
    row = db.get(AuthSession, digest(session.handle))
    return (
        row is not None
        and row.user_id == user.id
        and row.role == user.role
        and row.expires_at > timeutil.now()
    )


def end_session(db: Session, session: SessionData) -> None:
    """Revoke a single browser session."""

    if session.handle is not None:
        db.execute(
            delete(AuthSession).where(
                AuthSession.digest == digest(session.handle), AuthSession.user_id == session.user_id
            )
        )


def set_password(db: Session, user: User, password: str) -> None:
    """Replace the password and revoke all sessions and challenges in the same transaction."""

    user.password_hash = hash_password(password)
    user.password_changed_at = timeutil.now()
    user.failed_login_count = 0
    user.locked_until = None
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.execute(delete(AuthChallenge).where(AuthChallenge.user_id == user.id))


def take_attempt(
    db: Session, secret_key: str, subject: str, maximum: int, window: timedelta
) -> bool:
    """Increment a fixed window atomically using a keyed digest of its subject."""

    bucket = hmac.new(secret_key.encode(), subject.encode(), hashlib.sha256).hexdigest()
    now = timeutil.now()
    expires = now + window
    expired = AuthRateLimit.expires_at <= now
    statement = insert(AuthRateLimit).values(bucket=bucket, hits=1, expires_at=expires)
    hits = db.scalar(
        statement.on_conflict_do_update(
            index_elements=[AuthRateLimit.bucket],
            set_={
                "hits": case((expired, 1), else_=func.least(AuthRateLimit.hits + 1, maximum + 1)),
                "expires_at": case((expired, expires), else_=AuthRateLimit.expires_at),
            },
        ).returning(AuthRateLimit.hits)
    )
    return hits is not None and hits <= maximum


def allow_request(db: Session, secret_key: str, client_ip: str, operation: str) -> bool:
    """Apply IP and service-wide limits before expensive authentication work."""

    policy = auth_policy()
    window = timedelta(minutes=1)
    allowed = take_attempt(
        db, secret_key, f"{operation}:global", policy.requests_total_per_minute, window
    ) and take_attempt(
        db, secret_key, f"{operation}:ip:{client_ip}", policy.requests_per_ip_per_minute, window
    )
    db.commit()  # The budget survives a failed login or validation of the request.
    return allowed


def replace_challenge(
    db: Session, purpose: Purpose, recipient: str, user_id: UUID | None = None
) -> str:
    """Rotate the active challenge for this target. Return the raw code only for delivery."""

    policy = auth_policy()
    minutes = {
        "signup": policy.signup_minutes,
        "reset": policy.reset_minutes,
        "verify": policy.verify_minutes,
    }
    handle = new_auth_handle()
    values = {
        "digest": digest(handle),
        "purpose": purpose,
        "email": recipient if purpose == "signup" else None,
        "user_id": user_id,
        "expires_at": timeutil.now() + timedelta(minutes=minutes[purpose]),
    }
    column = AuthChallenge.email if purpose == "signup" else AuthChallenge.user_id
    db.execute(
        insert(AuthChallenge)
        .values(**values)
        .on_conflict_do_update(
            index_elements=[AuthChallenge.purpose, column],
            set_={"digest": values["digest"], "expires_at": values["expires_at"]},
        )
    )
    return handle


def challenge_account(db: Session, purpose: Purpose, handle: str) -> User | None:
    """Lock the account first so redemption and issuance acquire locks in the same order."""

    owner = db.scalar(
        select(AuthChallenge.user_id).where(
            AuthChallenge.digest == digest(handle),
            AuthChallenge.purpose == purpose,
            AuthChallenge.expires_at > timeutil.now(),
        )
    )
    if owner is None:
        return None
    return db.scalar(select(User).where(User.id == owner).with_for_update())


def consume_challenge(
    db: Session, purpose: Purpose, handle: str, *, user_id: UUID | None = None
) -> AuthChallenge | None:
    """Atomically consume a valid challenge in the caller's transaction."""

    statement = delete(AuthChallenge).where(
        AuthChallenge.digest == digest(handle),
        AuthChallenge.purpose == purpose,
        AuthChallenge.expires_at > timeutil.now(),
    )
    if user_id is not None:
        statement = statement.where(AuthChallenge.user_id == user_id)
    return db.scalar(statement.returning(AuthChallenge))


def purge_expired_auth_state() -> None:
    """Remove expired rows including budgets for addresses and IPs that never return."""

    now: datetime = timeutil.now()
    with get_session_factory()() as db, db.begin():
        for model, key in (
            (AuthRateLimit, AuthRateLimit.bucket),
            (AuthChallenge, AuthChallenge.digest),
            (AuthSession, AuthSession.digest),
        ):
            stale = select(key).where(model.expires_at <= now).with_for_update(skip_locked=True)
            db.execute(delete(model).where(key.in_(stale)))


def change_mail_address(db: Session, user_id: UUID) -> str | None:
    """Return where change emails for this user go, or None when they must not be sent.

    Requires an active account, a verified address and the opt-out not used.
    """
    return db.scalar(
        select(User.email).where(
            User.id == user_id,
            User.is_active.is_(True),
            User.email_verified_at.is_not(None),
            User.email_change_notices.is_(True),
        )
    )


@dataclass(frozen=True)
class UserAccountInfo:
    """Minimal read-only account metadata used by moderation policy checks (L0)."""

    user_id: UUID
    email: str
    created_at: datetime


def get_users_moderation_info(db: Session, user_ids: Sequence[UUID]) -> dict[UUID, UserAccountInfo]:
    """Return ``{user_id: UserAccountInfo}`` for the requested user IDs without exposing secrets."""
    unique_ids = list(dict.fromkeys(user_ids))
    if not unique_ids:
        return {}
    rows = db.scalars(select(User).where(User.id.in_(unique_ids))).all()
    return {
        row.id: UserAccountInfo(
            user_id=row.id,
            email=row.email,
            created_at=row.created_at,
        )
        for row in rows
    }
