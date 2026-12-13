"""app/models/platform.py: users, llm_call_logs, llm_cache (docs/02 §4.1).

Structure tests need no database. The constraint tests run on a throwaway PostgreSQL database
built with Base.metadata.create_all (see conftest.py); the migration is tested in chunk G.
"""

import re
import uuid
from datetime import timedelta

from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from app.contracts.enums import LLMCallStatus, LLMPurpose
from app.models import Base
from app.models.base import enum_values
from app.models.platform import LLMCache, LLMCallLog, User

PG = postgresql.dialect()


def _columns(model: type[Base]) -> dict[str, tuple[str, bool]]:
    """{column: (PostgreSQL type, nullable)} of a model, in column order."""
    return {c.name: (c.type.compile(dialect=PG), c.nullable) for c in model.__table__.columns}


def _constraint_names(model: type[Base]) -> set[str]:
    return set(
        re.findall(r"CONSTRAINT (\w+)", str(CreateTable(model.__table__).compile(dialect=PG)))
    )


def _check_text(model: type[Base], name: str) -> str:
    return next(c.sqltext.text for c in model.__table__.constraints if c.name == name)


# --- structure (no database) --------------------------------------------------------------


def test_users_columns() -> None:
    assert _columns(User) == {
        "id": ("UUID", False),
        "email": ("TEXT", False),
        "password_hash": ("TEXT", False),
        "display_name": ("TEXT", True),
        "role": ("TEXT", False),
        "is_active": ("BOOLEAN", False),
        "failed_login_count": ("INTEGER", False),
        "locked_until": ("TIMESTAMP WITH TIME ZONE", True),
        "email_verified_at": ("TIMESTAMP WITH TIME ZONE", True),
        "password_changed_at": ("TIMESTAMP WITH TIME ZONE", True),
        "email_change_notices": ("BOOLEAN", False),
        "created_at": ("TIMESTAMP WITH TIME ZONE", False),
        "updated_at": ("TIMESTAMP WITH TIME ZONE", False),
    }
    assert list(_columns(User)) == [
        "id", "email", "password_hash", "display_name", "role", "is_active",
        "failed_login_count", "locked_until", "email_verified_at", "password_changed_at",
        "email_change_notices", "created_at", "updated_at",
    ]  # fmt: skip


def test_llm_call_logs_columns() -> None:
    assert _columns(LLMCallLog) == {
        "id": ("UUID", False),
        "purpose": ("TEXT", False),
        "model_id": ("TEXT", False),
        "prompt_version": ("TEXT", True),
        "input_hash": ("TEXT", False),
        "cache_hit": ("BOOLEAN", False),
        "input_tokens": ("INTEGER", True),
        "output_tokens": ("INTEGER", True),
        "latency_ms": ("INTEGER", False),
        "status": ("TEXT", False),
        "error": ("TEXT", True),
        "user_id": ("UUID", True),
        "created_at": ("TIMESTAMP WITH TIME ZONE", False),
    }


def test_llm_cache_columns() -> None:
    assert _columns(LLMCache) == {
        "cache_key": ("TEXT", False),
        "purpose": ("TEXT", False),
        "model_id": ("TEXT", False),
        "prompt_version": ("TEXT", True),
        "response_json": ("JSONB", False),
        "created_at": ("TIMESTAMP WITH TIME ZONE", False),
    }


def test_declared_constraint_names() -> None:
    assert _constraint_names(User) == {
        "pk_users",
        "uq_users_email",
        "ck_users_email_lowercase",
        "ck_users_role",
    }
    assert _constraint_names(LLMCallLog) == {
        "pk_llm_call_logs",
        "fk_llm_call_logs_user_id_users",
        "ck_llm_call_logs_purpose_valid",
        "ck_llm_call_logs_status_valid",
        "ck_llm_call_logs_user_id_only_timetable",
    }
    assert _constraint_names(LLMCache) == {
        "pk_llm_cache",
        "ck_llm_cache_purpose_valid",
        "ck_llm_cache_not_timetable",
    }
    assert [i.name for i in LLMCallLog.__table__.indexes] == ["ix_llm_call_logs_created_at"]


def test_enum_checks_come_from_the_enums() -> None:
    for model in (LLMCallLog, LLMCache):
        text_ = _check_text(model, f"ck_{model.__tablename__}_purpose_valid")
        assert re.findall(r"'(\w+)'", text_) == list(enum_values(LLMPurpose))
    status = _check_text(LLMCallLog, "ck_llm_call_logs_status_valid")
    assert re.findall(r"'(\w+)'", status) == list(enum_values(LLMCallStatus))


def test_user_foreign_key_is_set_null() -> None:
    (fk,) = LLMCallLog.__table__.foreign_key_constraints
    assert fk.ondelete == "SET NULL"
    assert fk.referred_table.name == "users"


# --- the database --------------------------------------------------------------------------


def _log(**over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "purpose": "extraction",
        "model_id": "gemini-test",
        "input_hash": "0" * 64,
        "cache_hit": False,
        "latency_ms": 12,
        "status": "ok",
    }
    return values | over


def _user_id(engine: Engine, email: str = "a@example.com") -> uuid.UUID:
    with engine.begin() as connection:
        return connection.execute(
            insert(User).values(email=email, password_hash="hash").returning(User.id)
        ).scalar_one()


def test_constraint_names_in_the_database(pg_models_engine: Engine) -> None:
    query = text(
        "SELECT conname FROM pg_constraint WHERE conrelid = CAST(:t AS regclass) AND contype <> 'n'"
    )
    with pg_models_engine.connect() as connection:
        for model in (User, LLMCallLog, LLMCache):
            names = set(connection.execute(query, {"t": model.__tablename__}).scalars())
            assert names == _constraint_names(model)


def test_user_defaults(pg_models_engine: Engine) -> None:
    user_id = _user_id(pg_models_engine)
    with pg_models_engine.connect() as connection:
        row = connection.execute(select(User).where(User.id == user_id)).one()
    assert row.is_active is True
    assert row.failed_login_count == 0
    assert row.email_change_notices is True
    assert row.display_name is None and row.locked_until is None
    assert row.created_at is not None and row.created_at.tzinfo is not None
    assert row.updated_at == row.created_at


def test_user_email_is_unique(pg_models_engine: Engine, violation) -> None:
    _user_id(pg_models_engine)
    diag = violation(
        pg_models_engine, insert(User).values(email="a@example.com", password_hash="h")
    )
    assert diag.constraint_name == "uq_users_email"


def test_user_email_must_be_lowercase(pg_models_engine: Engine, violation) -> None:
    diag = violation(
        pg_models_engine, insert(User).values(email="A@example.com", password_hash="h")
    )
    assert diag.constraint_name == "ck_users_email_lowercase"


def test_user_requires_email_and_password_hash(pg_models_engine: Engine, violation) -> None:
    assert (
        violation(pg_models_engine, insert(User).values(password_hash="h")).column_name == "email"
    )
    diag = violation(pg_models_engine, insert(User).values(email="b@example.com"))
    assert diag.column_name == "password_hash"


def test_user_updated_at_moves_on_orm_update(pg_models_engine: Engine) -> None:
    with Session(pg_models_engine, expire_on_commit=False) as session:
        user = User(email="c@example.com", password_hash="h")
        session.add(user)
        session.commit()
        first = user.updated_at
        user.display_name = "C"
        session.commit()
        session.refresh(user)
        assert user.updated_at > first
        assert user.created_at < user.updated_at


def test_llm_call_log_accepts_a_valid_row_and_every_enum_value(pg_models_engine: Engine) -> None:
    with pg_models_engine.begin() as connection:
        for purpose in enum_values(LLMPurpose):
            connection.execute(insert(LLMCallLog).values(**_log(purpose=purpose)))
        for status in enum_values(LLMCallStatus):
            connection.execute(insert(LLMCallLog).values(**_log(status=status)))
        count = connection.execute(text("SELECT count(*) FROM llm_call_logs")).scalar_one()
    assert count == len(LLMPurpose) + len(LLMCallStatus)


def test_llm_call_log_rejects_unknown_purpose_and_status(
    pg_models_engine: Engine, violation
) -> None:
    bad_purpose = violation(pg_models_engine, insert(LLMCallLog).values(**_log(purpose="chat")))
    assert bad_purpose.constraint_name == "ck_llm_call_logs_purpose_valid"
    bad_status = violation(pg_models_engine, insert(LLMCallLog).values(**_log(status="done")))
    assert bad_status.constraint_name == "ck_llm_call_logs_status_valid"


def test_llm_call_log_requires_the_not_null_columns(pg_models_engine: Engine, violation) -> None:
    for column in ("purpose", "model_id", "input_hash", "cache_hit", "latency_ms", "status"):
        values = _log()
        del values[column]
        diag = violation(pg_models_engine, insert(LLMCallLog).values(**values))
        assert diag.column_name == column


def test_user_id_is_allowed_only_for_timetable(pg_models_engine: Engine, violation) -> None:
    user_id = _user_id(pg_models_engine)
    diag = violation(pg_models_engine, insert(LLMCallLog).values(**_log(user_id=user_id)))
    assert diag.constraint_name == "ck_llm_call_logs_user_id_only_timetable"
    with pg_models_engine.begin() as connection:
        connection.execute(insert(LLMCallLog).values(**_log(purpose="timetable", user_id=user_id)))


def test_llm_call_log_user_foreign_key(pg_models_engine: Engine, violation) -> None:
    diag = violation(
        pg_models_engine,
        insert(LLMCallLog).values(**_log(purpose="timetable", user_id=uuid.uuid4())),
    )
    assert diag.constraint_name == "fk_llm_call_logs_user_id_users"


def test_deleting_a_user_nulls_the_log_link_and_keeps_the_row(pg_models_engine: Engine) -> None:
    user_id = _user_id(pg_models_engine)
    with pg_models_engine.begin() as connection:
        connection.execute(insert(LLMCallLog).values(**_log(purpose="timetable", user_id=user_id)))
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": user_id})
        rows = connection.execute(select(LLMCallLog.user_id, LLMCallLog.purpose)).all()
    assert rows == [(None, "timetable")]


def test_llm_call_log_created_at_default_and_index(pg_models_engine: Engine) -> None:
    with pg_models_engine.begin() as connection:
        connection.execute(insert(LLMCallLog).values(**_log()))
        created = connection.execute(select(LLMCallLog.created_at)).scalar_one()
        index = connection.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_llm_call_logs_created_at'")
        ).scalar_one()
    assert created.tzinfo is not None and created.utcoffset() == timedelta(0)
    assert "(created_at)" in index


def _cache(**over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "cache_key": "k" * 64,
        "purpose": "extraction",
        "model_id": "gemini-test",
        "response_json": {"title": "x", "n": [1, 2]},
    }
    return values | over


def test_llm_cache_round_trips_json_and_has_no_prompt_version_requirement(
    pg_models_engine: Engine,
) -> None:
    with pg_models_engine.begin() as connection:
        connection.execute(insert(LLMCache).values(**_cache()))
        connection.execute(
            insert(LLMCache).values(**_cache(cache_key="s" * 64, response_json="a text value"))
        )
        rows = dict(connection.execute(select(LLMCache.cache_key, LLMCache.response_json)).all())
        prompt_versions = connection.execute(select(LLMCache.prompt_version)).scalars().all()
    assert rows["k" * 64] == {"title": "x", "n": [1, 2]}
    assert rows["s" * 64] == "a text value"
    assert prompt_versions == [None, None]


def test_llm_cache_primary_key_is_unique(pg_models_engine: Engine, violation) -> None:
    with pg_models_engine.begin() as connection:
        connection.execute(insert(LLMCache).values(**_cache()))
    diag = violation(pg_models_engine, insert(LLMCache).values(**_cache()))
    assert diag.constraint_name == "pk_llm_cache"


def test_llm_cache_never_stores_timetable(pg_models_engine: Engine, violation) -> None:
    diag = violation(pg_models_engine, insert(LLMCache).values(**_cache(purpose="timetable")))
    assert diag.constraint_name == "ck_llm_cache_not_timetable"


def test_llm_cache_rejects_unknown_purpose_and_null_response(
    pg_models_engine: Engine, violation
) -> None:
    diag = violation(pg_models_engine, insert(LLMCache).values(**_cache(purpose="chat")))
    assert diag.constraint_name == "ck_llm_cache_purpose_valid"
    no_response = _cache()
    del no_response["response_json"]
    assert violation(pg_models_engine, insert(LLMCache).values(**no_response)).column_name == (
        "response_json"
    )


def test_throwaway_databases_are_dropped(pg_server: Engine, pg_scratch_url) -> None:
    """The fixture created exactly this database; the leftover check runs on the next tests."""
    with pg_server.connect() as connection:
        found = connection.execute(
            text("SELECT count(*) FROM pg_database WHERE datname = :n"),
            {"n": pg_scratch_url.database},
        ).scalar_one()
    assert found == 1


def test_no_throwaway_database_is_left_behind(pg_server: Engine) -> None:
    with pg_server.connect() as connection:
        left = (
            connection.execute(
                text("SELECT datname FROM pg_database WHERE datname LIKE 'cq\\_t13\\_%'")
            )
            .scalars()
            .all()
        )
    assert left == []
