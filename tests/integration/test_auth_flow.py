"""Authentication end to end (AUTH-01, AUTH-02): the real app, a real database, real cookies.

Each test plays one or two "browsers" (TestClients with their own cookie jar) through a whole
journey: register, log in, reach a protected page, log out, get revoked, restart the app. The
detailed behaviour of each route is in tests/unit/core/test_auth_routes.py; here the point is that
the pieces work TOGETHER. Time is real, except where ``frozen_clock`` jumps forward.
"""

import re
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.contracts.common import CurrentUser
from app.core import timeutil
from app.core.auth_routes import EMAIL_TAKEN_VI, LOGIN_FAILED_VI
from app.core.deps import require_user
from app.core.security import SESSION_COOKIE_NAME
from app.core.timeutil import frozen_clock
from app.main import create_app
from app.models.platform import User

HTMX = {"HX-Request": "true"}
EMAIL = "khang@example.com"
PASSWORD = "mật-khẩu-dài-123"  # non-ASCII on purpose
TOKEN_RE = re.compile(r'name="csrf_token" value="([^"]*)"')


@pytest.fixture
def pages(app: FastAPI) -> FastAPI:
    """The real app plus stand-in protected pages for modules that have no page yet.

    A stand-in must use a path that no module router serves: a real page (M8 /tracker, M7 /calendar
    and /recommendations) is registered first and would win. Using sub-paths under ``_NEXT_SEGMENT_PREFIXES``
    avoids colliding with real module pages while still exercising ``safe_next``.
    """

    @app.get("/me")
    def me(user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        return {"email": user.email}

    @app.get("/calendar/_auth_standin")
    def calendar(user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        return {"page": "calendar", "email": user.email}

    @app.get("/recommendations/_auth_standin")
    def recommendations(user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        return {"page": "recommendations"}

    return app


def _token(client: TestClient, path: str = "/login") -> str:
    match = TOKEN_RE.search(client.get(path).text)
    assert match
    return match.group(1)


def _register(client: TestClient, email: str = EMAIL, password: str = PASSWORD, **extra: str):
    data = {"csrf_token": _token(client, "/register"), "email": email, "password": password}
    return client.post("/register", data=data | extra)


def _login(client: TestClient, email: str = EMAIL, password: str = PASSWORD, **extra: str):
    data = {"csrf_token": _token(client), "email": email, "password": password}
    return client.post("/login", data=data | extra)


# ------------------------------------------------------------------------------ journeys


def test_the_whole_journey_register_logout_login(
    pages: FastAPI, make_client: Callable[..., TestClient]
) -> None:
    browser = make_client()

    # 1. An anonymous visitor is sent to the login page and the page they wanted is remembered.
    first = browser.get("/calendar/_auth_standin")
    assert first.status_code == 303
    assert first.headers["location"] == "/login?next=%2Fcalendar%2F_auth_standin"
    form = browser.get(first.headers["location"])
    assert form.status_code == 200
    assert 'name="next" value="/calendar/_auth_standin"' in form.text

    # 2. They register (with the same next): logged in at once, landed on the page they wanted.
    registered = _register(browser, next="/calendar/_auth_standin")
    assert (registered.status_code, registered.headers["location"]) == (
        303,
        "/calendar/_auth_standin",
    )
    assert browser.get("/calendar/_auth_standin").json() == {"page": "calendar", "email": EMAIL}

    # 3. Logout: the session stops working at once.
    out = browser.post("/logout", data={"csrf_token": _token(browser)})
    assert (out.status_code, out.headers["location"]) == (303, "/login")
    assert browser.get("/calendar/_auth_standin").status_code == 303

    # 4. Login again, with next: back on the page, with the same account.
    back = _login(browser, next="/calendar/_auth_standin")
    assert (back.status_code, back.headers["location"]) == (303, "/calendar/_auth_standin")
    assert browser.get("/me").json() == {"email": EMAIL}


def test_a_deep_link_to_a_newly_allowed_page_survives_the_login(
    pages: FastAPI, make_user: Callable[..., UUID], make_client: Callable[..., TestClient]
) -> None:
    """CR-40 / A8: a guest opening /dashboard?x=1 comes back to /dashboard?x=1 after the login."""
    make_user(EMAIL, PASSWORD)
    browser = make_client()
    guest = browser.get("/dashboard?x=1")
    assert guest.status_code == 303
    assert guest.headers["location"].startswith("/login?next=%2Fdashboard")
    form = browser.get(guest.headers["location"])
    hidden = re.search(r'name="next" value="([^"]*)"', form.text)
    assert hidden, "the login form must keep the return path"
    assert hidden.group(1).startswith("/dashboard")
    back = _login(browser, next=hidden.group(1))
    assert (back.status_code, back.headers["location"]) == (303, hidden.group(1))
    # an explicit next with a query string is kept as it is
    again = _login(make_client(), next="/dashboard?x=1")
    assert again.headers["location"] == "/dashboard?x=1"


def test_a_dangerous_next_after_the_login_goes_home(
    pages: FastAPI, make_user: Callable[..., UUID], make_client: Callable[..., TestClient]
) -> None:
    make_user(EMAIL, PASSWORD)
    for bad in ("//dashboard", "/dashboard/..%2f..", "https://evil.example/dashboard"):
        response = _login(make_client(), next=bad)
        assert (response.status_code, response.headers["location"]) == (303, "/")


def test_two_browsers_have_two_independent_sessions(
    pages: FastAPI, login_as: Callable[..., TestClient], make_client: Callable[..., TestClient]
) -> None:
    alice = login_as("alice@example.com")
    bob = login_as("bob@example.com")
    stranger = make_client()
    assert alice.get("/me").json() == {"email": "alice@example.com"}
    assert bob.get("/me").json() == {"email": "bob@example.com"}
    assert stranger.get("/me").status_code == 303
    bob.post("/logout", data={"csrf_token": _token(bob)})
    assert bob.get("/me").status_code == 303
    assert alice.get("/me").status_code == 200  # Bob logging out does not touch Alice


def test_logging_in_as_someone_else_in_the_same_browser_replaces_the_session(
    pages: FastAPI, login_as: Callable[..., TestClient], make_user: Callable[..., UUID]
) -> None:
    browser = login_as("alice@example.com")
    make_user("bob@example.com")
    old_token = _token(browser)
    response = _login(browser, "bob@example.com", "correct-horse-battery")
    assert response.status_code == 303
    assert browser.get("/me").json() == {"email": "bob@example.com"}
    assert _token(browser) != old_token  # a new CSRF token with every login


def test_a_session_cookie_cannot_be_moved_to_a_user_it_was_not_issued_for(
    pages: FastAPI, login_as: Callable[..., TestClient], make_client: Callable[..., TestClient]
) -> None:
    """Editing the payload of Alice's cookie to Bob's id breaks the signature."""
    alice = login_as("alice@example.com")
    login_as("bob@example.com")
    cookie = alice.cookies[SESSION_COOKIE_NAME]
    thief = make_client()
    tampered = cookie[:-4] + ("AAAA" if not cookie.endswith("AAAA") else "BBBB")
    thief.cookies.set(SESSION_COOKIE_NAME, tampered)
    assert thief.get("/me").status_code == 303
    thief.cookies.set(SESSION_COOKIE_NAME, cookie)  # the real cookie, of course, still works
    assert thief.get("/me").json() == {"email": "alice@example.com"}


# --------------------------------------------------------------------------- revocation


def test_deleting_the_user_ends_the_session_immediately(
    pages: FastAPI,
    login_as: Callable[..., TestClient],
    session_factory: sessionmaker[Session],
) -> None:
    browser = login_as(EMAIL)
    assert browser.get("/me").status_code == 200
    with session_factory() as db:
        db.execute(User.__table__.delete().where(User.email == EMAIL))
        db.commit()
    assert browser.get("/me").status_code == 303


def test_deactivating_the_user_ends_the_session_immediately(
    pages: FastAPI,
    login_as: Callable[..., TestClient],
    session_factory: sessionmaker[Session],
) -> None:
    browser = login_as(EMAIL)
    with session_factory() as db:
        db.execute(update(User).where(User.email == EMAIL).values(is_active=False))
        db.commit()
    assert browser.get("/me").status_code == 303
    assert _login(browser).status_code == 422  # and they cannot log in again
    assert LOGIN_FAILED_VI in _login(browser).text


# ----------------------------------------------------- restart, key rotation and expiry


def test_the_session_survives_an_app_restart_but_not_a_new_secret_key(
    pages: FastAPI, login_as: Callable[..., TestClient], app_settings: Settings
) -> None:
    browser = login_as(EMAIL)
    cookie = browser.cookies[SESSION_COOKIE_NAME]

    def with_settings(settings: Settings) -> TestClient:
        restarted = create_app(settings)

        @restarted.get("/me")
        def me(user: CurrentUser = Depends(require_user)) -> dict[str, str]:
            return {"email": user.email}

        client = TestClient(restarted, follow_redirects=False)
        client.cookies.set(SESSION_COOKIE_NAME, cookie)
        return client

    same_key = with_settings(app_settings)
    assert same_key.get("/me").json() == {"email": EMAIL}  # a restart logs nobody out
    rotated = with_settings(Settings(_env_file=None, secret_key="r" * 32))
    assert rotated.get("/me").status_code == 303  # changing SECRET_KEY logs everybody out


def test_the_session_lasts_seven_days_and_not_longer(
    pages: FastAPI, login_as: Callable[..., TestClient]
) -> None:
    browser = login_as(EMAIL)
    with frozen_clock(timeutil.now() + timedelta(days=6, hours=23)):
        assert browser.get("/me").status_code == 200
    with frozen_clock(timeutil.now() + timedelta(days=7, hours=1)):
        assert browser.get("/me").status_code == 303


# ----------------------------------------------------------------------------- HTMX


def test_htmx_session_expiry_redirects_through_hx_redirect_and_comes_back(
    pages: FastAPI, make_user: Callable[..., UUID], make_client: Callable[..., TestClient]
) -> None:
    make_user(EMAIL, PASSWORD)
    browser = make_client()
    headers = {**HTMX, "HX-Current-URL": "http://localhost:8000/recommendations/_auth_standin"}
    expired = browser.get("/recommendations/_auth_standin", headers=headers)
    assert expired.status_code == 200
    assert expired.headers["hx-redirect"] == "/login?next=%2Frecommendations%2F_auth_standin"
    assert expired.text == ""

    login = _login(browser, next="/recommendations/_auth_standin")
    assert login.headers["location"] == "/recommendations/_auth_standin"
    assert browser.get("/recommendations/_auth_standin", headers=headers).json() == {
        "page": "recommendations"
    }


def test_htmx_post_without_a_session_is_redirected_not_a_csrf_error(
    pages: FastAPI, make_client: Callable[..., TestClient]
) -> None:
    response = make_client().post("/logout", headers=HTMX)
    assert response.status_code == 200
    assert response.headers["hx-redirect"] == "/login"


# --------------------------------------------------------------- real database behaviour


def test_unicode_passwords_work_end_to_end(
    pages: FastAPI, make_client: Callable[..., TestClient]
) -> None:
    browser = make_client()
    assert _register(browser).status_code == 303
    other_browser = make_client()
    assert _login(other_browser).status_code == 303
    assert _login(make_client(), password="mật-khẩu-dài-124").status_code == 422


def test_two_simultaneous_registrations_of_the_same_email_create_one_account(
    pages: FastAPI,
    make_client: Callable[..., TestClient],
    session_factory: sessionmaker[Session],
) -> None:
    """Both requests pass validation; the UNIQUE constraint decides, and the loser gets the field error."""
    clients = [make_client(), make_client()]
    data = [
        {"csrf_token": _token(client, "/register"), "email": EMAIL, "password": PASSWORD}
        for client in clients
    ]
    start = threading.Barrier(2)

    def post(index: int):
        start.wait(timeout=10)
        return clients[index].post("/register", data=data[index])

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post, [0, 1]))

    assert sorted(response.status_code for response in responses) == [303, 422]
    loser = next(response for response in responses if response.status_code == 422)
    assert EMAIL_TAKEN_VI in loser.text
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(User)) == 1


def test_the_lockout_survives_across_browsers_and_is_stored_in_the_database(
    pages: FastAPI,
    make_user: Callable[..., UUID],
    make_client: Callable[..., TestClient],
    session_factory: sessionmaker[Session],
) -> None:
    """Failures from one browser lock the account for every browser (the counter is in the DB)."""
    make_user(EMAIL, PASSWORD)
    for _ in range(5):
        _login(make_client(), password="wrong-password-1")  # a new browser each time
    assert _login(make_client()).status_code == 422
    with session_factory() as db:
        user = db.scalar(select(User).where(User.email == EMAIL))
        assert user is not None and user.failed_login_count == 5
        assert user.locked_until is not None and user.locked_until > timeutil.now()
