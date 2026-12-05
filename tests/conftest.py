"""Shared test fixtures for every test (T3.4).

Owner: M3 | Layer: edge | Status: partial (clock, JSON fixtures, fake LLM and payload capture;
fake_calendar waits for the fake Google client, M7; T1.4 part 2: M1 added the autouse fixture
``unbound_catalog_runtime``; 2026-11-28: M1 added the autouse fixtures ``isolated_regulation_footer`` and
``no_feature_flags_from_the_environment``)
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §5; docs/planning/03 §3-§4.

Fixtures
- ``freeze_now(iso=DEFAULT_NOW) -> datetime``: makes ``app.core.timeutil.now()`` return that aware
  moment until the test ends (planning 03 §3: "2026-11-12T09:00:00+07:00").
- ``fixture_users``: ``{"sv1": FixtureUser, ...}`` from tests/fixtures/users.json (6 synthetic
  students: CurrentUser + ProfileDTO + persona).
- ``fixture_activities``: ``{case: ActivityDTO}`` from tests/fixtures/activities.json (25 cases,
  dates set around DEFAULT_NOW).
- ``fake_llm``: the gateway in ``LLM_MODE=fake`` with in-memory cache and call-log stores (no
  database); register answers with ``app.llm.fake.FakeLLM.register``. Cleared after the test.
- ``capture_gateway_payloads``: list of every ``GatewayPayload`` (purpose, system instruction,
  user content) sent through the gateway during the test (M1's payload observer).
- ``unbound_catalog_runtime`` (autouse, added by M1 in T1.4 part 2): every test starts with M6's four
  runtime bindings unset. ``create_app()`` binds them (process-wide globals of catalog/service.py),
  so without this reset a test that expects an unbound catalog ("M1 platform binding is pending")
  passes or fails depending on which test ran before it. ``monkeypatch`` restores the old values
  afterwards; a ``create_app()`` inside the test binds the catalog again.
- ``offline_source_monitor`` (autouse, ING-03 options C and B): the source-link monitor and the
  auto-publish step can never reach the HCMUS sites from a test (a ``with TestClient(app)`` runs the
  start-up jobs). Their downloaders answer "failed"; tests pass their own ``download`` / ``fetch``.

- ``isolated_regulation_footer`` (autouse, added by M1, 2026-11-28): ``create_app()`` puts the Jinja global
  ``regulation_footer`` on the shared ``templates.env``, and it asks the REAL database for the active
  regulation. Without this fixture every later test that renders ``base.html`` sees the developer's active
  TEST regulation (``make db-reset`` loads one) and shows its banner, so a test of an official regulation fails
  only on a machine with such a database. The global is restored after each test.
- ``no_feature_flags_from_the_environment`` (autouse, added by M1, 2026-11-28): ``.env.example`` sets
  ``FEATURE_REGULATION_PASSAGES=false`` and M4's ``retrieval.py`` reads it from ``os.environ``, so a developer shell
  that exports it made the retrieval test return nothing. Every ``FEATURE_*`` variable is removed for the test
  (``monkeypatch`` restores it); a test that needs a flag sets it itself.

Database, app and login fixtures (written by M1 for T1.5, moved here by M3 so every test folder,
including tests/e2e, gets them without re-importing):
- ``integration_server`` / ``integration_engine`` / ``session_factory``: a throwaway PostgreSQL
  database per test (``cq_t15_<random>``) with the extensions, every table and the view; skipped
  locally and FAILS in CI when the server is unreachable.
- ``app``: ``create_app()`` on that database. ``make_client(app=None)``: a client with its own
  cookie jar. ``make_user(email, password=..., **columns)`` -> user id. ``login_as(email)`` -> a
  logged-in client (real /login form). ``csrf_for(client)`` -> the CSRF token of that session.
"""

import contextlib
import os
import re
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.contracts.activity import ActivityDTO
from app.contracts.common import CurrentUser, FrozenModel
from app.contracts.enums import FetchStatus
from app.contracts.ingestion import FetchResult
from app.contracts.profile import ProfileDTO
from app.core import deps, timeutil
from app.core.security import hash_password
from app.core.templating import templates
from app.db import session_factory_for
from app.llm import gateway
from app.llm.fake import FakeLLM
from app.llm.logging import GatewayPayload, capture_payloads
from app.main import create_app
from app.models import Base
from app.models.drl_eval import ACTIVITY_DRL_FILTER_VIEW_SQL
from app.models.platform import User
from app.modules.catalog import service as catalog_service
from app.modules.ingestion import sources as ingestion_sources

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
DEFAULT_NOW = "2026-11-12T09:00:00+07:00"
# Module globals of app/modules/catalog/service.py that create_app() binds (M1, T1.4 part 2).
CATALOG_BINDINGS = ("_read_runtime", "_source_io", "_mutation_io", "_upsert_io", "_moderation_io")


class FixtureUser(FrozenModel):
    """One synthetic student of tests/fixtures/users.json."""

    key: str  # sv1 ... sv6 (demo accounts use the same keys)
    persona: str  # what the account is for in tests
    user: CurrentUser
    profile: ProfileDTO
    calendar_connected: bool


class FixtureActivity(FrozenModel):
    """One case of tests/fixtures/activities.json."""

    case: str
    note: str
    activity: ActivityDTO


def load_fixture_users() -> dict[str, FixtureUser]:
    raw = (FIXTURES_DIR / "users.json").read_bytes()
    return {u.key: u for u in TypeAdapter(list[FixtureUser]).validate_json(raw)}


def load_fixture_activities() -> dict[str, ActivityDTO]:
    raw = (FIXTURES_DIR / "activities.json").read_bytes()
    return {a.case: a.activity for a in TypeAdapter(list[FixtureActivity]).validate_json(raw)}


@pytest.fixture(autouse=True)
def unbound_catalog_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test with the catalog runtime unbound, whatever ran before (see module docstring)."""
    for name in CATALOG_BINDINGS:
        monkeypatch.setattr(catalog_service, name, None)


@pytest.fixture(autouse=True)
def default_open_moderation_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep legacy P0 tests in open mode unless a Plan 4A test sets MODERATION_MODE."""
    monkeypatch.setenv("MODERATION_MODE", "open")


@pytest.fixture(autouse=True)
def offline_source_monitor(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches the real listing pages (see module docstring)."""

    def offline(url: str) -> FetchResult:
        return FetchResult(
            status=FetchStatus.FAILED,
            text=None,
            final_url=None,
            published_date=None,
            error_code="FETCH_FAILED",
            error_vi="Không có mạng trong test.",
        )

    monkeypatch.setattr(ingestion_sources, "download_page", offline)
    monkeypatch.setattr(ingestion_sources, "fetch_url", offline)


@pytest.fixture(autouse=True)
def isolated_regulation_footer() -> Iterator[None]:
    """Undo what ``create_app()`` leaves on the shared template environment (see module docstring)."""
    missing = object()
    before = templates.env.globals.get("regulation_footer", missing)
    yield
    if before is missing:
        templates.env.globals.pop("regulation_footer", None)
    else:
        templates.env.globals["regulation_footer"] = before


@pytest.fixture(autouse=True)
def no_feature_flags_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never depend on a ``FEATURE_*`` variable of the developer's shell (see module docstring)."""
    for name in [key for key in os.environ if key.startswith("FEATURE_")]:
        monkeypatch.delenv(name)


@pytest.fixture
def freeze_now() -> Iterator[Callable[..., datetime]]:
    """Factory that freezes ``timeutil.now()``; the real clock is restored after the test."""

    def freeze(iso: str = DEFAULT_NOW) -> datetime:
        moment = datetime.fromisoformat(iso)
        if moment.tzinfo is None:
            raise ValueError(f"freeze_now needs a timezone-aware moment, got {iso!r}")
        moment = moment.astimezone(UTC)
        timeutil.set_clock(lambda: moment)
        return moment

    try:
        yield freeze
    finally:
        timeutil.set_clock(None)


@pytest.fixture(scope="session")
def fixture_users() -> dict[str, FixtureUser]:
    return load_fixture_users()


@pytest.fixture(scope="session")
def fixture_activities() -> dict[str, ActivityDTO]:
    return load_fixture_activities()


@pytest.fixture
def fake_llm(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Gateway in fake mode with in-memory stores; no Gemini key, network or database."""
    monkeypatch.setenv("LLM_MODE", "fake")
    get_settings.cache_clear()
    FakeLLM.clear()
    gateway.install_memory_stores()
    try:
        yield
    finally:
        FakeLLM.clear()
        gateway.reset_gateway()
        get_settings.cache_clear()


@pytest.fixture
def capture_gateway_payloads() -> Iterator[list[GatewayPayload]]:
    """Every prompt sent through the gateway during the test, in order (IO §10.3)."""
    with capture_payloads() as payloads:
        yield payloads


# --- database, app and login fixtures (M1, T1.5) ---------------------------------------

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
def app_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    key = os.environ.get("CALENDAR_TOKEN_KEY", "").strip()
    if not key:
        key = Fernet.generate_key().decode()
        monkeypatch.setenv("CALENDAR_TOKEN_KEY", key)
    get_settings.cache_clear()
    try:
        yield Settings(_env_file=None, secret_key=SECRET_KEY, calendar_token_key=key)
    finally:
        get_settings.cache_clear()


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
