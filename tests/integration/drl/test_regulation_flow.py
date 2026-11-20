"""PostgreSQL-only verification of M4 ARRAY/JSONB, activation locks and after-commit events.

All tests load regulation data into throwaway databases.
"""

import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session

from alembic import command
from app.contracts.events import RegulationActivated
from app.core import events
from app.models.regulation import DrlCategory, DrlRule, RegulationVersion
from app.modules.drl import regulation

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE = REPO_ROOT / "data/regulation/TEST_fixture.yaml"


@pytest.fixture
def migrated_regulation_engine(integration_server: Engine) -> Iterator[Engine]:
    """Apply actual Alembic migration(s) to an empty temporary PostgreSQL database."""
    name = f"cq_t42_{uuid4().hex[:12]}"
    with integration_server.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
    engine = create_engine(
        integration_server.url.set(database=name), connect_args={"connect_timeout": 3}
    )
    try:
        config = Config()
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()
        with integration_server.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_cli_activates_test_fixture_on_migrated_postgres(
    migrated_regulation_engine: Engine,
) -> None:
    env = {
        **os.environ,
        "APP_ENV": "development",
        # Passed only through the subprocess environment. Never print the URL.
        "DATABASE_URL": migrated_regulation_engine.url.render_as_string(hide_password=False),
    }
    args = [sys.executable, "-m", "scripts.load_regulation", str(FIXTURE), "--activate"]

    def activate() -> None:
        result = subprocess.run(
            args,
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        assert result.returncode == 0, result.stderr

    def read_active() -> RegulationVersion:
        with Session(migrated_regulation_engine, expire_on_commit=False) as db:
            [version] = db.scalars(select(RegulationVersion)).all()
            assert version.status == "active"
            assert version.activated_at is not None
            active = regulation.get_active_regulation(db)
            assert active is not None
            assert active.id == version.id
            assert active.code == "TEST-FIXTURE-0"
            assert active.is_test_fixture
            assert len(active.categories) == 5
            assert len(active.rules) == 3
            assert db.scalar(select(func.count()).select_from(DrlCategory)) == 5
            assert db.scalar(select(func.count()).select_from(DrlRule)) == 3
            return version

    activate()
    first = read_active()
    activate()
    second = read_active()
    assert (first.id, first.activated_at) == (second.id, second.activated_at)


def test_postgres_round_trip_switch_and_event(
    session_factory, tmp_path: Path, monkeypatch, freeze_now
) -> None:
    freeze_now("2026-11-21T10:00:00+07:00")
    monkeypatch.setattr(events, "_subscribers", {})
    received = []

    def after_commit(event: RegulationActivated) -> None:
        with session_factory() as db:
            assert db.get(RegulationVersion, event.regulation_version_id).status == "active"
        received.append(event.regulation_version_id)

    events.subscribe(RegulationActivated, after_commit)
    other = tmp_path / "second.yaml"
    other.write_text(
        FIXTURE.read_text(encoding="utf-8").replace("TEST-FIXTURE-0", "TEST-FIXTURE-PG"),
        encoding="utf-8",
    )
    with session_factory() as db:
        first = regulation.load_regulation_file(db, FIXTURE, activate=True, approved_by="")
        second = regulation.load_regulation_file(db, other, activate=True, approved_by="")
        assert regulation.get_active_regulation(db).id == second
        assert regulation.get_regulation(db, first).rules[0].conditions.features_all == [
            "test_attendance"
        ]
        assert db.get(RegulationVersion, first).status == "archived"
        category = db.scalar(
            select(DrlCategory).where(
                DrlCategory.regulation_version_id == first, DrlCategory.code == "C3"
            )
        )
        assert category.aliases == ["tiêu chí 3", "mục 3"]
    assert received == [first, second]


def test_concurrent_activations_leave_exactly_one_active(
    session_factory, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(events, "_subscribers", {})
    paths = []
    for index in range(2):
        path = tmp_path / f"version-{index}.yaml"
        path.write_text(
            FIXTURE.read_text(encoding="utf-8").replace(
                "TEST-FIXTURE-0", f"TEST-CONCURRENT-{index}"
            ),
            encoding="utf-8",
        )
        paths.append(path)

    def activate(path: Path):
        with session_factory() as db:
            return regulation.load_regulation_file(db, path, activate=True, approved_by="")

    with ThreadPoolExecutor(max_workers=2) as executor:
        versions = list(executor.map(activate, paths))
    assert len(set(versions)) == 2
    with session_factory() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(RegulationVersion)
                .where(RegulationVersion.status == "active")
            )
            == 1
        )
        assert db.scalar(select(func.count()).select_from(RegulationVersion)) == 2
