"""app.core.templating (layout context) and the template wiring done by app.main.create_app. No database needed.

Owner: M1 | Layer: test | Task: T1.7 chunk B
``regulation_footer`` gets a fake session factory; nothing connects to PostgreSQL.
"""

from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import main as main_module
from app.config import Settings
from app.core.security import SessionData
from app.core.templating import _no_regulation, csrf_context, layout_context, templates
from app.main import create_app, regulation_footer
from app.modules.drl import regulation as drl_regulation

KEY = "k" * 32
USER_ID = UUID("00000000-0000-0000-0000-0000000000aa")


def make_request(path: str = "/activities", session: SessionData | None = None) -> Request:
    """A bare Starlette request; ``session`` is what ``require_user`` would have put on ``request.state``."""
    application = FastAPI()
    application.state.settings = Settings(_env_file=None, secret_key=KEY)
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "query_string": b"",
        "headers": [],
        "app": application,
        "state": {},
    }
    request = Request(scope)
    if session is not None:
        request.state.session = session
    return request


# --------------------------------------------------------------------------- layout_context


def test_a_session_with_a_user_is_authenticated() -> None:
    request = make_request("/tracker", SessionData(csrf="c", user_id=USER_ID))
    assert layout_context(request) == {
        "is_authenticated": True,
        "is_admin": False,
        "current_path": "/tracker",
        "user_display_name": "",
        "user_initials": "",
    }


def test_an_anonymous_session_is_not_authenticated() -> None:
    request = make_request("/login", SessionData(csrf="c", user_id=None))
    assert layout_context(request) == {
        "is_authenticated": False,
        "is_admin": False,
        "current_path": "/login",
        "user_display_name": "",
        "user_initials": "",
    }


def test_no_cookie_and_no_session_is_not_authenticated() -> None:
    assert layout_context(make_request())["is_authenticated"] is False


def test_a_missing_secret_key_does_not_crash_the_layout() -> None:
    request = make_request()
    request.app.state.settings = Settings(
        _env_file=None, secret_key=""
    )  # error pages must still render
    assert layout_context(request)["is_authenticated"] is False
    assert csrf_context(request)["csrf_token"] == ""


def test_csrf_context_still_returns_the_session_token() -> None:
    request = make_request(session=SessionData(csrf="the-token", user_id=USER_ID))
    context = csrf_context(request)
    assert context["csrf_token"] == "the-token"
    assert context["csrf_field_name"] == "csrf_token"


def test_the_layout_context_never_uses_a_key_a_route_is_likely_to_pass() -> None:
    # Starlette lets a context processor override the route's own context.
    keys = set(layout_context(make_request())) | set(csrf_context(make_request()))
    assert keys == {
        "is_authenticated",
        "is_admin",
        "current_path",
        "user_display_name",
        "user_initials",
        "csrf_token",
        "csrf_field_name",
    }


def test_both_processors_are_registered_on_the_shared_templates() -> None:
    assert csrf_context in templates.context_processors
    assert layout_context in templates.context_processors


# --------------------------------------------------------------------------- regulation_footer


class _Session:
    """Context manager standing in for a SQLAlchemy session."""

    def __enter__(self) -> "_Session":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _use_fake_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "get_session_factory", lambda: _Session)


def test_footer_returns_what_the_regulation_module_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    active = SimpleNamespace(name="Quy chế", code="r1", is_test_fixture=False)
    _use_fake_session(monkeypatch)
    monkeypatch.setattr(drl_regulation, "get_active_regulation", lambda db: active, raising=False)
    assert regulation_footer() is active


def test_footer_is_none_when_there_is_no_active_regulation(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_fake_session(monkeypatch)
    monkeypatch.setattr(drl_regulation, "get_active_regulation", lambda db: None, raising=False)
    assert regulation_footer() is None


def test_footer_is_none_while_m4_has_not_delivered_the_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(drl_regulation, "get_active_regulation", raising=False)
    assert regulation_footer() is None


def test_footer_never_raises_and_logs_only_the_exception_type(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(db: object) -> None:
        raise RuntimeError("password=hunter2 host=db")

    _use_fake_session(monkeypatch)
    monkeypatch.setattr(drl_regulation, "get_active_regulation", broken, raising=False)
    with caplog.at_level("WARNING"):
        assert regulation_footer() is None
    assert "RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text


def test_footer_survives_a_database_that_cannot_be_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_factory() -> None:
        raise OSError("connection refused")

    monkeypatch.setattr(main_module, "get_session_factory", no_factory)
    monkeypatch.setattr(drl_regulation, "get_active_regulation", lambda db: None, raising=False)
    assert regulation_footer() is None


def test_the_default_global_returns_none() -> None:
    assert _no_regulation() is None


# --------------------------------------------------------------------------- create_app wiring


def test_create_app_registers_the_filters_and_the_footer_global(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(templates.env.globals, "regulation_footer", _no_regulation)
    create_app(Settings(_env_file=None, secret_key=KEY))
    for name in (
        "vn_datetime",
        "vn_date",
        "points",
        "campus_label",
        "tag_label",
        "category_name",
        "field_label",
    ):
        assert name in templates.env.filters, name
    assert templates.env.globals["regulation_footer"] is regulation_footer


def test_an_error_page_is_served_on_the_layout_without_a_regulation_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "ping_db", lambda: True)
    client = TestClient(
        create_app(Settings(_env_file=None, secret_key=KEY)), follow_redirects=False
    )
    calls: list[int] = []
    monkeypatch.setitem(templates.env.globals, "regulation_footer", lambda: calls.append(1))
    response = client.get("/no-such-page")
    assert response.status_code == 404
    assert 'href="/static/css/app.css?v=' in response.text
    assert "Mã yêu cầu" in response.text
    assert calls == []  # the lookup is skipped on error pages
    assert 'aria-label="Điều hướng chính"' not in response.text  # anonymous: no navigation


def test_the_static_files_of_the_layout_are_served(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "ping_db", lambda: True)
    client = TestClient(
        create_app(Settings(_env_file=None, secret_key=KEY)), follow_redirects=False
    )
    css = client.get("/static/css/app.css")
    assert css.status_code == 200 and ".site-nav" in css.text
    js = client.get("/static/js/app.js")
    assert js.status_code == 200 and "htmx:sendError" in js.text


def test_asset_url_and_cache_control_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.templating import asset_url

    versioned = asset_url("/static/css/app.css")
    assert versioned.startswith("/static/css/app.css?v=")
    assert len(versioned.split("?v=")[1]) == 10
    assert asset_url("/static/does-not-exist.css") == "/static/does-not-exist.css"
    assert asset_url("/static/../main.py") == "/static/../main.py"

    monkeypatch.setattr(main_module, "ping_db", lambda: True)
    client = TestClient(
        create_app(Settings(_env_file=None, secret_key=KEY)), follow_redirects=False
    )
    html_resp = client.get("/about")
    assert html_resp.status_code == 200
    assert html_resp.headers["cache-control"] == "no-cache, must-revalidate"

    immutable_css = client.get(versioned)
    assert immutable_css.status_code == 200
    assert immutable_css.headers["cache-control"] == "public, max-age=31536000, immutable"

    unversioned_css = client.get("/static/css/app.css")
    assert unversioned_css.status_code == 200
    assert unversioned_css.headers["cache-control"] == "no-cache, must-revalidate"
