"""PostgreSQL tests for SqlCacheStore and SqlCallLogStore (T1.6 chunk B).

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Uses the throwaway-database fixtures of tests/unit/core/conftest.py (skipped locally without
PostgreSQL, failing in CI).
"""

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import OperationalError

from app.contracts.enums import LLMCallStatus, LLMPurpose
from app.db import session_factory_for
from app.llm.cache import CacheEntry, SqlCacheStore
from app.llm.logging import SqlCallLogStore, make_log_entry
from app.models.platform import LLMCache, LLMCallLog, User

KEY_A = "a" * 64
KEY_B = "b" * 64


_DEFAULT = object()


def cache_entry(key: str = KEY_A, value=_DEFAULT) -> CacheEntry:
    return CacheEntry(
        cache_key=key,
        purpose=LLMPurpose.EXTRACTION,
        model_id="m",
        prompt_version="extraction/v1",
        response_json={"title": "Hội thảo"} if value is _DEFAULT else value,
    )


def log_entry(**overrides):
    args = {
        "purpose": LLMPurpose.EXTRACTION,
        "model_id": "m",
        "prompt_version": "extraction/v1",
        "input_hash": "h" * 64,
        "cache_hit": False,
        "latency_ms": 120,
        "status": LLMCallStatus.OK,
        "input_tokens": 10,
        "output_tokens": 20,
    }
    args.update(overrides)
    return make_log_entry(**args)


class _BrokenFactory:
    """A session factory whose sessions cannot reach the database."""

    def __call__(self):
        raise OperationalError("SELECT 1", {}, Exception("password=hunter2 host=db"))


def test_cache_round_trip(pg_models_engine: Engine) -> None:
    store = SqlCacheStore(session_factory_for(pg_models_engine))
    assert store.get(KEY_A) is None
    store.put(cache_entry())
    got = store.get(KEY_A)
    assert got == cache_entry()
    assert got.response_json == {"title": "Hội thảo"}


@pytest.mark.parametrize("value", ["plain text answer", [0.1, 0.2], {"a": None}, 7, None])
def test_cache_keeps_any_json_value(pg_models_engine: Engine, value) -> None:
    store = SqlCacheStore(session_factory_for(pg_models_engine))
    store.put(cache_entry(value=value))
    assert store.get(KEY_A).response_json == value


def test_cache_first_write_wins(pg_models_engine: Engine) -> None:
    store = SqlCacheStore(session_factory_for(pg_models_engine))
    store.put(cache_entry(value={"n": 1}))
    store.put(cache_entry(value={"n": 2}))
    assert store.get(KEY_A).response_json == {"n": 1}
    with session_factory_for(pg_models_engine)() as session:
        assert session.scalar(select(func.count()).select_from(LLMCache)) == 1


def test_cache_commits_independently_of_a_rolled_back_caller(pg_models_engine: Engine) -> None:
    factory = session_factory_for(pg_models_engine)
    caller = factory()
    caller.add(User(email="caller@example.com", password_hash="x"))
    caller.flush()  # the caller's transaction is open and uncommitted
    SqlCacheStore(factory).put(cache_entry(KEY_B))
    caller.rollback()
    caller.close()
    assert SqlCacheStore(factory).get(KEY_B) is not None


def test_cache_errors_are_swallowed_and_not_logged_with_details(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = SqlCacheStore(_BrokenFactory())
    assert store.get(KEY_A) is None
    store.put(cache_entry())  # must not raise
    assert "hunter2" not in caplog.text
    assert "OperationalError" in caplog.text


def test_log_row_has_the_entry_values_and_no_content(pg_models_engine: Engine) -> None:
    factory = session_factory_for(pg_models_engine)
    SqlCallLogStore(factory).write(log_entry())
    with factory() as session:
        row = session.scalars(select(LLMCallLog)).one()
    assert (row.purpose, row.model_id, row.prompt_version) == ("extraction", "m", "extraction/v1")
    assert (row.input_hash, row.cache_hit, row.status) == ("h" * 64, False, "ok")
    assert (row.input_tokens, row.output_tokens, row.latency_ms) == (10, 20, 120)
    assert row.error is None and row.user_id is None
    assert row.created_at is not None


def test_error_log_row_stores_only_the_error_description(pg_models_engine: Engine) -> None:
    factory = session_factory_for(pg_models_engine)
    SqlCallLogStore(factory).write(
        log_entry(status=LLMCallStatus.ERROR, error=ValueError("the whole prompt text"))
    )
    with factory() as session:
        assert session.scalars(select(LLMCallLog.error)).one() == "ValueError"


def test_user_id_is_stored_only_for_timetable(pg_models_engine: Engine) -> None:
    factory = session_factory_for(pg_models_engine)
    with factory() as session:
        user = User(email="student@example.com", password_hash="x")
        session.add(user)
        session.commit()
        user_id = user.id
    store = SqlCallLogStore(factory)
    store.write(log_entry(user_id=user_id))  # extraction: dropped by make_log_entry
    store.write(
        log_entry(purpose=LLMPurpose.TIMETABLE, prompt_version="timetable/v1", user_id=user_id)
    )
    with factory() as session:
        rows = {r.purpose: r.user_id for r in session.scalars(select(LLMCallLog))}
    assert rows == {"extraction": None, "timetable": user_id}


def test_log_commits_independently_of_a_rolled_back_caller(pg_models_engine: Engine) -> None:
    factory = session_factory_for(pg_models_engine)
    caller = factory()
    caller.add(User(email="caller@example.com", password_hash="x"))
    caller.flush()
    SqlCallLogStore(factory).write(log_entry())
    caller.rollback()
    caller.close()
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(LLMCallLog)) == 1
        assert session.scalar(select(func.count()).select_from(User)) == 0


def test_log_errors_are_swallowed(caplog: pytest.LogCaptureFixture) -> None:
    SqlCallLogStore(_BrokenFactory()).write(log_entry())  # must not raise
    assert "hunter2" not in caplog.text
    assert "OperationalError" in caplog.text
