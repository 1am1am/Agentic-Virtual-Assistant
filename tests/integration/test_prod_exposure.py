"""What the Internet can reach in the production app (T1.14.8; Review Focus 3 and 5 of the plan).

Owner: M1 | Layer: test | Status: new (T1.14.8)
Builds the REAL app with production settings (the guard of app/config.py runs) on the throwaway
database of tests/conftest.py. Caddy blocks ``/dev/*`` and hides nothing else, so these tests
pin the app's own answers (defence in depth) and the shape of the public ``/health`` body. They
need PostgreSQL like every integration test (skipped locally without it, failing in CI).
No real secret is used: the Fernet key is generated here and the Gemini variables are removed.
"""

from collections.abc import Callable, Iterator
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy.orm import Session, sessionmaker

from app import main as app_main
from app.config import AppEnv, Settings, get_settings
from app.core import deps
from app.main import create_app
from tests.conftest import DEFAULT_PASSWORD, TOKEN_RE

PROD_URL = "https://campusquest.test"  # https: the session cookie is Secure in production
HEALTH_KEYS = {"status", "db", "llm_mode", "llm", "calendar_mode"}  # docs/03 §8 and HealthResponse
# Variables a developer shell could carry; none may reach these tests.
_CLEARED = (
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "GEMINI_EMBED_MODEL",
    "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "AUTH_SMTP_HOST",
    "AUTH_SMTP_USERNAME",
    "AUTH_SMTP_PASSWORD",
    "AUTH_MAIL_FROM",
)


@pytest.fixture
def prod_app(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> Iterator[FastAPI]:
    """``create_app()`` with valid production settings on the throwaway database."""
    for name in _CLEARED:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", "p" * 32)
    monkeypatch.setenv("CALENDAR_TOKEN_KEY", Fernet.generate_key().decode())  # throwaway key
    monkeypatch.setenv("PUBLIC_BASE_URL", PROD_URL)
    monkeypatch.setenv("LLM_MODE", "real")
    monkeypatch.setenv("GOOGLE_CALENDAR_MODE", "real")
    monkeypatch.setenv("COOKIE_SECURE", "true")
    # The guard must force this off; if it did not, /dev/llm-logs would answer 200.
    monkeypatch.setenv("SHOW_LLM_LOG_PAGE", "true")
    # A developer's .env must not leak in, neither into our Settings nor into get_settings().
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setattr(deps, "get_session_factory", lambda: session_factory)
    get_settings.cache_clear()
    try:
        yield create_app(Settings(_env_file=None))
    finally:
        get_settings.cache_clear()


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url=PROD_URL, follow_redirects=False, raise_server_exceptions=False)


def _login(app: FastAPI, email: str) -> tuple[TestClient, Response]:
    client = _client(app)
    match = TOKEN_RE.search(client.get("/login").text)
    assert match, "the login form has no CSRF token"
    response = client.post(
        "/login",
        data={"csrf_token": match.group(1), "email": email, "password": DEFAULT_PASSWORD},
    )
    return client, response


@pytest.fixture
def prod_client(prod_app: FastAPI, make_user: Callable[..., UUID]) -> TestClient:
    """A logged-in client of the production app."""
    make_user("exposure@campusquest.test")
    client, response = _login(prod_app, "exposure@campusquest.test")
    assert response.status_code == 303, f"login failed in production mode: {response.status_code}"
    return client


def test_the_fixture_really_runs_the_production_guard(prod_app: FastAPI) -> None:
    cfg = prod_app.state.settings
    assert cfg.app_env == AppEnv.PRODUCTION
    assert cfg.cookie_secure is True
    assert cfg.show_llm_log_page is False  # the environment said true: the guard overrode it
    assert cfg.llm_mode == "real" and cfg.google_calendar_mode == "real"


def test_dev_llm_logs_is_404_in_production(prod_client: TestClient) -> None:
    assert prod_client.get("/dev/llm-logs").status_code == 404


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_openapi_and_docs_are_404(prod_client: TestClient, path: str) -> None:
    assert prod_client.get(path).status_code == 404


def test_health_is_public_and_shows_only_the_documented_fields(
    prod_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Accepted risk (runbook item 5): the modes are public, nothing else is."""
    monkeypatch.setattr(app_main, "ping_db", lambda: True)  # /health pings the app's own engine
    response = _client(prod_app).get("/health")  # no login
    assert response.status_code == 200
    body = response.json()
    assert set(body) == HEALTH_KEYS
    assert body["status"] == "ok" and body["db"] == "ok"
    assert body["llm_mode"] == "real" and body["calendar_mode"] == "real"


def test_session_cookie_is_secure_and_http_only_in_production(
    prod_app: FastAPI,
    make_user: Callable[..., UUID],
) -> None:
    make_user("cookie@campusquest.test")
    _, response = _login(prod_app, "cookie@campusquest.test")
    cookie = response.headers["set-cookie"].lower()
    assert "cq_session=" in cookie
    assert "secure" in cookie and "httponly" in cookie and "samesite=lax" in cookie
