"""Fixtures for the database tests of T1.3 (tests/unit/core).

Every test that needs PostgreSQL gets its own throwaway database (`cq_t13_<random>`) on the server
named in DATABASE_URL and drops it afterwards; the development database is never touched.
If the server is unreachable the test is skipped locally and FAILS when the CI variable is set.
Manual cleanup after a crashed run: DROP DATABASE "cq_t13_..." WITH (FORCE).

Fixtures:
- pg_server: admin engine (AUTOCOMMIT) used only to create and drop databases.
- pg_scratch_url / pg_scratch_engine: an EMPTY throwaway database (no extensions, no tables).
- pg_models_engine: a throwaway database with the three extensions, every table of
  Base.metadata (create_all) and the view activity_drl_filter.
- seed_factory: `seed_factory(engine)` builds a Seed for any engine (the migration tests use it).
- seed: builds valid parent rows (user, activity, term, participation, regulation, category,
  rule, evaluation, calendar connection).
- violation: runs a statement that must be rejected by a constraint and returns its diagnostics.
"""

import contextlib
import os
import re
import uuid
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any, NoReturn

import pytest
from sqlalchemy import Engine, create_engine, insert, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.config import get_settings
from app.models import Base
from app.models.calendar import CalendarConnection
from app.models.catalog import Activity
from app.models.drl_eval import ACTIVITY_DRL_FILTER_VIEW_SQL, DrlEvaluation
from app.models.platform import User
from app.models.profile import Term
from app.models.regulation import DrlCategory, DrlRule, RegulationVersion
from app.models.tracker import Participation

_EXTENSIONS = ("vector", "pgcrypto", "pg_trgm")
_DB_PREFIX = "cq_t13_"


def _unavailable(reason: str) -> NoReturn:
    """Skip locally, fail in CI (GitHub Actions sets the CI variable)."""
    if os.environ.get("CI"):
        pytest.fail(f"CI requires PostgreSQL for the database tests: {reason}", pytrace=False)
    pytest.skip(f"PostgreSQL not available ({reason}). Start it with: docker compose up -d db")


def _drop_stale_scratch_databases(engine: Engine) -> None:
    """Drop `cq_t13_<12 hex>` databases left by an earlier run that was interrupted.

    A run that is killed (Ctrl-C, a closed terminal, a timeout) never reaches the teardown that
    drops its scratch database, and the leftover makes the sentinel test
    `test_no_throwaway_database_is_left_behind` fail in every later run. This runs once, before
    the first scratch database of THIS session exists, so anything found is stale. There is no
    FORCE: a database that another session still uses cannot be dropped and is left alone. The
    name is checked against the exact pattern before it goes into the statement.
    """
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
def pg_server() -> Iterator[Engine]:
    """Admin engine on the server of DATABASE_URL. Only used to CREATE/DROP DATABASE.

    Also removes scratch databases left by an interrupted earlier run (see the helper above).
    """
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
    _drop_stale_scratch_databases(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def pg_scratch_url(pg_server: Engine) -> Iterator[URL]:
    """Create an empty throwaway database; drop it (with FORCE) at the end of the test."""
    name = f"{_DB_PREFIX}{uuid.uuid4().hex[:12]}"
    with pg_server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield pg_server.url.set(database=name)
    finally:
        with pg_server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def pg_scratch_engine(pg_scratch_url: URL) -> Iterator[Engine]:
    """Engine on an empty throwaway database (the migration test starts from this)."""
    engine = create_engine(pg_scratch_url, connect_args={"connect_timeout": 3})
    yield engine
    engine.dispose()


@pytest.fixture
def pg_models_engine(pg_scratch_engine: Engine) -> Engine:
    """Throwaway database with the extensions and every table of Base.metadata (create_all)."""
    try:
        with pg_scratch_engine.begin() as connection:
            for extension in _EXTENSIONS:
                connection.execute(text(f"CREATE EXTENSION IF NOT EXISTS {extension}"))
    except SQLAlchemyError as exc:
        _unavailable(f"cannot create the extensions {_EXTENSIONS}: {type(exc).__name__}")
    Base.metadata.create_all(pg_scratch_engine)
    with pg_scratch_engine.begin() as connection:
        connection.execute(text(ACTIVITY_DRL_FILTER_VIEW_SQL))
    return pg_scratch_engine


def _violation(engine: Engine, statement: Any, params: dict[str, Any] | None = None) -> Any:
    """Run `statement` in its own transaction; it must raise IntegrityError. Return `.diag`.

    The diagnostics carry `constraint_name` (CHECK, UNIQUE, FK) or `column_name` (NOT NULL).
    """
    try:
        with engine.begin() as connection:
            if params is None:
                connection.execute(statement)
            else:
                connection.execute(statement, params)
    except IntegrityError as exc:
        return exc.orig.diag  # psycopg.errors.Diagnostic
    pytest.fail("the statement was accepted, but a constraint should have rejected it")


@pytest.fixture
def violation() -> Callable[..., Any]:
    """`violation(engine, statement, params=None)` -> psycopg Diagnostic of the rejection."""
    return _violation


class Seed:
    """Builds valid parent rows so a test only spells out the column it is about."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._count = 0

    def _next(self) -> int:
        self._count += 1
        return self._count

    def _add(self, model: Any, **values: Any) -> Any:
        with self.engine.begin() as connection:
            return connection.execute(
                insert(model).values(**values).returning(model.id)
            ).scalar_one()

    def user(self, email: str | None = None) -> Any:
        return self._add(User, email=email or f"u{self._next()}@example.com", password_hash="h")

    def activity(self, **over: Any) -> Any:
        values = {"title": f"A{self._next()}", "status": "published", "confidence_level": "high"}
        return self._add(Activity, **(values | over))

    def regulation(self, **over: Any) -> Any:
        number = self._next()
        values = {
            "code": f"REG-{number}",
            "name": "Test regulation",
            "is_test_fixture": True,
            "term_scope": "semester",
            "status": "draft",
        }
        return self._add(RegulationVersion, **(values | over))

    def category(self, version_id: Any, **over: Any) -> Any:
        values = {
            "regulation_version_id": version_id,
            "code": f"C{self._next()}",
            "name": "Category",
            "max_points": 20,
            "position": 1,
        }
        return self._add(DrlCategory, **(values | over))

    def rule(self, version_id: Any, category_id: Any, **over: Any) -> Any:
        values = {
            "regulation_version_id": version_id,
            "category_id": category_id,
            "code": f"R{self._next()}",
            "description": "Rule",
            "citation": "Điều 1",
            "source_text": "Nguyên văn",
        }
        return self._add(DrlRule, **(values | over))

    def term(self, **over: Any) -> Any:
        number = self._next()
        values = {
            "code": f"2026-2027-T{number}",
            "name": f"Term {number}",
            "start_date": date(2026, 9, 1),
            "end_date": date(2027, 1, 15),
            "is_current": False,
        }
        return self._add(Term, **(values | over))

    def participation(self, user_id: Any, activity_id: Any, term_id: Any, **over: Any) -> Any:
        values = {
            "user_id": user_id,
            "activity_id": activity_id,
            "term_id": term_id,
            "status": "planned",
        }
        return self._add(Participation, **(values | over))

    def calendar_connection(self, user_id: Any, **over: Any) -> Any:
        """A connection row (its primary key is the user id, so that is returned)."""
        values = {
            "user_id": user_id,
            "provider": "google",
            "encrypted_refresh_token": b"gAAAAA-not-a-real-token",
            "status": "active",
        }
        with self.engine.begin() as connection:
            connection.execute(insert(CalendarConnection).values(**(values | over)))
        return user_id

    def evaluation(self, activity_id: Any, version_id: Any, **over: Any) -> Any:
        values = {
            "activity_id": activity_id,
            "regulation_version_id": version_id,
            "evaluator_version": "rules-1.0.0+drl_tagger/v1",
            "organizer_level": "faculty",
            "overall_basis": "estimated",
            "is_current": True,
        }
        return self._add(DrlEvaluation, **(values | over))


@pytest.fixture
def seed(pg_models_engine: Engine) -> Seed:
    """`seed.user()`, `.activity()`, `.term()`, `.participation(u, a, t)`, `.regulation()`, ..."""
    return Seed(pg_models_engine)


@pytest.fixture
def seed_factory() -> Callable[[Engine], Seed]:
    """`seed_factory(engine)` -> a Seed on that engine (for databases not made by create_all)."""
    return Seed
