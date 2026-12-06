"""app/core/deps.py: get_db, require_user (HTML and HTMX redirects, ``next``), csrf_protect.

No database: the session factory is replaced by an in-memory fake. Time is real except for the
expired-cookie test, which signs the cookie 8 days in the past with ``frozen_clock``.
"""

from datetime import timedelta
from http.cookies import SimpleCookie
from uuid import UUID

import pytest
from fastapi import Depends, FastAPI, Form
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import Response

from app.config import Settings
from app.contracts.common import CurrentUser
from app.core import deps, security
from app.core.accounts import digest
from app.core.deps import CSRF_FAILED_VI, get_app_settings, get_db, optional_user, require_user
from app.core.errors import UnauthenticatedError
from app.core.security import SESSION_COOKIE_NAME
from app.core.timeutil import frozen_clock, now
from app.main import create_app
from app.models.platform import AuthSession, User

KEY = "k" * 32
SETTINGS = Settings(_env_file=None, secret_key=KEY)
USER_ID = UUID("00000000-0000-0000-0000-0000000000aa")
OTHER_ID = UUID("00000000-0000-0000-0000-0000000000bb")
SESSION_HANDLE = "x" * 43
HTMX = {"HX-Request": "true"}


class _FakeSession:
    """Just enough of a SQLAlchemy Session: context manager, ``get`` and call recording."""

    def __init__(self, users: dict[UUID, User] | None = None) -> None:
        self.users = users or {}
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0
        self.fail_commit = False

    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def get(self, model: type, pk: UUID | str) -> User | AuthSession | None:
        if model is AuthSession:
            assert isinstance(pk, str)
            if pk == digest(SESSION_HANDLE):
                return AuthSession(
                    digest=pk, user_id=USER_ID, role="user", expires_at=now() + timedelta(hours=1)
                )
            return None
        assert model is User and isinstance(pk, UUID)
        return self.users.get(pk)

    def commit(self) -> None:
        if self.fail_commit:
            raise RuntimeError("commit failed")
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closes += 1


def _user(user_id: UUID = USER_ID, *, active: bool = True, name: str | None = "Khang") -> User:
    return User(
        id=user_id,
        email="khang@example.com",
        password_hash="x",
        display_name=name,
        is_active=active,
        role="user",
    )


def _session_headers(user_id: UUID | None) -> tuple[dict[str, str], str]:
    """(Cookie header, CSRF token) of a fresh session for ``user_id`` (None = anonymous)."""
    response = Response()
    data = security.issue_session(
        response, SETTINGS, user_id=user_id, handle=SESSION_HANDLE if user_id else None
    )
    value = SimpleCookie(response.headers["set-cookie"])[SESSION_COOKIE_NAME].value
    return {"cookie": f"{SESSION_COOKIE_NAME}={value}"}, data.csrf


@pytest.fixture
def fake_db(monkeypatch: pytest.MonkeyPatch) -> _FakeSession:
    session = _FakeSession({USER_ID: _user()})
    monkeypatch.setattr(deps, "get_session_factory", lambda: lambda: session)
    return session


@pytest.fixture
def app(fake_db: _FakeSession) -> FastAPI:
    application = create_app(SETTINGS)

    @application.get("/me")
    def me(user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        return {"email": user.email, "name": user.display_name or "", "id": str(user.id)}

    @application.get("/tracker")
    def tracker(user: CurrentUser = Depends(require_user)) -> dict[str, bool]:
        return {"ok": True}

    @application.post("/act")
    def act(user: CurrentUser = Depends(require_user)) -> dict[str, bool]:
        return {"ok": True}

    @application.post("/form")
    def form_route(
        name: str = Form(...), user: CurrentUser = Depends(require_user)
    ) -> dict[str, str]:
        return {"name": name}

    @application.post("/open")
    def open_post() -> dict[str, bool]:
        return {"ok": True}

    @application.put("/open")
    def open_put() -> dict[str, bool]:
        return {"ok": True}

    @application.patch("/open")
    def open_patch() -> dict[str, bool]:
        return {"ok": True}

    @application.delete("/open")
    def open_delete() -> dict[str, bool]:
        return {"ok": True}

    @application.get("/open")
    def open_get() -> dict[str, bool]:
        return {"ok": True}

    return application


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app, follow_redirects=False, raise_server_exceptions=False)


# ------------------------------------------------------------------------------ get_db


def test_get_db_commits_on_success_and_always_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession()
    monkeypatch.setattr(deps, "get_session_factory", lambda: lambda: session)
    generator = get_db()
    assert next(generator) is session
    with pytest.raises(StopIteration):
        next(generator)
    assert (session.commits, session.rollbacks, session.closes) == (1, 0, 1)


def test_get_db_rolls_back_and_reraises_when_the_route_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _FakeSession()
    monkeypatch.setattr(deps, "get_session_factory", lambda: lambda: session)
    generator = get_db()
    next(generator)
    with pytest.raises(RuntimeError, match="boom"):
        generator.throw(RuntimeError("boom"))
    assert (session.commits, session.rollbacks, session.closes) == (0, 1, 1)


def test_get_db_rolls_back_and_closes_when_the_commit_itself_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _FakeSession()
    session.fail_commit = True
    monkeypatch.setattr(deps, "get_session_factory", lambda: lambda: session)
    generator = get_db()
    next(generator)
    with pytest.raises(RuntimeError, match="commit failed"):
        next(generator)
    assert (session.rollbacks, session.closes) == (1, 1)


def test_get_app_settings_prefers_the_app_settings() -> None:
    application = create_app(SETTINGS)
    request = Request({"type": "http", "headers": [], "app": application})
    assert get_app_settings(request) is SETTINGS


# --------------------------------------------------------------------------- require_user


def test_valid_session_returns_the_current_user(client: TestClient) -> None:
    headers, _ = _session_headers(USER_ID)
    response = client.get("/me", headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "email": "khang@example.com",
        "name": "Khang",
        "id": str(USER_ID),
    }


def test_require_user_closes_its_own_session(client: TestClient, fake_db: _FakeSession) -> None:
    headers, _ = _session_headers(USER_ID)
    client.get("/me", headers=headers)
    assert fake_db.closes == 1
    assert fake_db.commits == 0  # read only


def test_no_cookie_redirects_html_to_login_with_303(client: TestClient) -> None:
    response = client.get("/me")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert "x-request-id" in response.headers


def test_forged_cookie_redirects(client: TestClient) -> None:
    response = client.get("/me", headers={"cookie": f"{SESSION_COOKIE_NAME}=forged.value.here"})
    assert response.status_code == 303


def test_expired_cookie_redirects(client: TestClient) -> None:
    with frozen_clock(now() - timedelta(days=8)):
        headers, _ = _session_headers(USER_ID)
    assert client.get("/me", headers=headers).status_code == 303


def test_anonymous_session_is_not_a_user(client: TestClient) -> None:
    headers, _ = _session_headers(None)
    assert client.get("/me", headers=headers).status_code == 303


def test_user_that_no_longer_exists_is_not_logged_in(client: TestClient) -> None:
    headers, _ = _session_headers(OTHER_ID)  # signed correctly, but no such row
    assert client.get("/me", headers=headers).status_code == 303


def test_deactivated_user_is_not_logged_in(client: TestClient, fake_db: _FakeSession) -> None:
    fake_db.users[USER_ID] = _user(active=False)
    headers, _ = _session_headers(USER_ID)
    assert client.get("/me", headers=headers).status_code == 303


# ------------------------------------------------------------------ login redirect: next


def test_get_of_an_allowed_page_keeps_it_as_next(client: TestClient) -> None:
    response = client.get("/tracker")
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Ftracker"


def test_query_string_is_kept_inside_next(client: TestClient) -> None:
    response = client.get("/tracker?x=1&y=2")
    assert response.headers["location"] == "/login?next=%2Ftracker%3Fx%3D1%26y%3D2"


def test_a_page_outside_the_allowed_list_gets_no_next(client: TestClient) -> None:
    assert client.get("/me").headers["location"] == "/login"  # /me is not in IO §14.3's list


def test_htmx_gets_hx_redirect_with_status_200_and_no_body(client: TestClient) -> None:
    response = client.get("/me", headers=HTMX)
    assert response.status_code == 200
    assert response.headers["hx-redirect"] == "/login"
    assert response.text == ""


def test_htmx_next_comes_from_the_current_page_header(client: TestClient) -> None:
    headers = {**HTMX, "HX-Current-URL": "http://localhost:8000/recommendations?tab=1"}
    response = client.get("/me", headers=headers)
    assert response.headers["hx-redirect"] == "/login?next=%2Frecommendations%3Ftab%3D1"


@pytest.mark.parametrize(
    "current",
    [
        "http://localhost:8000/admin",  # path not in the IO §14.3 list
        "http://localhost:8000//evil.example",  # path starts with "//": would leave the site
        "http://localhost:8000/\\evil.example",  # backslash
        "not a url",
        "",
    ],
)
def test_htmx_next_never_accepts_an_unsafe_current_page(client: TestClient, current: str) -> None:
    headers = {**HTMX, "HX-Current-URL": current}
    assert client.get("/me", headers=headers).headers["hx-redirect"] == "/login"


def test_htmx_ignores_the_host_of_the_current_page_url(client: TestClient) -> None:
    headers = {**HTMX, "HX-Current-URL": "http://evil.example/calendar"}
    assert client.get("/me", headers=headers).headers["hx-redirect"] == "/login?next=%2Fcalendar"


def test_unauthenticated_post_has_no_next_and_goes_to_login(client: TestClient) -> None:
    response = client.post("/act")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_unauthenticated_htmx_post_gets_hx_redirect(client: TestClient) -> None:
    headers = {**HTMX, "HX-Current-URL": "http://localhost:8000/tracker"}
    response = client.post("/act", headers=headers)
    assert response.status_code == 200
    assert response.headers["hx-redirect"] == "/login?next=%2Ftracker"


def test_anonymous_session_post_to_a_protected_route_redirects(client: TestClient) -> None:
    headers, csrf = _session_headers(None)
    response = client.post("/act", headers={**headers, "X-CSRF-Token": csrf})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


# ------------------------------------------------------------------------------- CSRF


def test_safe_methods_are_not_checked(client: TestClient) -> None:
    assert client.get("/open").status_code == 200


def test_post_with_the_token_in_the_header_passes(client: TestClient) -> None:
    headers, csrf = _session_headers(None)
    assert client.post("/open", headers={**headers, "X-CSRF-Token": csrf}).status_code == 200


def test_post_with_the_token_in_the_form_field_passes(client: TestClient) -> None:
    headers, csrf = _session_headers(None)
    assert client.post("/open", headers=headers, data={"csrf_token": csrf}).status_code == 200


def test_multipart_post_with_the_token_field_passes(client: TestClient) -> None:
    headers, csrf = _session_headers(None)
    response = client.post(
        "/open", headers=headers, data={"csrf_token": csrf}, files={"f": ("a.txt", b"x")}
    )
    assert response.status_code == 200


def test_json_post_needs_the_header(client: TestClient) -> None:
    headers, csrf = _session_headers(None)
    assert client.post("/open", headers=headers, json={"csrf_token": csrf}).status_code == 422
    ok = client.post("/open", headers={**headers, "X-CSRF-Token": csrf}, json={"a": 1})
    assert ok.status_code == 200


def test_missing_token_is_422_with_the_vietnamese_message(client: TestClient) -> None:
    headers, _ = _session_headers(None)
    response = client.post("/open", headers=headers)
    assert response.status_code == 422
    assert CSRF_FAILED_VI in response.text


@pytest.mark.parametrize("bad", ["", "wrong", "a" * 43, "ắ" * 43])
def test_wrong_token_is_422(client: TestClient, bad: str) -> None:
    headers, _ = _session_headers(None)
    assert client.post("/open", headers=headers, data={"csrf_token": bad}).status_code == 422
    if bad.isascii():  # an HTTP header value cannot carry non-ASCII
        assert client.post("/open", headers={**headers, "X-CSRF-Token": bad}).status_code == 422


def test_a_token_from_another_session_is_rejected(client: TestClient) -> None:
    headers, _ = _session_headers(None)
    _, other_csrf = _session_headers(None)
    response = client.post("/open", headers={**headers, "X-CSRF-Token": other_csrf})
    assert response.status_code == 422


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_every_unsafe_method_is_checked(client: TestClient, method: str) -> None:
    headers, csrf = _session_headers(None)
    assert client.request(method, "/open", headers=headers).status_code == 422
    ok = client.request(method, "/open", headers={**headers, "X-CSRF-Token": csrf})
    assert ok.status_code == 200


def test_post_without_any_session_goes_to_login_not_to_a_csrf_error(client: TestClient) -> None:
    response = client.post("/open", data={"csrf_token": "whatever"})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_csrf_failure_in_htmx_is_a_fragment(client: TestClient) -> None:
    headers, _ = _session_headers(None)
    response = client.post("/open", headers={**headers, **HTMX})
    assert response.status_code == 422
    assert "<html" not in response.text
    assert CSRF_FAILED_VI in response.text


def test_csrf_runs_before_the_route_so_a_rejected_post_has_no_effect(
    client: TestClient, fake_db: _FakeSession
) -> None:
    headers, _ = _session_headers(USER_ID)
    client.post("/act", headers=headers)  # logged in, but no token
    assert fake_db.closes == 0  # require_user never ran: nothing was loaded


def test_form_parameters_still_reach_the_route_after_the_csrf_check(client: TestClient) -> None:
    headers, csrf = _session_headers(USER_ID)
    response = client.post("/form", headers=headers, data={"csrf_token": csrf, "name": "Khang"})
    assert response.status_code == 200
    assert response.json() == {"name": "Khang"}


def test_login_post_style_flow_a_valid_anonymous_session_can_post_to_open_routes(
    client: TestClient,
) -> None:
    """The login and register forms are POSTs from an anonymous session: they must pass CSRF."""
    headers, csrf = _session_headers(None)
    assert client.post("/open", headers=headers, data={"csrf_token": csrf}).status_code == 200


# ---------------------------------------------------------------------------- optional_user


def test_optional_user_returns_none_or_current_user_from_session(
    app: FastAPI, fake_db: _FakeSession
) -> None:
    @app.get("/maybe-me")
    def maybe_me(user: CurrentUser | None = Depends(optional_user)) -> dict[str, object]:
        return {"email": user.email if user else None}

    client = TestClient(app, follow_redirects=False)
    assert client.get("/maybe-me").json() == {"email": None}
    assert client.get(
        "/maybe-me", headers={"cookie": f"{SESSION_COOKIE_NAME}=forged.value"}
    ).json() == {"email": None}

    headers, _ = _session_headers(USER_ID)
    assert client.get("/maybe-me", headers=headers).json() == {"email": "khang@example.com"}

    fake_db.users[USER_ID] = _user(active=False)
    assert client.get("/maybe-me", headers=headers).json() == {"email": None}


def test_optional_user_honours_require_user_overrides(app: FastAPI) -> None:
    @app.get("/maybe-me")
    def maybe_me(user: CurrentUser | None = Depends(optional_user)) -> dict[str, object]:
        return {"email": user.email if user else None}

    overridden = CurrentUser(id=USER_ID, email="override@example.com", display_name="Override")
    client = TestClient(app, follow_redirects=False)

    app.dependency_overrides[require_user] = lambda: overridden
    assert client.get("/maybe-me").json() == {"email": "override@example.com"}

    app.dependency_overrides[require_user] = lambda u=overridden: u
    assert client.get("/maybe-me").json() == {"email": "override@example.com"}

    seen_paths: list[str] = []

    def one_param_override(request: Request) -> CurrentUser:
        seen_paths.append(request.url.path)
        return overridden

    app.dependency_overrides[require_user] = one_param_override
    assert client.get("/maybe-me").json() == {"email": "override@example.com"}
    assert seen_paths == ["/maybe-me"]

    def failing_override(request: Request) -> CurrentUser:
        del request
        raise UnauthenticatedError()

    app.dependency_overrides[require_user] = failing_override
    assert client.get("/maybe-me").json() == {"email": None}
