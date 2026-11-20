"""Fixtures for the integration tests: a real PostgreSQL per test, the real app wired to it, and logins.

Owner: M1 (written for the T1.5 auth tests). M3 owns tests/conftest.py and may merge these in later.
Status: implemented (T1.5 chunk D)

Every test that uses ``integration_engine`` gets its own throwaway database (``cq_t15_<random>``) on
the server named in DATABASE_URL, with the three extensions, every table of ``Base.metadata`` and the
view ``activity_drl_filter``; it is dropped afterwards and the development database is never touched.
If the server is unreachable the test is skipped locally and FAILS when the CI variable is set.
Manual cleanup after a crashed run: DROP DATABASE "cq_t15_..." WITH (FORCE).

Fixtures
- ``integration_engine`` / ``session_factory``: the throwaway database and a sessionmaker on it.
- ``app``: ``create_app()`` with ``app.core.deps.get_session_factory`` pointing at that database, so
  ``get_db`` and ``require_user`` both use it. Tests add their own routes to it when they need some.
- ``make_client(app=None)``: a new TestClient with its OWN cookie jar (one per "browser").
- ``make_user(email, password=..., **columns)`` -> user id; returns the existing user's id if the
  email exists. ``login_as(email, password=...)`` -> a TestClient that is logged in (it goes through
  the real /login form, CSRF token included), creating the user first when needed.
- ``csrf_for(client)`` -> the CSRF token of that client's session (read from the /login form).
"""

import contextlib
import os
import re
import uuid
from collections.abc import Callable, Iterator
from typing import Any, NoReturn
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.core import deps
from app.core.security import hash_password
from app.db import session_factory_for
from app.main import create_app
from app.models import Base
from app.models.drl_eval import ACTIVITY_DRL_FILTER_VIEW_SQL
from app.models.platform import User

SECRET_KEY = "i" * 32
DEFAULT_PASSWORD = "correct-horse-battery"
TOKEN_RE = re.compile(r'name="csrf_token" value="([^"]*)"')
_EXTENSIONS = ("vector", "pgcrypto", "pg_trgm")
_DB_PREFIX = "cq_t15_"


def _unavailable(reason: str) -> NoReturn:
    """Skip locally, fail in CI (GitHub Actions sets the CI variable)."""
    if os.environ.get("CI"):
        pytest.fail(f"CI requires PostgreSQL for the integration tests: {reason}", pytrace=False)
    pytest.skip(f"PostgreSQL not available ({reason}). Start it with: docker compose up -d db")


def _drop_stale_databases(engine: Engine) -> None:
    """Drop ``cq_t15_<12 hex>`` databases left by an interrupted run (none is in use at this point)."""
    pattern = re.compile(rf"{_DB_PREFIX}[0-9a-f]{{12}}")
    with engine.connect() as connection:
        names = connection.execute(
            text("SELECT datname FROM pg_database WHERE datname LIKE :prefix"),
            {"prefix": _DB_PREFIX.replace("_", "\\_") + "%"},
        ).scalars()
        for name in [n for n in names if pattern.fullmatch(n)]:
            with contextlib.suppress(SQLAlchemyError):  # in use by another session: not stale
                connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))


@pytest.fixture(scope="session")
def integration_server() -> Iterator[Engine]:
    """Admin engine on the server of DATABASE_URL, used only to CREATE and DROP databases."""
    url = make_url(get_settings().database_url)
    engine = create_engine(url, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as connection:
            allowed = connection.execute(
                text("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user")
            ).scalar()
    except SQLAlchemyError as exc:
        engine.dispose()
        _unavailable(f"{type(exc).__name__} connecting to {url.host}:{url.port}")
    if not allowed:
        engine.dispose()
        _unavailable("the database role needs the CREATEDB privilege")
    _drop_stale_databases(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def integration_engine(integration_server: Engine) -> Iterator[Engine]:
    """A throwaway database with extensions, all tables and the view; dropped after the test."""
    name = f"{_DB_PREFIX}{uuid.uuid4().hex[:12]}"
    with integration_server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(
        integration_server.url.set(database=name), connect_args={"connect_timeout": 3}
    )
    try:
        try:
            with engine.begin() as connection:
                for extension in _EXTENSIONS:
                    connection.execute(text(f"CREATE EXTENSION IF NOT EXISTS {extension}"))
        except SQLAlchemyError as exc:
            _unavailable(f"cannot create the extensions {_EXTENSIONS}: {type(exc).__name__}")
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            connection.execute(text(ACTIVITY_DRL_FILTER_VIEW_SQL))
        yield engine
    finally:
        engine.dispose()
        with integration_server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def session_factory(integration_engine: Engine) -> sessionmaker[Session]:
    return session_factory_for(integration_engine)


@pytest.fixture
def app_settings() -> Settings:
    return Settings(_env_file=None, secret_key=SECRET_KEY)


@pytest.fixture
def app(
    session_factory: sessionmaker[Session],
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    """The real app on the throwaway database. ``get_db`` and ``require_user`` both use it."""
    monkeypatch.setattr(deps, "get_session_factory", lambda: session_factory)
    return create_app(app_settings)


@pytest.fixture
def make_client(app: FastAPI) -> Callable[..., TestClient]:
    """``make_client(app=None)``: a new client with its own cookie jar; redirects are not followed."""

    def _make(other_app: FastAPI | None = None) -> TestClient:
        return TestClient(other_app or app, follow_redirects=False, raise_server_exceptions=False)

    return _make


@pytest.fixture
def csrf_for() -> Callable[[TestClient], str]:
    """``csrf_for(client)``: the CSRF token of the client's session (starts one if needed)."""

    def _token(client: TestClient) -> str:
        match = TOKEN_RE.search(client.get("/login").text)
        assert match, "the login form has no CSRF token"
        return match.group(1)

    return _token


@pytest.fixture
def make_user(session_factory: sessionmaker[Session]) -> Callable[..., UUID]:
    """``make_user(email, password=DEFAULT_PASSWORD, **columns)`` -> user id (get or create)."""

    def _make(email: str, password: str = DEFAULT_PASSWORD, **columns: Any) -> UUID:
        with session_factory() as db:
            existing = db.scalar(select(User).where(User.email == email))
            if existing is not None:
                return existing.id
            user = User(email=email, password_hash=hash_password(password), **columns)
            db.add(user)
            db.commit()
            return user.id

    return _make


@pytest.fixture
def login_as(
    make_user: Callable[..., UUID],
    make_client: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> Callable[..., TestClient]:
    """``login_as(email, password=DEFAULT_PASSWORD)`` -> a logged-in client (real /login form)."""

    def _login(email: str, password: str = DEFAULT_PASSWORD) -> TestClient:
        make_user(email, password)
        client = make_client()
        response = client.post(
            "/login", data={"csrf_token": csrf_for(client), "email": email, "password": password}
        )
        assert response.status_code == 303, f"login as {email} failed: {response.status_code}"
        return client

    return _login
