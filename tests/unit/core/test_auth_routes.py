"""app/core/auth_routes.py against a real PostgreSQL (the throwaway database of tests/unit/core).

Covers register, login (generic errors, lockout, reset, rehash, ``next``), logout, the cookie, CSRF
on the auth forms, and "no secret in the logs". Time is real except where ``frozen_clock`` moves it
forward to test the end of a lock; every request that needs the new time runs inside the ``with``.
"""

import logging
import re
from datetime import timedelta
from http.cookies import SimpleCookie
from typing import Any
from uuid import UUID

import pytest
from argon2 import PasswordHasher
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.contracts.common import CurrentUser
from app.core import deps, timeutil
from app.core.auth_routes import (
    DISPLAY_NAME_TOO_LONG_VI,
    EMAIL_TAKEN_VI,
    LOGIN_FAILED_VI,
    locked_message_vi,
)
from app.core.deps import CSRF_FAILED_VI, require_user
from app.core.security import (
    EMAIL_INVALID_VI,
    PASSWORD_TOO_SHORT_VI,
    SESSION_COOKIE_NAME,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.core.timeutil import frozen_clock
from app.db import session_factory_for
from app.main import create_app
from app.models.platform import User

KEY = "k" * 32
SETTINGS = Settings(_env_file=None, secret_key=KEY)
EMAIL = "khang@example.com"
PASSWORD = "correct-horse"
WRONG = "wrong-password"
TOKEN_RE = re.compile(r'name="csrf_token" value="([^"]*)"')
ALERT_RE = re.compile(r'<p role="alert">(.*?)</p>', re.S)
HTMX = {"HX-Request": "true"}


@pytest.fixture
def factory(pg_models_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> sessionmaker[Session]:
    session_factory = session_factory_for(pg_models_engine)
    monkeypatch.setattr(deps, "get_session_factory", lambda: session_factory)
    return session_factory


@pytest.fixture
def app(factory: sessionmaker[Session]) -> FastAPI:
    application = create_app(SETTINGS)

    @application.get("/me")
    def me(user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        return {"email": user.email, "name": user.display_name or ""}

    return application


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app, follow_redirects=False)


# ------------------------------------------------------------------------------ helpers


def _token(client: TestClient, path: str = "/login") -> str:
    match = TOKEN_RE.search(client.get(path).text)
    assert match, "the form has no CSRF token"
    return match.group(1)


def _post_register(client: TestClient, email: str = EMAIL, password: str = PASSWORD, **extra: Any):
    data = {"csrf_token": _token(client, "/register"), "email": email, "password": password}
    return client.post("/register", data=data | extra)


def _post_login(
    client: TestClient,
    email: str = EMAIL,
    password: str = PASSWORD,
    *,
    headers: dict[str, str] | None = None,
    **extra: Any,
):
    data = {"csrf_token": _token(client), "email": email, "password": password}
    return client.post("/login", data=data | extra, headers=headers)


def _make_user(
    factory: sessionmaker[Session],
    email: str = EMAIL,
    password: str = PASSWORD,
    *,
    password_hash: str | None = None,
    **columns: Any,
) -> UUID:
    with factory() as db:
        user = User(email=email, password_hash=password_hash or hash_password(password), **columns)
        db.add(user)
        db.commit()
        return user.id


def _user(factory: sessionmaker[Session], email: str = EMAIL) -> User | None:
    with factory() as db:
        return db.scalar(select(User).where(User.email == email))


def _count_users(factory: sessionmaker[Session]) -> int:
    with factory() as db:
        return db.scalar(select(func.count()).select_from(User)) or 0


def _alert(response: Any) -> str:
    match = ALERT_RE.search(response.text)
    assert match, "no alert in the page"
    return match.group(1)


def _is_logged_in(client: TestClient) -> bool:
    return client.get("/me").status_code == 200


# ---------------------------------------------------------------------------- form pages


@pytest.mark.parametrize("path", ["/login", "/register"])
def test_form_pages_start_an_anonymous_session_with_a_csrf_token(
    client: TestClient, path: str
) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert TOKEN_RE.search(response.text).group(1)
    morsel = SimpleCookie(response.headers["set-cookie"])[SESSION_COOKIE_NAME]
    assert morsel["httponly"] is True
    assert morsel["samesite"].lower() == "lax"
    assert int(morsel["max-age"]) == 7 * 24 * 3600


def test_a_second_visit_keeps_the_same_token_and_sets_no_new_cookie(client: TestClient) -> None:
    first = client.get("/login")
    second = client.get("/login")
    assert TOKEN_RE.search(first.text).group(1) == TOKEN_RE.search(second.text).group(1)
    assert "set-cookie" not in second.headers


def test_the_cookie_is_secure_when_the_setting_says_so() -> None:
    secure_app = create_app(Settings(_env_file=None, secret_key=KEY, cookie_secure=True))
    response = TestClient(secure_app).get("/login")
    assert SimpleCookie(response.headers["set-cookie"])[SESSION_COOKIE_NAME]["secure"] is True


def test_next_is_kept_in_the_form_only_when_it_is_safe(client: TestClient) -> None:
    kept = client.get("/login?next=/tracker")
    assert 'name="next" value="/tracker"' in kept.text
    assert 'href="/register?next=/tracker"' in kept.text
    query = client.get("/login", params={"next": "/tracker?tab=1&x=2"})
    # "?", "&" and "=" inside next must be escaped, or the link would split into two parameters
    assert 'href="/register?next=/tracker%3Ftab%3D1%26x%3D2"' in query.text
    for unsafe in ("//evil.example", "https://evil.example/x", "/login", "javascript:alert(1)"):
        page = client.get("/login", params={"next": unsafe})
        assert 'name="next"' not in page.text, unsafe


# ------------------------------------------------------------------------------ register


def test_register_creates_the_user_and_logs_in(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    response = _post_register(client, "  Khang@Example.COM ", display_name="  Khang  ")
    assert response.status_code == 303
    # bug bash #13: a new account is not onboarded yet
    assert response.headers["location"] == "/onboarding"
    user = _user(factory)
    assert user is not None
    assert user.email == EMAIL  # stripped and lowercased
    assert user.display_name == "Khang"
    assert user.password_hash.startswith("$argon2id$")
    assert PASSWORD not in user.password_hash
    assert (user.failed_login_count, user.locked_until, user.is_active) == (0, None, True)
    assert client.get("/me").json() == {"email": EMAIL, "name": "Khang"}


def test_register_without_a_display_name_stores_null(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _post_register(client, display_name="   ")
    assert _user(factory).display_name is None


def test_register_duplicate_email_is_a_422_field_error_in_any_case(
    client: TestClient, factory: sessionmaker[Session], app: FastAPI
) -> None:
    _make_user(factory)
    other = TestClient(app, follow_redirects=False)
    response = _post_register(other, "KHANG@Example.com", "another-password")
    assert response.status_code == 422
    assert EMAIL_TAKEN_VI in response.text
    assert f'value="{EMAIL}"' in response.text  # the email is kept
    assert "another-password" not in response.text  # the password never comes back
    assert _count_users(factory) == 1
    assert not _is_logged_in(other)


def test_register_still_works_after_a_duplicate_was_rejected(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    """The SAVEPOINT of the failed insert must not poison the session for the next request."""
    _make_user(factory)
    assert _post_register(client).status_code == 422
    assert _post_register(client, "second@example.com").status_code == 303
    assert _count_users(factory) == 2


@pytest.mark.parametrize(
    ("fields", "field", "message"),
    [
        ({"email": "not-an-email"}, "email", EMAIL_INVALID_VI),
        ({"email": "a b@example.com"}, "email", EMAIL_INVALID_VI),
        ({"password": "1234567"}, "password", PASSWORD_TOO_SHORT_VI),
        ({"password": ""}, "password", PASSWORD_TOO_SHORT_VI),
        ({"display_name": "x" * 101}, "display_name", DISPLAY_NAME_TOO_LONG_VI),
    ],
)
def test_register_field_errors_are_422_and_create_nothing(
    client: TestClient,
    factory: sessionmaker[Session],
    fields: dict[str, str],
    field: str,
    message: str,
) -> None:
    kwargs = {"email": EMAIL, "password": PASSWORD} | fields
    response = _post_register(
        client,
        kwargs.pop("email"),
        kwargs.pop("password"),
        **kwargs,
    )
    assert response.status_code == 422
    assert message in response.text
    assert _count_users(factory) == 0
    assert not _is_logged_in(client)


def test_register_reports_all_field_errors_at_once(client: TestClient) -> None:
    response = _post_register(client, "nope", "short")
    assert EMAIL_INVALID_VI in response.text
    assert PASSWORD_TOO_SHORT_VI in response.text


def test_register_never_echoes_the_password_and_escapes_the_email(client: TestClient) -> None:
    response = _post_register(client, '"><script>alert(1)</script>', "p4ssw0rd-secret")
    assert response.status_code == 422
    assert "p4ssw0rd-secret" not in response.text
    assert "<script>alert(1)</script>" not in response.text


@pytest.mark.parametrize(
    ("next_value", "location"),
    [
        ("/tracker", "/tracker"),
        ("/activities/abc", "/activities/abc"),
        ("/onboarding", "/onboarding"),
        ("//evil.example", "/onboarding"),
        ("https://evil.example/x", "/onboarding"),
        ("/dashboard?x=1", "/dashboard?x=1"),
        ("/dashboard/..%2f..", "/onboarding"),
        ("/login", "/onboarding"),
        ("", "/onboarding"),
    ],
)
def test_register_redirects_to_a_safe_next_or_onboarding(
    client: TestClient, next_value: str, location: str
) -> None:
    response = _post_register(client, next=next_value)
    assert response.status_code == 303
    assert response.headers["location"] == location


def test_register_error_keeps_a_safe_next_and_drops_an_unsafe_one(client: TestClient) -> None:
    kept = _post_register(client, "bad", next="/tracker")
    assert 'name="next" value="/tracker"' in kept.text
    dropped = _post_register(client, "bad", next="//evil.example")
    assert 'name="next"' not in dropped.text


def test_register_htmx_success_is_hx_redirect(client: TestClient) -> None:
    data = {"csrf_token": _token(client, "/register"), "email": EMAIL, "password": PASSWORD}
    response = client.post("/register", data=data, headers=HTMX)
    assert response.status_code == 200
    assert response.headers["hx-redirect"] == "/onboarding"
    assert SESSION_COOKIE_NAME in response.headers["set-cookie"]


def test_register_needs_the_csrf_token(client: TestClient, factory: sessionmaker[Session]) -> None:
    client.get("/register")  # starts the session, so this is a CSRF failure and not "no session"
    response = client.post("/register", data={"email": EMAIL, "password": PASSWORD})
    assert response.status_code == 422
    assert CSRF_FAILED_VI in response.text
    assert _count_users(factory) == 0


def test_register_post_without_any_session_goes_to_login(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    response = client.post("/register", data={"email": EMAIL, "password": PASSWORD})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert _count_users(factory) == 0


# --------------------------------------------------------------------------------- login


def test_login_success_redirects_home_and_starts_a_session(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory, display_name="Khang")
    response = _post_login(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert client.get("/me").json() == {"email": EMAIL, "name": "Khang"}


def test_login_cookie_is_hardened(client: TestClient, factory: sessionmaker[Session]) -> None:
    _make_user(factory)
    morsel = SimpleCookie(_post_login(client).headers["set-cookie"])[SESSION_COOKIE_NAME]
    assert morsel["httponly"] is True
    assert morsel["samesite"].lower() == "lax"
    assert int(morsel["max-age"]) == 604800
    assert morsel["path"] == "/"
    assert not morsel["secure"]  # COOKIE_SECURE=false on http


def test_login_normalizes_the_email(client: TestClient, factory: sessionmaker[Session]) -> None:
    _make_user(factory)
    assert _post_login(client, "  KHANG@Example.COM ").status_code == 303


def test_login_starts_a_new_session_with_a_new_csrf_token(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    before = _token(client)
    assert _post_login(client).status_code == 303
    assert _token(client) != before  # no session fixation


def test_wrong_password_is_422_with_the_generic_message_and_counts(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    response = _post_login(client, password=WRONG)
    assert response.status_code == 422
    assert _alert(response) == LOGIN_FAILED_VI
    assert f'value="{EMAIL}"' in response.text
    assert WRONG not in response.text
    assert _user(factory).failed_login_count == 1
    assert not _is_logged_in(client)


def test_unknown_email_gets_exactly_the_same_answer_as_a_wrong_password(
    client: TestClient, factory: sessionmaker[Session], app: FastAPI
) -> None:
    _make_user(factory)
    wrong = _post_login(client, password=WRONG)
    unknown = _post_login(TestClient(app, follow_redirects=False), "nobody@example.com", WRONG)
    assert (wrong.status_code, _alert(wrong)) == (unknown.status_code, _alert(unknown))
    assert _alert(unknown) == LOGIN_FAILED_VI


def test_four_failures_do_not_lock_and_success_resets_the_counter(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    for expected in (1, 2, 3, 4):
        assert _post_login(client, password=WRONG).status_code == 422
        assert _user(factory).failed_login_count == expected
    assert _user(factory).locked_until is None
    assert _post_login(client).status_code == 303
    user = _user(factory)
    assert (user.failed_login_count, user.locked_until) == (0, None)


def test_fifth_failure_locks_for_15_minutes_with_a_429_and_the_lock_is_stored(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    for _ in range(4):
        _post_login(client, password=WRONG)
    started = timeutil.now()
    response = _post_login(client, password=WRONG)
    assert response.status_code == 429
    assert locked_message_vi(15) in response.text
    user = _user(factory)  # the 429 rolled the request transaction back; the lock must survive
    assert user.failed_login_count == 5
    assert started + timedelta(minutes=14) < user.locked_until < started + timedelta(minutes=16)


def test_correct_password_during_the_lock_is_rejected_and_changes_nothing(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    for _ in range(5):
        _post_login(client, password=WRONG)
    locked_until = _user(factory).locked_until
    response = _post_login(client, password=PASSWORD)
    assert response.status_code == 429
    assert not _is_logged_in(client)
    user = _user(factory)
    assert (user.failed_login_count, user.locked_until) == (5, locked_until)  # not extended


def test_a_lock_message_says_how_long_to_wait(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    for _ in range(5):
        _post_login(client, password=WRONG)
    with frozen_clock(timeutil.now() + timedelta(minutes=10)):
        response = _post_login(client)
    assert response.status_code == 429
    assert locked_message_vi(5) in response.text


def test_the_lock_ends_after_15_minutes(client: TestClient, factory: sessionmaker[Session]) -> None:
    _make_user(factory)
    for _ in range(5):
        _post_login(client, password=WRONG)
    with frozen_clock(timeutil.now() + timedelta(minutes=16)):
        assert _post_login(client).status_code == 303
        assert _is_logged_in(client)
    user = _user(factory)
    assert (user.failed_login_count, user.locked_until) == (0, None)


def test_first_failure_after_an_expired_lock_counts_as_one(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    for _ in range(5):
        _post_login(client, password=WRONG)
    with frozen_clock(timeutil.now() + timedelta(minutes=16)):
        assert _post_login(client, password=WRONG).status_code == 422
    user = _user(factory)
    assert (user.failed_login_count, user.locked_until) == (1, None)


def test_lockout_is_per_account(
    client: TestClient, factory: sessionmaker[Session], app: FastAPI
) -> None:
    _make_user(factory)
    _make_user(factory, "other@example.com")
    for _ in range(5):
        _post_login(client, password=WRONG)
    other = TestClient(app, follow_redirects=False)
    assert _post_login(other, "other@example.com").status_code == 303


def test_deactivated_user_cannot_log_in_and_gets_the_generic_message(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory, is_active=False)
    response = _post_login(client)
    assert response.status_code == 422
    assert _alert(response) == LOGIN_FAILED_VI
    assert _user(factory).failed_login_count == 0
    assert not _is_logged_in(client)


def test_a_corrupt_stored_hash_is_a_failed_login_not_a_500(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory, password_hash="not-an-argon2-hash")
    response = _post_login(client)
    assert response.status_code == 422
    assert _alert(response) == LOGIN_FAILED_VI


def test_an_overlong_password_is_a_generic_failure_without_counting(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    response = _post_login(client, password="x" * 5000)
    assert response.status_code == 422
    assert _alert(response) == LOGIN_FAILED_VI
    assert _user(factory).failed_login_count == 0


def test_an_outdated_hash_is_replaced_after_a_successful_login(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    _make_user(factory, password_hash=weak)
    assert needs_rehash(weak)
    assert _post_login(client).status_code == 303
    new_hash = _user(factory).password_hash
    assert new_hash != weak
    assert not needs_rehash(new_hash)
    assert verify_password(PASSWORD, new_hash)


@pytest.mark.parametrize(
    ("next_value", "location"),
    [
        ("/tracker", "/tracker"),
        ("/tracker?tab=1", "/tracker?tab=1"),
        ("//evil.example", "/"),
        ("https://evil.example/x", "/"),
        ("/dashboard?x=1", "/dashboard?x=1"),
        ("/dashboard/..%2f..", "/"),
        ("//dashboard", "/"),
        ("/login", "/"),
        ("javascript:alert(1)", "/"),
        ("", "/"),
    ],
)
def test_login_redirects_to_a_safe_next_or_home(
    client: TestClient, factory: sessionmaker[Session], next_value: str, location: str
) -> None:
    _make_user(factory)
    response = _post_login(client, next=next_value)
    assert response.status_code == 303
    assert response.headers["location"] == location


def test_login_error_keeps_a_safe_next_in_the_form(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    kept = _post_login(client, password=WRONG, next="/tracker")
    assert 'name="next" value="/tracker"' in kept.text
    dropped = _post_login(client, password=WRONG, next="//evil.example")
    assert 'name="next"' not in dropped.text


def test_login_htmx_success_is_hx_redirect(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    response = _post_login(client, headers=HTMX, next="/tracker")
    assert response.status_code == 200
    assert response.headers["hx-redirect"] == "/tracker"
    assert SESSION_COOKIE_NAME in response.headers["set-cookie"]


def test_login_escapes_the_email_it_echoes(client: TestClient) -> None:
    response = _post_login(client, '"><script>alert(1)</script>', WRONG)
    assert response.status_code == 422
    assert "<script>alert(1)</script>" not in response.text


def test_login_csrf_failure_is_rejected_before_anything_is_counted(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    client.get("/login")
    wrong_token = client.post(
        "/login", data={"csrf_token": "wrong", "email": EMAIL, "password": WRONG}
    )
    no_token = client.post("/login", data={"email": EMAIL, "password": WRONG})
    assert wrong_token.status_code == no_token.status_code == 422
    assert CSRF_FAILED_VI in wrong_token.text
    assert (
        _user(factory).failed_login_count == 0
    )  # a forged cross-site POST cannot lock the account


def test_login_post_without_any_session_goes_to_the_login_page(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    response = client.post("/login", data={"email": EMAIL, "password": PASSWORD})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert not _is_logged_in(client)


# -------------------------------------------------------------------------------- logout


def test_logout_clears_the_cookie_and_the_session_stops_working(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    _make_user(factory)
    _post_login(client)
    assert _is_logged_in(client)
    token = _token(client)
    response = client.post("/logout", data={"csrf_token": token})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    morsel = SimpleCookie(response.headers["set-cookie"])[SESSION_COOKIE_NAME]
    assert morsel.value == "" and int(morsel["max-age"]) == 0
    assert not _is_logged_in(client)


def test_logout_htmx_is_hx_redirect(client: TestClient, factory: sessionmaker[Session]) -> None:
    _make_user(factory)
    _post_login(client)
    token = _token(client)
    response = client.post("/logout", data={"csrf_token": token}, headers=HTMX)
    assert response.status_code == 200
    assert response.headers["hx-redirect"] == "/login"


def test_logout_needs_the_csrf_token(client: TestClient, factory: sessionmaker[Session]) -> None:
    _make_user(factory)
    _post_login(client)
    response = client.post("/logout")
    assert response.status_code == 422
    assert _is_logged_in(client)  # still logged in: a cross-site POST cannot log the user out


def test_logout_when_not_logged_in_goes_to_login(client: TestClient) -> None:
    response = client.post("/logout")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_logout_is_post_only(client: TestClient) -> None:
    assert client.get("/logout").status_code == 405


# ------------------------------------------------------------------------ no secrets in logs


def test_no_password_hash_or_cookie_reaches_the_logs(
    client: TestClient, factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="app"):
        _post_register(client, "log@example.com", "log-secret-password")
        _post_login(client, "log@example.com", "wrong-log-password")
        login = _post_login(client, "log@example.com", "log-secret-password")
    cookie = SimpleCookie(login.headers["set-cookie"])[SESSION_COOKIE_NAME].value
    stored_hash = _user(factory, "log@example.com").password_hash
    for secret in ("log-secret-password", "wrong-log-password", stored_hash, cookie):
        assert secret not in caplog.text
