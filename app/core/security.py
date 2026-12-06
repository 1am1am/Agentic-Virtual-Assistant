"""Password hashing (Argon2), signed session cookies, CSRF tokens, login rate limit.

Owner: M1 | Layer: L0 | Status: implemented (T1.5 chunk A: hashing, session cookie, CSRF check, lockout rules, input checks)
Shared platform code (owner M1). Any module may import it.
Contract: docs/01 §8 (authentication, CSRF, brute-force login); docs/modules/M01_Platform_and_LLM_Gateway.md §5, §7; docs/handoff/Module_IO_Rules.md IO-65
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

What lives here
- Passwords: ``hash_password`` / ``verify_password`` (Argon2id via argon2-cffi), ``dummy_verify`` to
  make "unknown email" take as long as "wrong password".
- Session: ONE signed cookie holds CSRF state and an optional sign-in reference. An anonymous visitor gets a
  cookie too (only the CSRF token), so the login and register forms are CSRF-protected. Login and
  logout rotate or clear the cookie. A logged-in cookie carries an opaque handle that require_user
  checks against the current database session.
- CSRF: ``verify_csrf`` compares the submitted token with the one in the session.
- Lockout: pure rules (``is_locked``, ``after_failure``, ``after_success``). The route reads and
  writes ``users.failed_login_count`` / ``users.locked_until`` and COMMITS before raising
  ``RateLimitedError`` (``get_db`` rolls back on error, which would lose the counter).
- Input checks for registration (email, password) with Vietnamese messages.

Rules kept: no ``datetime.now()`` (the clock comes from ``timeutil``, so tests can freeze it); no
secret, password, token or cookie value is ever logged or put in an exception message. The login
thresholds (5 failures, 15 minutes) are fixed by the spec (docs/01 §9), so they are constants here.
"""

import hashlib
import hmac
import math
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from itsdangerous import BadData, TimestampSigner, URLSafeTimedSerializer
from starlette.requests import Request
from starlette.responses import Response

from app.config import Settings
from app.core import timeutil

SESSION_COOKIE_NAME = "cq_session"
SESSION_MAX_AGE_SECONDS = 7 * 24 * 60 * 60  # docs/01 §8: 7 days
CSRF_HEADER_NAME = "X-CSRF-Token"  # sent by HTMX through hx-headers
CSRF_FIELD_NAME = "csrf_token"  # hidden field of every HTML form

MAX_FAILED_LOGINS = 5  # docs/01 §9: 5 failures ...
LOCK_DURATION = timedelta(minutes=15)  # ... lock 15 minutes (M01 §7)

MIN_PASSWORD_LENGTH = 8  # spec AUTH-01
MAX_PASSWORD_LENGTH = 128  # keeps a huge body away from Argon2
MAX_EMAIL_LENGTH = 254
MIN_SECRET_KEY_LENGTH = 16

EMAIL_INVALID_VI = "Email không hợp lệ. Vui lòng kiểm tra lại địa chỉ email."
PASSWORD_TOO_SHORT_VI = (
    f"Mật khẩu phải có ít nhất {MIN_PASSWORD_LENGTH} ký tự. Vui lòng nhập mật khẩu dài hơn."
)
PASSWORD_TOO_LONG_VI = (
    f"Mật khẩu quá dài (tối đa {MAX_PASSWORD_LENGTH} ký tự). Vui lòng nhập mật khẩu ngắn hơn."
)

# Separate database-backed cookies from the pre-T1.15 stateless format, including on rollback.
_SESSION_SALT = "campusquest.session.v2"
_MIN_CSRF_LENGTH = 16  # a session payload with a shorter token is rejected as malformed
_EMAIL_FORBIDDEN_CHARS = frozenset('<>()[]\\,;:"')
_MAX_EMAIL_LOCAL_LENGTH = 64


# --------------------------------------------------------------------------- passwords

_hasher = PasswordHasher()  # argon2-cffi defaults: Argon2id, RFC 9106 low-memory profile


def hash_password(password: str) -> str:
    """Return the Argon2id hash of ``password`` (random salt, so two calls differ).

    >>> hash_password("mat-khau-dai").startswith("$argon2id$")
    True
    """
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Return True if ``password`` matches ``password_hash``; False for a mismatch OR a bad hash.

    Never raises for wrong input, so a corrupt ``password_hash`` in the database is a failed
    login, not a 500. The argument order is (password, hash), the reverse of argon2-cffi's.

    >>> h = hash_password("mat-khau-dai")
    >>> verify_password("mat-khau-dai", h), verify_password("sai", h), verify_password("x", "not a hash")
    (True, False, False)
    """
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Return True if the hash uses weaker parameters than the current ones (re-hash after login).

    >>> needs_rehash(hash_password("mat-khau-dai"))
    False
    """
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


@lru_cache
def _dummy_hash() -> str:
    """A hash of a fixed throwaway string, computed once (about 50 ms) on first use."""
    return _hasher.hash("campusquest-timing-dummy")


def dummy_verify(password: str) -> None:
    """Spend the time of one Argon2 verification and discard the result.

    Called when the email is unknown so that response time does not tell "no such account" from
    "wrong password".
    """
    verify_password(password, _dummy_hash())


# ---------------------------------------------------------------------- session cookie


@dataclass(frozen=True)
class SessionData:
    """Signed CSRF state and, after login, the handle of a DB-backed session."""

    csrf: str = field(repr=False)
    user_id: UUID | None = None
    handle: str | None = field(default=None, repr=False)


class _ClockSigner(TimestampSigner):
    """TimestampSigner that reads time from ``timeutil.now()`` so tests can freeze the clock."""

    def get_timestamp(self) -> int:
        return int(timeutil.now().timestamp())


def _serializer(secret_key: str) -> URLSafeTimedSerializer:
    """Build the cookie serializer. A missing or short key is a configuration error.

    Raises ``RuntimeError`` (a developer error, like ``load_fixture``'s, never shown to users);
    the message does not contain the key.
    """
    if len(secret_key) < MIN_SECRET_KEY_LENGTH:
        raise RuntimeError(
            f"SECRET_KEY is missing or shorter than {MIN_SECRET_KEY_LENGTH} characters; set it in .env"
        )
    return URLSafeTimedSerializer(
        secret_key,
        salt=_SESSION_SALT,
        signer=_ClockSigner,
        signer_kwargs={"key_derivation": "hmac", "digest_method": hashlib.sha256},
    )


def new_csrf_token() -> str:
    """Return a fresh random URL-safe CSRF token (256 bits).

    >>> len(new_csrf_token()) >= 32
    True
    """
    return secrets.token_urlsafe(32)


def new_auth_handle() -> str:
    """Generate a 256-bit URL-safe browser session handle or email code."""

    return secrets.token_urlsafe(32)


def valid_auth_handle(value: str) -> bool:
    """Accept the canonical handle shape before hashing or querying it."""

    return re.fullmatch(r"[A-Za-z0-9_-]{43}", value) is not None


def encode_session(data: SessionData, secret_key: str) -> str:
    """Return the signed, timestamped cookie value for ``data``.

    >>> value = encode_session(SessionData(csrf="a" * 43), "k" * 32)
    >>> decode_session(value, "k" * 32) == SessionData(csrf="a" * 43)
    True
    """
    payload = {"c": data.csrf, "u": str(data.user_id) if data.user_id is not None else None}
    if data.handle is not None:
        payload["s"] = data.handle
    return _serializer(secret_key).dumps(payload)


def decode_session(value: str | None, secret_key: str) -> SessionData | None:
    """Return the session in ``value``, or None if it is absent, forged, expired or malformed.

    Never raises for a bad cookie (only ``RuntimeError`` for a bad ``secret_key``). A cookie is
    expired when it is older than 7 days.

    >>> decode_session("garbage", "k" * 32) is None
    True
    """
    serializer = _serializer(secret_key)  # check the key even when there is no cookie
    if not value:
        return None
    try:
        payload = serializer.loads(value, max_age=SESSION_MAX_AGE_SECONDS)
    except BadData:  # bad signature, expired, or undecodable payload
        return None
    if not isinstance(payload, dict):
        return None
    csrf = payload.get("c")
    raw_user = payload.get("u")
    if not isinstance(csrf, str) or len(csrf) < _MIN_CSRF_LENGTH:
        return None
    if raw_user is None:
        return SessionData(csrf=csrf)
    if not isinstance(raw_user, str):
        return None
    handle = payload.get("s")
    if handle is not None and (not isinstance(handle, str) or not valid_auth_handle(handle)):
        return None
    try:
        return SessionData(csrf=csrf, user_id=UUID(raw_user), handle=handle)
    except ValueError:
        return None


def read_session(request: Request, settings: Settings) -> SessionData | None:
    """Return the valid session of ``request`` or None (no cookie, forged, expired)."""
    return decode_session(request.cookies.get(SESSION_COOKIE_NAME), settings.secret_key)


def issue_session(
    response: Response,
    settings: Settings,
    *,
    user_id: UUID | None = None,
    handle: str | None = None,
) -> SessionData:
    """Start a NEW session on ``response``: new CSRF token, cookie set, data returned.

    ``user_id=None`` is an anonymous session (login and register forms). Call it on login and on
    logout so an old token or cookie never survives a change of identity. Cookie: HttpOnly,
    SameSite=Lax, 7 days, ``Secure`` = ``settings.cookie_secure``.
    """
    data = SessionData(csrf=new_csrf_token(), user_id=user_id, handle=handle)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=encode_session(data, settings.secret_key),
        max_age=SESSION_MAX_AGE_SECONDS,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return data


def ensure_session(request: Request, response: Response, settings: Settings) -> SessionData:
    """Return the request's valid session, or start an anonymous one on ``response``.

    Used by pages that show a form (GET /login, GET /register): an existing session is kept, so a
    second open tab does not invalidate the first tab's token.
    """
    existing = read_session(request, settings)
    if existing is not None:
        return existing
    return issue_session(response, settings)


def clear_session(response: Response, settings: Settings) -> None:
    """Delete the session cookie (same attributes as when it was set)."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


# ------------------------------------------------------------------------------ CSRF


def csrf_token(session: SessionData) -> str:
    """Return the token to place in a hidden form field or in ``hx-headers``."""
    return session.csrf


def verify_csrf(session: SessionData | None, submitted: str | None) -> bool:
    """[pure] Return True only if ``submitted`` equals the session's token (constant-time).

    False when there is no session, no token, or a different token. Non-ASCII input is simply a
    mismatch (``hmac.compare_digest`` on ``str`` would raise, so both sides are compared as bytes).

    >>> s = SessionData(csrf="a" * 43)
    >>> verify_csrf(s, "a" * 43), verify_csrf(s, "b" * 43), verify_csrf(s, None), verify_csrf(None, "a" * 43)
    (True, False, False, False)
    """
    if session is None or not submitted:
        return False
    return hmac.compare_digest(session.csrf.encode("utf-8"), submitted.encode("utf-8"))


# --------------------------------------------------------------------------- lockout


@dataclass(frozen=True)
class LockState:
    """The two ``users`` columns that drive the lockout."""

    failed_count: int = 0
    locked_until: datetime | None = None


def is_locked(locked_until: datetime | None, now: datetime) -> bool:
    """[pure] True while ``now`` is before ``locked_until`` (at the exact instant it is unlocked).

    >>> from datetime import UTC
    >>> t = datetime(2026, 11, 18, 3, 0, tzinfo=UTC)
    >>> is_locked(t + timedelta(seconds=1), t), is_locked(t, t), is_locked(None, t)
    (True, False, False)
    """
    return locked_until is not None and locked_until > now


def after_failure(state: LockState, now: datetime) -> LockState:
    """[pure] Return the state after one wrong password (5 consecutive failures lock 15 minutes).

    - Still locked: returned unchanged (the lock is not extended; the route rejects before this).
    - A lock that has expired restarts the count, so the first failure after it is failure 1.
    - The 5th consecutive failure sets ``locked_until = now + 15 min``; the count stays at 5.

    >>> from datetime import UTC
    >>> t = datetime(2026, 11, 18, 3, 0, tzinfo=UTC)
    >>> s = LockState()
    >>> for _ in range(5):
    ...     s = after_failure(s, t)
    >>> s.failed_count, s.locked_until == t + timedelta(minutes=15)
    (5, True)
    """
    if is_locked(state.locked_until, now):
        return state
    count = 0 if state.locked_until is not None else state.failed_count
    count += 1
    if count >= MAX_FAILED_LOGINS:
        return LockState(failed_count=count, locked_until=now + LOCK_DURATION)
    return LockState(failed_count=count, locked_until=None)


def after_success() -> LockState:
    """[pure] The state after a correct password: counter 0, no lock.

    >>> after_success()
    LockState(failed_count=0, locked_until=None)
    """
    return LockState()


def lock_minutes_left(locked_until: datetime | None, now: datetime) -> int:
    """[pure] Whole minutes to wait, rounded up (0 when not locked), for the Vietnamese message.

    >>> from datetime import UTC
    >>> t = datetime(2026, 11, 18, 3, 0, tzinfo=UTC)
    >>> lock_minutes_left(t + timedelta(seconds=61), t), lock_minutes_left(t, t)
    (2, 0)
    """
    if locked_until is None or not is_locked(locked_until, now):
        return 0
    return max(1, math.ceil((locked_until - now).total_seconds() / 60))


# ------------------------------------------------------------------- registration input


def normalize_email(email: str) -> str:
    """[pure] Strip and lowercase (the column has a CHECK ``email = lower(email)``).

    >>> normalize_email("  Khang@Example.COM ")
    'khang@example.com'
    """
    return email.strip().lower()


def email_error(email: str) -> str | None:
    """[pure] Return a Vietnamese message if the NORMALIZED ``email`` is unusable, else None.

    A deliberately small check (``email-validator`` is not a dependency): at most 254 characters,
    no whitespace or control characters, none of ``<>()[]\\,;:"``, exactly one ``@``, a local part
    of 1 to 64 characters and a domain with a dot and no empty label. Real validation is
    "can the user log in", not "does the mailbox exist".

    >>> email_error("a@b.vn") is None, email_error("a@b") is None, email_error("a b@c.vn") is None
    (True, False, False)
    """
    if not email or len(email) > MAX_EMAIL_LENGTH:
        return EMAIL_INVALID_VI
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in email):
        return EMAIL_INVALID_VI
    if any(ch in _EMAIL_FORBIDDEN_CHARS for ch in email):
        return EMAIL_INVALID_VI
    if email.count("@") != 1:
        return EMAIL_INVALID_VI
    local, domain = email.split("@")
    if not local or len(local) > _MAX_EMAIL_LOCAL_LENGTH:
        return EMAIL_INVALID_VI
    if "." not in domain or any(not label for label in domain.split(".")):
        return EMAIL_INVALID_VI
    return None


def password_error(password: str) -> str | None:
    """[pure] Return a Vietnamese message if ``password`` is shorter than 8 or longer than 128.

    Length is counted in characters, not bytes. No other rules (AUTH-01: minimum 8).

    >>> password_error("1234567") is None, password_error("12345678") is None
    (False, True)
    """
    if len(password) < MIN_PASSWORD_LENGTH:
        return PASSWORD_TOO_SHORT_VI
    if len(password) > MAX_PASSWORD_LENGTH:
        return PASSWORD_TOO_LONG_VI
    return None
