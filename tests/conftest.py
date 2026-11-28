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

Database, app and login helpers (``integration_engine``, ``app``, ``make_client``, ``make_user``,
``login_as``) live in tests/integration/conftest.py (M1, T1.5) and are used from there.
"""

import os
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from app.config import get_settings
from app.contracts.activity import ActivityDTO
from app.contracts.common import CurrentUser, FrozenModel
from app.contracts.enums import FetchStatus
from app.contracts.ingestion import FetchResult
from app.contracts.profile import ProfileDTO
from app.core import timeutil
from app.core.templating import templates
from app.llm import gateway
from app.llm.fake import FakeLLM
from app.llm.logging import GatewayPayload, capture_payloads
from app.modules.catalog import service as catalog_service
from app.modules.ingestion import sources as ingestion_sources

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
DEFAULT_NOW = "2026-11-12T09:00:00+07:00"
# Module globals of app/modules/catalog/service.py that create_app() binds (M1, T1.4 part 2).
CATALOG_BINDINGS = ("_read_runtime", "_source_io", "_mutation_io", "_upsert_io")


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
