"""Shared test fixtures for every test (T3.4).

Owner: M3 | Layer: edge | Status: partial (clock and JSON fixtures; gateway capture and fake
calendar wait for app/llm/gateway.py, M1 T1.6, and the fake Google client, M7)
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §5; docs/planning/03 §3-§4.

Fixtures
- ``freeze_now(iso=DEFAULT_NOW) -> datetime``: makes ``app.core.timeutil.now()`` return that aware
  moment until the test ends (planning 03 §3: "2026-11-12T09:00:00+07:00").
- ``fixture_users``: ``{"sv1": FixtureUser, ...}`` from tests/fixtures/users.json (6 synthetic
  students: CurrentUser + ProfileDTO + persona).
- ``fixture_activities``: ``{case: ActivityDTO}`` from tests/fixtures/activities.json (25 cases,
  dates set around DEFAULT_NOW).

Database, app and login helpers (``integration_engine``, ``app``, ``make_client``, ``make_user``,
``login_as``) live in tests/integration/conftest.py (M1, T1.5) and are used from there.
"""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from app.contracts.activity import ActivityDTO
from app.contracts.common import CurrentUser, FrozenModel
from app.contracts.profile import ProfileDTO
from app.core import timeutil

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
DEFAULT_NOW = "2026-11-12T09:00:00+07:00"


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
