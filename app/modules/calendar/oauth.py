"""State + PKCE + signed OAuth cookie helpers.

Owner: M7 | Layer: L2 | Status: implemented (T7.6)
Private to this module: other modules must not import it.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from uuid import UUID

from itsdangerous import BadData, TimestampSigner, URLSafeTimedSerializer

from app.core import timeutil

FREEBUSY_SCOPE = "https://www.googleapis.com/auth/calendar.freebusy"
CALENDAR_LIST_SCOPE = "https://www.googleapis.com/auth/calendar.calendarlist.readonly"
READONLY_FALLBACK_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
SCOPES: tuple[str, ...] = (FREEBUSY_SCOPE, CALENDAR_LIST_SCOPE)
# Plan 6: lets the app write only to a secondary calendar it created itself.
EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.app.created"
EVENT_SYNC_SCOPES: tuple[str, ...] = (*SCOPES, EVENTS_SCOPE)

OAUTH_COOKIE_NAME = "cq_cal_oauth"
PURPOSES = frozenset({"connect", "event_sync"})
OAUTH_COOKIE_MAX_AGE = 600  # 10 minutes to finish the Google consent flow
_OAUTH_COOKIE_SALT = "campusquest.calendar.oauth.v1"
_MIN_SECRET_KEY_LENGTH = 16


@dataclass(frozen=True)
class OAuthStatePayload:
    """Short-lived signed payload binding an OAuth attempt to one student and PKCE verifier."""

    state: str
    code_verifier: str
    user_id: UUID
    next_path: str
    purpose: str = "connect"  # "connect" (free/busy) or "event_sync" (Plan 6)


class _ClockSigner(TimestampSigner):
    """TimestampSigner reading ``timeutil.now()`` so tests can freeze the clock."""

    def get_timestamp(self) -> int:
        return int(timeutil.now().timestamp())


def generate_state() -> str:
    """Return a fresh URL-safe OAuth CSRF state parameter."""
    return secrets.token_urlsafe(32)


def generate_code_verifier() -> str:
    """Return a fresh RFC 7636 PKCE code_verifier (86 URL-safe chars, within 43..128)."""
    return secrets.token_urlsafe(64)


def make_code_challenge(code_verifier: str) -> str:
    """Derive the S256 PKCE code_challenge (unpadded base64url SHA-256) from ``code_verifier``."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def verify_state(state: str | None, expected_state: str | None) -> bool:
    """Constant-time check that ``state`` and ``expected_state`` are non-empty and identical."""
    if not state or not expected_state:
        return False
    return secrets.compare_digest(state, expected_state)


def _serializer(secret_key: str) -> URLSafeTimedSerializer:
    if len(secret_key) < _MIN_SECRET_KEY_LENGTH:
        raise RuntimeError(
            f"SECRET_KEY is missing or shorter than {_MIN_SECRET_KEY_LENGTH} characters; set it in .env"
        )
    return URLSafeTimedSerializer(
        secret_key,
        salt=_OAUTH_COOKIE_SALT,
        signer=_ClockSigner,
        signer_kwargs={"key_derivation": "hmac", "digest_method": hashlib.sha256},
    )


def encode_oauth_cookie(payload: OAuthStatePayload, secret_key: str) -> str:
    """Serialize and sign ``OAuthStatePayload`` for the short-lived HttpOnly OAuth cookie."""
    raw = {
        "s": payload.state,
        "v": payload.code_verifier,
        "u": str(payload.user_id),
        "n": payload.next_path,
        "p": payload.purpose,
    }
    return _serializer(secret_key).dumps(raw)


def decode_oauth_cookie(
    value: str | None, secret_key: str, *, max_age: int = OAUTH_COOKIE_MAX_AGE
) -> OAuthStatePayload | None:
    """Verify and unpack ``value``, returning ``None`` when absent, expired, forged or malformed."""
    serializer = _serializer(secret_key)
    if not value:
        return None
    try:
        raw = serializer.loads(value, max_age=max_age)
    except BadData:
        return None
    if not isinstance(raw, dict):
        return None
    state = raw.get("s")
    verifier = raw.get("v")
    raw_user = raw.get("u")
    next_path = raw.get("n")
    purpose = raw.get("p", "connect")  # cookies issued before Plan 6 have no "p"
    if not isinstance(purpose, str) or purpose not in PURPOSES:
        return None
    if (
        not isinstance(state, str)
        or not state
        or not isinstance(verifier, str)
        or not verifier
        or not isinstance(raw_user, str)
        or not isinstance(next_path, str)
    ):
        return None
    try:
        user_id = UUID(raw_user)
    except ValueError:
        return None
    return OAuthStatePayload(
        state=state,
        code_verifier=verifier,
        user_id=user_id,
        next_path=next_path,
        purpose=purpose,
    )
