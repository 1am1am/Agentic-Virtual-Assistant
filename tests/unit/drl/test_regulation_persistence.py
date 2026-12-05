"""Exercise real ORM transactions using SQLite type variants only inside this fixture.

This does not validate PostgreSQL advisory locks, JSONB/ARRAY binding or migrations;
the companion PostgreSQL integration suite covers those when a server is available.
"""

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import JSON, MetaData, create_engine, func, select
from sqlalchemy.orm import Session

from app.config import AppEnv, Settings
from app.contracts.enums import RegulationStatus
from app.contracts.events import RegulationActivated
from app.core import events
from app.core.errors import InvalidStateError, NotFoundError, ValidationError
from app.models.regulation import DrlCategory, DrlRule, RegulationVersion
from app.modules.drl import regulation as api
from app.modules.drl import regulation_loader as loader

FIXTURE = Path(__file__).resolve().parents[3] / "data/regulation/TEST_fixture.yaml"
OFFICIAL = Path(__file__).resolve().parents[3] / "data/regulation/hcmus_drl_tt40_2026.yaml"


@pytest.fixture
def db(monkeypatch) -> Iterator[Session]:
    # Production PostgreSQL types/schema stay unchanged after this fixture.
    for column in (DrlCategory.__table__.c.aliases, DrlRule.__table__.c.conditions):
        monkeypatch.setattr(column, "type", column.type.with_variant(JSON(), "sqlite"))
    metadata = MetaData()
    for model in (RegulationVersion, DrlCategory, DrlRule):
        table = model.__table__.to_metadata(metadata)
        for column in table.c:
            if column.name in {"aliases", "conditions"}:
                column.server_default = None
        for index in table.indexes:
            if index.dialect_options["postgresql"].get("where") is not None:
                index.dialect_options["sqlite"]["where"] = index.dialect_options["postgresql"][
                    "where"
                ]
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(
        loader, "get_settings", lambda: Settings(_env_file=None, app_env="development")
    )
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _second(tmp_path: Path) -> Path:
    path = tmp_path / "second.yaml"
    path.write_text(
        FIXTURE.read_text(encoding="utf-8").replace("TEST-FIXTURE-0", "TEST-FIXTURE-1"),
        encoding="utf-8",
    )
    return path


def test_load_activate_old_readable_and_after_commit_event(
    db: Session, tmp_path: Path, freeze_now
) -> None:
    moment = freeze_now("2026-11-21T10:00:00+07:00")
    observed = []

    def handler(event: RegulationActivated) -> None:
        with Session(db.get_bind()) as other:
            version = other.get(RegulationVersion, event.regulation_version_id)
            observed.append((version.status, event.occurred_at))

    events.subscribe(RegulationActivated, handler)
    assert api.get_active_regulation(db) is None
    first = api.load_regulation_file(db, FIXTURE, activate=True, approved_by="")
    assert observed == [(RegulationStatus.ACTIVE, moment)]
    second = api.load_regulation_file(db, _second(tmp_path), activate=True, approved_by="")
    assert len(observed) == 2
    assert api.get_active_regulation(db).id == second
    assert api.get_regulation(db, first).code == "TEST-FIXTURE-0"
    assert db.get(RegulationVersion, first).status == RegulationStatus.ARCHIVED
    assert (
        db.scalar(
            select(func.count())
            .select_from(RegulationVersion)
            .where(RegulationVersion.status == RegulationStatus.ACTIVE)
        )
        == 1
    )
    result = api.get_regulation(db, first)
    assert len(result.categories) == 5 and len(result.rules) == 3
    assert result.features == ["test_attendance", "test_competition", "test_recognition"]
    assert result.rules[0].specificity == 2
    assert result.total_max == 100


def test_draft_is_inactive_and_repeated_import_is_idempotent(db: Session) -> None:
    first = api.load_regulation_file(db, FIXTURE, activate=False, approved_by="")
    assert api.get_active_regulation(db) is None
    assert first == api.load_regulation_file(db, FIXTURE, activate=False, approved_by="")
    assert db.scalar(select(func.count()).select_from(DrlRule)) == 3
    api.activate_version(db, first)
    assert api.get_active_regulation(db).id == first
    api.activate_version(db, first)


def test_reusing_code_for_changed_contents_fails_without_touching_active(
    db: Session, tmp_path: Path
) -> None:
    first = api.load_regulation_file(db, FIXTURE, activate=True, approved_by="")
    changed = tmp_path / "changed.yaml"
    changed.write_text(
        FIXTURE.read_text(encoding="utf-8").replace("points_min: 2", "points_min: 1"),
        encoding="utf-8",
    )
    with pytest.raises(InvalidStateError):
        api.load_regulation_file(db, changed, activate=True, approved_by="")
    assert api.get_active_regulation(db).id == first
    assert len(api.get_regulation(db, first).rules) == 3


def test_test_guard_and_override_at_both_activation_paths(db: Session, monkeypatch) -> None:
    version_id = api.load_regulation_file(db, FIXTURE, activate=False, approved_by="")
    monkeypatch.setattr(loader, "get_settings", lambda: Settings(_env_file=None, app_env="demo"))
    monkeypatch.setattr(
        loader, "_LoaderSettings", lambda: type("Flags", (), {"allow_test_regulation": False})()
    )
    with pytest.raises(ValidationError, match="TEST"):
        api.activate_version(db, version_id)
    with pytest.raises(ValidationError, match="TEST"):
        api.load_regulation_file(db, FIXTURE, activate=True, approved_by="")
    assert api.get_active_regulation(db) is None
    monkeypatch.setattr(
        loader, "_LoaderSettings", lambda: type("Flags", (), {"allow_test_regulation": True})()
    )
    api.activate_version(db, version_id)
    assert api.get_active_regulation(db).id == version_id


def _production_settings(*, allow_test_regulation: bool) -> Settings:
    return Settings(
        _env_file=None,
        app_env=AppEnv.PRODUCTION,
        secret_key="s" * 32,
        calendar_token_key=Fernet.generate_key().decode(),
        public_base_url="https://campusquest.example.com",
        llm_mode="real",
        google_calendar_mode="real",
        allow_test_regulation=allow_test_regulation,
    )


@pytest.mark.parametrize("allow_test_regulation", [False, True])
def test_production_always_blocks_test_regulation_activation(
    db: Session, monkeypatch: pytest.MonkeyPatch, allow_test_regulation: bool
) -> None:
    version_id = api.load_regulation_file(db, FIXTURE, activate=False, approved_by="")
    prod_settings = _production_settings(allow_test_regulation=allow_test_regulation)
    monkeypatch.setenv("ALLOW_TEST_REGULATION", "true" if allow_test_regulation else "false")
    monkeypatch.setattr(loader, "get_settings", lambda: prod_settings)
    monkeypatch.setattr(
        loader,
        "_LoaderSettings",
        lambda: type("Flags", (), {"allow_test_regulation": allow_test_regulation})(),
    )

    with pytest.raises(ValidationError, match="TEST.*production"):
        api.activate_version(db, version_id)
    with pytest.raises(ValidationError, match="TEST.*production"):
        api.load_regulation_file(db, FIXTURE, activate=True, approved_by="M4,M5")
    assert api.get_active_regulation(db) is None


def test_production_allows_signed_official_regulation_activation(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    prod_settings = _production_settings(allow_test_regulation=False)
    monkeypatch.setattr(loader, "get_settings", lambda: prod_settings)

    version_id = api.load_regulation_file(db, OFFICIAL, activate=True, approved_by="M4,M5")
    active = api.get_active_regulation(db)
    assert active is not None
    assert active.id == version_id
    assert active.code == "HCMUS-DRL-2026-COMBINED"
    assert active.is_test_fixture is False


def test_missing_version_returns_404(db: Session) -> None:
    with pytest.raises(NotFoundError):
        api.get_regulation(db, uuid4())
    with pytest.raises(NotFoundError):
        api.activate_version(db, uuid4())


def test_unstored_vocabulary_is_rejected_instead_of_silently_lost(
    db: Session, tmp_path: Path
) -> None:
    path = tmp_path / "extra-feature.yaml"
    path.write_text(
        FIXTURE.read_text(encoding="utf-8").replace(
            "features:\n", "features:\n  - unused_feature\n", 1
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="metadata"):
        api.load_regulation_file(db, path, activate=False, approved_by="")
    assert db.scalar(select(func.count()).select_from(RegulationVersion)) == 0


@pytest.mark.parametrize("activate", [False, True])
def test_review_markers_cannot_be_imported(db: Session, tmp_path: Path, activate: bool) -> None:
    marked = tmp_path / "unreviewed.yaml"
    marked.write_bytes(b"# VERIFY\n" + FIXTURE.read_bytes())
    with pytest.raises(ValidationError, match="# VERIFY"):
        api.load_regulation_file(db, marked, activate=activate, approved_by="Test reviewers")
    assert db.scalar(select(func.count()).select_from(RegulationVersion)) == 0
