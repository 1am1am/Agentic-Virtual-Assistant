"""app/core/security.py: hashing, session cookie, CSRF, lockout rules, registration input checks.

No database and no network. Time is frozen with ``timeutil.frozen_clock`` (the cookie signer reads
the same clock), so expiry is tested without sleeping.
"""

import hashlib
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from uuid import UUID

import pytest
from itsdangerous import BadSignature, URLSafeTimedSerializer
from starlette.requests import Request
from starlette.responses import Response

from app.config import Settings
from app.core import security
from app.core.security import (
    LOCK_DURATION,
    MAX_FAILED_LOGINS,
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    LockState,
    SessionData,
)
from app.core.timeutil import frozen_clock

KEY = "k" * 32
T0 = datetime(2026, 11, 18, 3, 0, tzinfo=UTC)
USER_ID = UUID("00000000-0000-0000-0000-0000000000aa")


def _settings(*, secure: bool = False, key: str = KEY) -> Settings:
    return Settings(_env_file=None, secret_key=key, cookie_secure=secure)


def _request(cookie_value: str | None) -> Request:
    headers = []
    if cookie_value is not None:
        headers.append((b"cookie", f"{SESSION_COOKIE_NAME}={cookie_value}".encode()))
    scope = {"type": "http", "method": "GET", "path": "/", "headers": headers, "query_string": b""}
    return Request(scope)


def _cookie_of(response: Response) -> SimpleCookie:
    return SimpleCookie(response.headers["set-cookie"])


# ----------------------------------------------------------------------------- hashing


def test_hash_is_argon2id_and_salted() -> None:
    first = security.hash_password("mật-khẩu-123")
    second = security.hash_password("mật-khẩu-123")
    assert first.startswith("$argon2id$")
    assert first != second  # random salt


def test_verify_password_accepts_right_and_rejects_wrong() -> None:
    hashed = security.hash_password("mật-khẩu-123")  # non-ASCII password
    assert security.verify_password("mật-khẩu-123", hashed) is True
    assert security.verify_password("mật-khẩu-124", hashed) is False
    assert security.verify_password("", hashed) is False


@pytest.mark.parametrize("bad_hash", ["", "plain-text", "$argon2id$broken", "$2b$12$bcrypt-hash"])
def test_verify_password_with_a_bad_hash_is_false_not_an_error(bad_hash: str) -> None:
    assert security.verify_password("whatever-123", bad_hash) is False


def test_needs_rehash() -> None:
    assert security.needs_rehash(security.hash_password("mật-khẩu-123")) is False
    assert security.needs_rehash("not a hash") is True


def test_dummy_verify_returns_none_and_does_not_raise() -> None:
    assert security.dummy_verify("anything-at-all") is None


# ------------------------------------------------------------------------ session cookie


def test_session_round_trip_anonymous_and_logged_in() -> None:
    anonymous = SessionData(csrf="a" * 43)
    logged_in = SessionData(csrf="b" * 43, user_id=USER_ID)
    with frozen_clock(T0):
        assert security.decode_session(security.encode_session(anonymous, KEY), KEY) == anonymous
        assert security.decode_session(security.encode_session(logged_in, KEY), KEY) == logged_in


def test_legacy_stateless_and_database_backed_session_signatures_are_separate() -> None:
    legacy = URLSafeTimedSerializer(
        KEY,
        salt="campusquest.session.v1",
        signer=security._ClockSigner,
        signer_kwargs={"key_derivation": "hmac", "digest_method": hashlib.sha256},
    )
    csrf = "a" * 43
    with frozen_clock(T0):
        old_cookie = legacy.dumps({"c": csrf, "u": str(USER_ID)})
        new_cookie = security.encode_session(
            SessionData(csrf=csrf, user_id=USER_ID, handle=security.new_auth_handle()), KEY
        )
        assert security.decode_session(old_cookie, KEY) is None
        with pytest.raises(BadSignature):
            legacy.loads(new_cookie)


def test_session_is_valid_until_seven_days_and_expires_after() -> None:
    data = SessionData(csrf="a" * 43, user_id=USER_ID)
    with frozen_clock(T0):
        value = security.encode_session(data, KEY)
    with frozen_clock(T0 + timedelta(seconds=SESSION_MAX_AGE_SECONDS - 1)):
        assert security.decode_session(value, KEY) == data
    with frozen_clock(T0 + timedelta(seconds=SESSION_MAX_AGE_SECONDS + 1)):
        assert security.decode_session(value, KEY) is None


def test_session_dated_in_the_future_is_rejected_not_a_crash() -> None:
    """itsdangerous treats a negative age as expired: a clock that jumped back logs the user out."""
    with frozen_clock(T0 + timedelta(hours=1)):
        value = security.encode_session(SessionData(csrf="a" * 43), KEY)
    with frozen_clock(T0):
        assert security.decode_session(value, KEY) is None


def test_tampered_signature_is_rejected() -> None:
    with frozen_clock(T0):
        value = security.encode_session(SessionData(csrf="a" * 43, user_id=USER_ID), KEY)
        payload, signature = value.rsplit(".", 1)
        swapped = "A" if signature[0] != "A" else "B"
        flipped = f"{payload}.{swapped}{signature[1:]}"
        assert security.decode_session(flipped, KEY) is None


def test_payload_swapped_between_two_cookies_is_rejected() -> None:
    """Put user A's payload on user B's timestamp and signature: the signature no longer matches.

    A cookie is ``<payload>.<timestamp>.<signature>``; the payload itself may start with a dot
    (compression marker), so split from the right.
    """
    with frozen_clock(T0):
        a = security.encode_session(SessionData(csrf="a" * 43, user_id=USER_ID), KEY)
        b = security.encode_session(SessionData(csrf="b" * 43), KEY)
    payload_a = a.rsplit(".", 2)[0]
    timestamp_b, signature_b = b.rsplit(".", 2)[1:]
    forged = f"{payload_a}.{timestamp_b}.{signature_b}"
    assert forged != a
    with frozen_clock(T0):
        assert security.decode_session(forged, KEY) is None


def test_cookie_signed_with_another_key_is_rejected() -> None:
    with frozen_clock(T0):
        value = security.encode_session(SessionData(csrf="a" * 43), "x" * 32)
        assert security.decode_session(value, KEY) is None


@pytest.mark.parametrize("garbage", [None, "", "garbage", "a.b.c", "....", "é" * 10])
def test_garbage_cookie_is_none(garbage: str | None) -> None:
    assert security.decode_session(garbage, KEY) is None


@pytest.mark.parametrize(
    "payload",
    [
        ["not", "a", "dict"],
        {"c": "short", "u": None},  # token too short
        {"c": 123, "u": None},  # token not a string
        {"c": "a" * 43, "u": "not-a-uuid"},
        {"c": "a" * 43, "u": 5},
        {"u": None},  # no token
    ],
)
def test_validly_signed_but_malformed_payload_is_none(payload: object) -> None:
    """Defense in depth: even a correctly signed payload must have the exact shape."""
    with frozen_clock(T0):
        value = security._serializer(KEY).dumps(payload)
        assert security.decode_session(value, KEY) is None


@pytest.mark.parametrize("bad_key", ["", "short", "k" * 15])
def test_missing_or_short_secret_key_is_a_configuration_error(bad_key: str) -> None:
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        security.decode_session(None, bad_key)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        security.issue_session(Response(), _settings(key=bad_key))


def test_secret_key_never_appears_in_the_error_message() -> None:
    with pytest.raises(RuntimeError) as caught:
        security.decode_session("x", "abc")
    assert "abc" not in str(caught.value)


def test_issue_session_sets_a_hardened_cookie() -> None:
    response = Response()
    with frozen_clock(T0):
        data = security.issue_session(response, _settings(secure=False), user_id=USER_ID)
    morsel = _cookie_of(response)[SESSION_COOKIE_NAME]
    assert morsel["httponly"] is True
    assert morsel["samesite"].lower() == "lax"
    assert int(morsel["max-age"]) == SESSION_MAX_AGE_SECONDS == 604800
    assert morsel["path"] == "/"
    assert not morsel["secure"]
    assert data.user_id == USER_ID
    with frozen_clock(T0):
        assert security.decode_session(morsel.value, KEY) == data


def test_cookie_secure_flag_follows_settings() -> None:
    response = Response()
    security.issue_session(response, _settings(secure=True))
    assert _cookie_of(response)[SESSION_COOKIE_NAME]["secure"] is True


def test_issue_session_rotates_the_csrf_token_every_time() -> None:
    first = security.issue_session(Response(), _settings())
    second = security.issue_session(Response(), _settings())
    assert first.csrf != second.csrf
    assert len(first.csrf) >= 32


def test_read_session_reads_the_request_cookie() -> None:
    response = Response()
    with frozen_clock(T0):
        data = security.issue_session(response, _settings(), user_id=USER_ID)
        value = _cookie_of(response)[SESSION_COOKIE_NAME].value
        assert security.read_session(_request(value), _settings()) == data
        assert security.read_session(_request(None), _settings()) is None
        assert security.read_session(_request("garbage"), _settings()) is None


def test_ensure_session_keeps_an_existing_session_and_does_not_set_a_cookie() -> None:
    issued = Response()
    with frozen_clock(T0):
        data = security.issue_session(issued, _settings())
        value = _cookie_of(issued)[SESSION_COOKIE_NAME].value
        fresh = Response()
        assert security.ensure_session(_request(value), fresh, _settings()) == data
    assert "set-cookie" not in fresh.headers


def test_ensure_session_starts_an_anonymous_session_when_none_exists() -> None:
    fresh = Response()
    data = security.ensure_session(_request(None), fresh, _settings())
    assert data.user_id is None
    assert SESSION_COOKIE_NAME in fresh.headers["set-cookie"]


def test_clear_session_expires_the_cookie_with_matching_attributes() -> None:
    response = Response()
    security.clear_session(response, _settings(secure=True))
    morsel = _cookie_of(response)[SESSION_COOKIE_NAME]
    assert morsel.value == ""
    assert int(morsel["max-age"]) == 0
    assert morsel["path"] == "/"
    assert morsel["httponly"] is True
    assert morsel["secure"] is True


# ------------------------------------------------------------------------------- CSRF


def test_new_csrf_tokens_are_long_and_unique() -> None:
    tokens = {security.new_csrf_token() for _ in range(50)}
    assert len(tokens) == 50
    assert all(len(token) >= 32 for token in tokens)


def test_verify_csrf_matches_only_the_session_token() -> None:
    session = SessionData(csrf="a" * 43)
    assert security.csrf_token(session) == "a" * 43
    assert security.verify_csrf(session, "a" * 43) is True
    assert security.verify_csrf(session, "a" * 42 + "b") is False
    assert security.verify_csrf(session, "a" * 42) is False  # prefix
    assert security.verify_csrf(session, "a" * 44) is False


@pytest.mark.parametrize("submitted", [None, "", "ắ" * 43])
def test_verify_csrf_missing_empty_or_non_ascii_is_false_without_raising(
    submitted: str | None,
) -> None:
    assert security.verify_csrf(SessionData(csrf="a" * 43), submitted) is False


def test_verify_csrf_without_a_session_is_false() -> None:
    assert security.verify_csrf(None, "a" * 43) is False


# ----------------------------------------------------------------------------- lockout


def test_four_failures_do_not_lock_the_fifth_does() -> None:
    state = LockState()
    for expected in (1, 2, 3, 4):
        state = security.after_failure(state, T0)
        assert state == LockState(failed_count=expected, locked_until=None)
    state = security.after_failure(state, T0)
    assert state.failed_count == MAX_FAILED_LOGINS == 5
    assert state.locked_until == T0 + LOCK_DURATION
    assert timedelta(minutes=15) == LOCK_DURATION


def test_is_locked_boundaries() -> None:
    until = T0 + timedelta(minutes=15)
    assert security.is_locked(until, T0) is True
    assert security.is_locked(until, until - timedelta(microseconds=1)) is True
    assert security.is_locked(until, until) is False  # unlocked at the exact instant
    assert security.is_locked(None, T0) is False


def test_a_failure_while_locked_does_not_extend_the_lock() -> None:
    locked = LockState(failed_count=5, locked_until=T0 + timedelta(minutes=15))
    assert security.after_failure(locked, T0 + timedelta(minutes=5)) == locked


def test_first_failure_after_an_expired_lock_counts_as_one() -> None:
    locked = LockState(failed_count=5, locked_until=T0 + timedelta(minutes=15))
    later = T0 + timedelta(minutes=16)
    assert security.after_failure(locked, later) == LockState(failed_count=1, locked_until=None)


def test_five_more_failures_after_expiry_lock_again() -> None:
    state = LockState(failed_count=5, locked_until=T0 + timedelta(minutes=15))
    later = T0 + timedelta(minutes=20)
    for _ in range(5):
        state = security.after_failure(state, later)
    assert state.locked_until == later + LOCK_DURATION


def test_success_resets_the_counter() -> None:
    assert security.after_success() == LockState(failed_count=0, locked_until=None)


def test_lockout_with_the_frozen_clock_end_to_end() -> None:
    """The route passes timeutil.now(); here the frozen clock plays that role."""
    from app.core.timeutil import now

    state = LockState()
    with frozen_clock(T0):
        for _ in range(5):
            state = security.after_failure(state, now())
        assert security.is_locked(state.locked_until, now()) is True
    with frozen_clock(T0 + timedelta(minutes=15, seconds=1)):
        assert security.is_locked(state.locked_until, now()) is False


def test_lock_minutes_left_rounds_up() -> None:
    until = T0 + timedelta(minutes=15)
    assert security.lock_minutes_left(until, T0) == 15
    assert security.lock_minutes_left(until, T0 + timedelta(seconds=1)) == 15
    assert security.lock_minutes_left(until, until - timedelta(seconds=1)) == 1
    assert security.lock_minutes_left(until, until) == 0
    assert security.lock_minutes_left(None, T0) == 0


# --------------------------------------------------------------------- registration input


def test_normalize_email_strips_and_lowercases() -> None:
    assert security.normalize_email("  Khang.Do@Student.HCMUS.edu.vn \n") == (
        "khang.do@student.hcmus.edu.vn"
    )


@pytest.mark.parametrize(
    "email",
    ["a@b.vn", "khang.do+cq@student.hcmus.edu.vn", "x@y.z.vn", "a" * 64 + "@example.com"],
)
def test_valid_emails(email: str) -> None:
    assert security.email_error(email) is None


@pytest.mark.parametrize(
    "email",
    [
        "",
        "no-at-sign.vn",
        "two@@signs.vn",
        "a@b@c.vn",
        "@nolocal.vn",
        "nodomain@",
        "a@nodot",
        "a@.vn",
        "a@b..vn",
        "a@b.vn.",
        "a b@c.vn",
        "a@b .vn",
        "a\n@b.vn",
        "a\x00@b.vn",
        "a<script>@b.vn",
        '"quoted"@b.vn',
        "a,b@c.vn",
        "a" * 65 + "@example.com",
        "a" * 250 + "@b.vn",
    ],
)
def test_invalid_emails_get_the_vietnamese_message(email: str) -> None:
    assert security.email_error(email) == security.EMAIL_INVALID_VI


def test_password_length_rules() -> None:
    assert security.password_error("1234567") == security.PASSWORD_TOO_SHORT_VI
    assert security.password_error("") == security.PASSWORD_TOO_SHORT_VI
    assert security.password_error("12345678") is None
    assert security.password_error("x" * 128) is None
    assert security.password_error("x" * 129) == security.PASSWORD_TOO_LONG_VI


def test_password_length_counts_characters_not_bytes() -> None:
    assert security.password_error("ẩẩẩẩẩẩẩẩ") is None  # 8 characters, 24 bytes
    assert security.password_error("ẩẩẩẩẩẩẩ") == security.PASSWORD_TOO_SHORT_VI  # 7 characters


def test_messages_are_vietnamese_and_say_what_to_do() -> None:
    assert "Vui lòng" in security.EMAIL_INVALID_VI
    assert "ít nhất 8" in security.PASSWORD_TOO_SHORT_VI
    assert "tối đa 128" in security.PASSWORD_TOO_LONG_VI
