"""app/models/extraction.py: extraction_runs (docs/02 §4.3)."""

import re
import uuid
from datetime import date

from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.contracts.enums import ExtractionStatus
from app.models.base import enum_values
from app.models.extraction import ExtractionRun
from app.models.ingestion import RawAnnouncement

PG = postgresql.dialect()
TABLE = ExtractionRun.__table__

EXPECTED_CONSTRAINTS = {
    "pk_extraction_runs",
    "fk_extraction_runs_raw_announcement_id_raw_announcements",
    "ck_extraction_runs_status_valid",
}


def test_columns() -> None:
    columns = {c.name: (c.type.compile(dialect=PG), c.nullable) for c in TABLE.columns}
    assert columns == {
        "id": ("UUID", False),
        "raw_announcement_id": ("UUID", False),
        "model_id": ("TEXT", False),
        "prompt_version": ("TEXT", False),
        "status": ("TEXT", False),
        "output_json": ("JSONB", True),
        "normalized_json": ("JSONB", False),
        "warnings": ("JSONB", False),
        "latency_ms": ("INTEGER", True),
        "created_at": ("TIMESTAMP WITH TIME ZONE", False),
    }


def test_declared_constraints_indexes_and_enum_check() -> None:
    ddl = str(CreateTable(TABLE).compile(dialect=PG))
    assert set(re.findall(r"CONSTRAINT (\w+)", ddl)) == EXPECTED_CONSTRAINTS
    assert [i.name for i in TABLE.indexes] == ["ix_extraction_runs_raw_announcement_id"]
    (check,) = (c for c in TABLE.constraints if hasattr(c, "sqltext"))
    assert re.findall(r"'(\w+)'", check.sqltext.text) == list(enum_values(ExtractionStatus))
    (fk,) = TABLE.foreign_key_constraints
    assert (fk.referred_table.name, fk.ondelete) == ("raw_announcements", "CASCADE")


# --- database ------------------------------------------------------------------------------


def _raw_id(engine: Engine) -> object:
    with engine.begin() as connection:
        return connection.execute(
            insert(RawAnnouncement)
            .values(
                input_type="text",
                reference_date=date(2026, 11, 16),
                fetch_status="not_applicable",
                status="received",
            )
            .returning(RawAnnouncement.id)
        ).scalar_one()


def _run(raw_id: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "raw_announcement_id": raw_id,
        "model_id": "gemini-test",
        "prompt_version": "extraction/v1",
        "status": "ok",
    }
    return values | over


def test_constraint_names_in_the_database(pg_models_engine: Engine) -> None:
    with pg_models_engine.connect() as connection:
        names = set(
            connection.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'extraction_runs'::regclass AND contype <> 'n'"
                )
            ).scalars()
        )
    assert names == EXPECTED_CONSTRAINTS


def test_defaults_and_nullable_output(pg_models_engine: Engine) -> None:
    raw_id = _raw_id(pg_models_engine)
    with pg_models_engine.begin() as connection:
        for status in enum_values(ExtractionStatus):
            connection.execute(insert(ExtractionRun).values(**_run(raw_id, status=status)))
        row = connection.execute(select(ExtractionRun).limit(1)).one()
    assert row.output_json is None and row.latency_ms is None
    assert row.normalized_json == [] and row.warnings == []


def test_json_columns_round_trip(pg_models_engine: Engine) -> None:
    raw_id = _raw_id(pg_models_engine)
    normalized = [{"title": "Hiến máu", "tags": ["blood_donation"]}]
    with pg_models_engine.begin() as connection:
        connection.execute(
            insert(ExtractionRun).values(
                **_run(raw_id, output_json={"is_activity": True}, normalized_json=normalized)
            )
        )
        row = connection.execute(select(ExtractionRun)).one()
    assert row.output_json == {"is_activity": True}
    assert row.normalized_json == normalized


def test_rejections(pg_models_engine: Engine, violation) -> None:
    raw_id = _raw_id(pg_models_engine)
    diag = violation(pg_models_engine, insert(ExtractionRun).values(**_run(raw_id, status="x")))
    assert diag.constraint_name == "ck_extraction_runs_status_valid"
    for column in ("raw_announcement_id", "model_id", "prompt_version", "status"):
        values = _run(raw_id)
        del values[column]
        assert (
            violation(pg_models_engine, insert(ExtractionRun).values(**values)).column_name
            == column
        )
    diag = violation(pg_models_engine, insert(ExtractionRun).values(**_run(uuid.uuid4())))
    assert diag.constraint_name == "fk_extraction_runs_raw_announcement_id_raw_announcements"


def test_deleting_the_raw_announcement_deletes_its_runs(pg_models_engine: Engine) -> None:
    raw_id = _raw_id(pg_models_engine)
    with pg_models_engine.begin() as connection:
        connection.execute(insert(ExtractionRun).values(**_run(raw_id)))
        connection.execute(text("DELETE FROM raw_announcements WHERE id = :i"), {"i": raw_id})
        assert connection.execute(text("SELECT count(*) FROM extraction_runs")).scalar_one() == 0
