"""Session factory: bound to the engine, no connection opened, cached, uses get_engine lazily."""

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine

import app.db as db


@pytest.fixture
def engine():
    # Port 1 on loopback: nothing listens, so any accidental connection would fail loudly.
    engine = create_engine(
        "postgresql+psycopg://u:p@127.0.0.1:1/d", connect_args={"connect_timeout": 1}
    )
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def _clear_factory_cache() -> Iterator[None]:
    db.get_session_factory.cache_clear()
    yield
    db.get_session_factory.cache_clear()


def test_session_factory_for_binds_the_engine_without_connecting(engine) -> None:
    factory = db.session_factory_for(engine)
    with factory() as session:
        assert session.get_bind() is engine
        assert session.expire_on_commit is False
        assert session.autoflush is True


def test_get_session_factory_is_cached_and_reads_get_engine_lazily(
    monkeypatch: pytest.MonkeyPatch, engine
) -> None:
    calls: list[int] = []

    def fake_get_engine():
        calls.append(1)
        return engine

    monkeypatch.setattr("app.db.get_engine", fake_get_engine)
    assert calls == []  # importing app.db did not create an engine
    first = db.get_session_factory()
    second = db.get_session_factory()
    assert first is second
    assert calls == [1]
    with first() as session:
        assert session.get_bind() is engine
