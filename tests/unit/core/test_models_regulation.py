"""app/models/regulation.py: regulation_versions, drl_categories, drl_rules, regulation_passages."""

import re
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.schema import CreateTable

from app.contracts.enums import RegulationStatus, TermScope
from app.models import Base
from app.models.base import enum_values
from app.models.regulation import DrlCategory, DrlRule, RegulationPassage, RegulationVersion

PG = postgresql.dialect()
TZ = "TIMESTAMP WITH TIME ZONE"


def _columns(model: type[Base]) -> dict[str, tuple[str, bool]]:
    return {c.name: (c.type.compile(dialect=PG), c.nullable) for c in model.__table__.columns}


def _declared(model: type[Base]) -> set[str]:
    return set(
        re.findall(r"CONSTRAINT (\w+)", str(CreateTable(model.__table__).compile(dialect=PG)))
    )


VERSION_CONSTRAINTS = {
    "pk_regulation_versions",
    "uq_regulation_versions_code",
    "ck_regulation_versions_term_scope_valid",
    "ck_regulation_versions_status_valid",
}
CATEGORY_CONSTRAINTS = {
    "pk_drl_categories",
    "fk_drl_categories_regulation_version_id_regulation_versions",
    "uq_drl_categories_regulation_version_id_code",
}
RULE_CONSTRAINTS = {
    "pk_drl_rules",
    "fk_drl_rules_regulation_version_id_regulation_versions",
    "fk_drl_rules_category_id_drl_categories",
    "uq_drl_rules_regulation_version_id_code",
    "ck_drl_rules_points_min_nonnegative",
    "ck_drl_rules_points_max_nonnegative",
    "ck_drl_rules_points_range",
}


# --- structure -----------------------------------------------------------------------------


def test_columns() -> None:
    assert _columns(RegulationVersion) == {
        "id": ("UUID", False),
        "code": ("TEXT", False),
        "name": ("TEXT", False),
        "is_test_fixture": ("BOOLEAN", False),
        "document_reference": ("TEXT", True),
        "term_scope": ("TEXT", False),
        "effective_from": ("DATE", True),
        "effective_to": ("DATE", True),
        "status": ("TEXT", False),
        "approved_by": ("TEXT", True),
        "file_sha256": ("TEXT", True),
        "activated_at": (TZ, True),
        "created_at": (TZ, False),
    }
    assert _columns(DrlCategory) == {
        "id": ("UUID", False),
        "regulation_version_id": ("UUID", False),
        "code": ("TEXT", False),
        "name": ("TEXT", False),
        "max_points": ("NUMERIC(5, 2)", False),
        "aliases": ("TEXT[]", False),
        "position": ("INTEGER", False),
    }
    assert _columns(DrlRule) == {
        "id": ("UUID", False),
        "regulation_version_id": ("UUID", False),
        "category_id": ("UUID", False),
        "code": ("TEXT", False),
        "description": ("TEXT", False),
        "conditions": ("JSONB", False),
        "points_min": ("NUMERIC(5, 2)", True),
        "points_max": ("NUMERIC(5, 2)", True),
        "per_term_cap": ("NUMERIC(5, 2)", True),
        "citation": ("TEXT", False),
        "source_text": ("TEXT", False),
        "specificity": ("INTEGER", False),
    }
    assert _columns(RegulationPassage) == {
        "id": ("UUID", False),
        "regulation_version_id": ("UUID", False),
        "rule_id": ("UUID", True),
        "heading": ("TEXT", False),
        "text": ("TEXT", False),
        "embedding": ("VECTOR(768)", True),
    }


def test_declared_constraints_and_enum_checks() -> None:
    assert _declared(RegulationVersion) == VERSION_CONSTRAINTS
    assert _declared(DrlCategory) == CATEGORY_CONSTRAINTS
    assert _declared(DrlRule) == RULE_CONSTRAINTS
    for column, enum in (("term_scope", TermScope), ("status", RegulationStatus)):
        check = next(
            c.sqltext.text
            for c in RegulationVersion.__table__.constraints
            if c.name == f"ck_regulation_versions_{column}_valid"
        )
        assert re.findall(r"'(\w+)'", check) == list(enum_values(enum))


def test_foreign_key_delete_rules() -> None:
    def rules(model: type[Base]) -> dict[str, tuple[str, str | None]]:
        return {
            fk.parent.name: (fk.target_fullname, fk.ondelete) for fk in model.__table__.foreign_keys
        }

    assert rules(DrlCategory) == {"regulation_version_id": ("regulation_versions.id", "CASCADE")}
    assert rules(DrlRule) == {
        "regulation_version_id": ("regulation_versions.id", "CASCADE"),
        "category_id": ("drl_categories.id", "CASCADE"),
    }
    assert rules(RegulationPassage) == {
        "regulation_version_id": ("regulation_versions.id", "CASCADE"),
        "rule_id": ("drl_rules.id", "SET NULL"),
    }


# --- database ------------------------------------------------------------------------------


def _db_names(engine: Engine, table: str) -> set[str]:
    with engine.connect() as connection:
        return set(
            connection.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = CAST(:t AS regclass) AND contype <> 'n'"
                ),
                {"t": table},
            ).scalars()
        )


def test_constraint_names_and_indexes_in_the_database(pg_models_engine: Engine) -> None:
    assert _db_names(pg_models_engine, "regulation_versions") == VERSION_CONSTRAINTS
    assert _db_names(pg_models_engine, "drl_categories") == CATEGORY_CONSTRAINTS
    assert _db_names(pg_models_engine, "drl_rules") == RULE_CONSTRAINTS
    assert _db_names(pg_models_engine, "regulation_passages") == _declared(RegulationPassage)
    with pg_models_engine.connect() as connection:
        indexes = dict(
            connection.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE tablename IN "
                    "('regulation_versions', 'regulation_passages')"
                )
            ).all()
        )
    assert "WHERE (status = 'active'::text)" in indexes["uq_regulation_versions_one_active"]
    assert "USING hnsw (embedding vector_cosine_ops)" in indexes["ix_regulation_passages_embedding"]


def test_inv1_only_one_active_version(pg_models_engine: Engine, seed, violation) -> None:
    first = seed.regulation(status="active")
    for status in ("draft", "draft", "archived", "archived"):
        seed.regulation(status=status)
    diag = violation(
        pg_models_engine,
        insert(RegulationVersion).values(
            code="REG-X", name="n", is_test_fixture=False, term_scope="semester", status="active"
        ),
    )
    assert diag.constraint_name == "uq_regulation_versions_one_active"
    with pg_models_engine.begin() as connection:  # archive the old one, then another can be active
        connection.execute(
            text("UPDATE regulation_versions SET status = 'archived' WHERE id = :i"), {"i": first}
        )
    seed.regulation(status="active")


def test_regulation_version_rules(pg_models_engine: Engine, seed, violation) -> None:
    seed.regulation(code="HCMUS-DRL-2025")
    base = {"name": "n", "is_test_fixture": False, "term_scope": "semester", "status": "draft"}
    diag = violation(
        pg_models_engine, insert(RegulationVersion).values(code="HCMUS-DRL-2025", **base)
    )
    assert diag.constraint_name == "uq_regulation_versions_code"
    for column in ("term_scope", "status"):
        diag = violation(
            pg_models_engine,
            insert(RegulationVersion).values(code="Z", **(base | {column: "x"})),
        )
        assert diag.constraint_name == f"ck_regulation_versions_{column}_valid"
    for column in ("code", "name", "is_test_fixture", "term_scope", "status"):
        values = {"code": "Y"} | base
        del values[column]
        diag = violation(pg_models_engine, insert(RegulationVersion).values(**values))
        assert diag.column_name == column
    for scope in enum_values(TermScope):
        seed.regulation(term_scope=scope)
    with pg_models_engine.connect() as connection:
        row = connection.execute(select(RegulationVersion).limit(1)).one()
    assert row.created_at.tzinfo is not None and row.effective_to is None


def test_dates_and_null_activation(pg_models_engine: Engine, seed) -> None:
    seed.regulation(effective_from=date(2025, 8, 1), approved_by="A, B", file_sha256="0" * 64)
    with pg_models_engine.connect() as connection:
        row = connection.execute(select(RegulationVersion)).one()
    assert row.effective_from == date(2025, 8, 1) and row.activated_at is None


def test_categories(pg_models_engine: Engine, seed, violation) -> None:
    version, other = seed.regulation(), seed.regulation()
    category = seed.category(version, code="C1", max_points=Decimal("20.00"))
    seed.category(other, code="C1")  # same code in another version is fine
    diag = violation(
        pg_models_engine,
        insert(DrlCategory).values(
            regulation_version_id=version, code="C1", name="n", max_points=5, position=2
        ),
    )
    assert diag.constraint_name == "uq_drl_categories_regulation_version_id_code"
    with pg_models_engine.connect() as connection:
        row = connection.execute(select(DrlCategory).where(DrlCategory.id == category)).one()
    assert row.aliases == [] and row.max_points == Decimal("20.00")
    for column in ("regulation_version_id", "code", "name", "max_points", "position"):
        values = {
            "regulation_version_id": version,
            "code": "N",
            "name": "n",
            "max_points": 1,
            "position": 1,
        }
        del values[column]
        assert (
            violation(pg_models_engine, insert(DrlCategory).values(**values)).column_name == column
        )
    with pytest.raises(DBAPIError), pg_models_engine.begin() as connection:  # numeric(5,2) overflow
        connection.execute(
            insert(DrlCategory).values(
                regulation_version_id=version, code="BIG", name="n", max_points=1000, position=1
            )
        )


def test_rules(pg_models_engine: Engine, seed, violation) -> None:
    version = seed.regulation()
    category = seed.category(version)
    seed.rule(version, category, code="R1", points_min=2, points_max=5, per_term_cap=10)
    seed.rule(version, category, code="R2")  # qualitative: no points at all
    seed.rule(version, category, code="R3", points_min=3, points_max=3)
    with pg_models_engine.connect() as connection:
        row = connection.execute(select(DrlRule).where(DrlRule.code == "R2")).one()
    assert row.conditions == {} and row.specificity == 0 and row.points_min is None
    base = {
        "regulation_version_id": version,
        "category_id": category,
        "description": "d",
        "citation": "c",
        "source_text": "s",
    }
    diag = violation(pg_models_engine, insert(DrlRule).values(code="R1", **base))
    assert diag.constraint_name == "uq_drl_rules_regulation_version_id_code"
    for name, extra in (
        ("ck_drl_rules_points_min_nonnegative", {"points_min": -1}),
        ("ck_drl_rules_points_max_nonnegative", {"points_max": -1}),
        ("ck_drl_rules_points_range", {"points_min": 5, "points_max": 2}),
    ):
        diag = violation(pg_models_engine, insert(DrlRule).values(code="BAD", **base, **extra))
        assert diag.constraint_name == name
    for column in ("description", "citation", "source_text", "code"):
        values = {"code": "Q"} | base
        del values[column]
        assert violation(pg_models_engine, insert(DrlRule).values(**values)).column_name == column


def test_rules_and_categories_cascade_with_the_version(pg_models_engine: Engine, seed) -> None:
    version = seed.regulation()
    category = seed.category(version)
    seed.rule(version, category)
    with pg_models_engine.begin() as connection:
        connection.execute(text("DELETE FROM regulation_versions WHERE id = :i"), {"i": version})
        for table in ("drl_categories", "drl_rules"):
            assert connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0


def test_passages(pg_models_engine: Engine, seed, violation) -> None:
    version = seed.regulation()
    rule = seed.rule(version, seed.category(version))
    base = {"regulation_version_id": version, "rule_id": rule, "heading": "Điều 5"}
    with pg_models_engine.begin() as connection:
        connection.execute(insert(RegulationPassage).values(**base, text="x" * 1200))
        connection.execute(
            insert(RegulationPassage).values(**base, text="y", embedding=[0.1] * 768)
        )
    diag = violation(pg_models_engine, insert(RegulationPassage).values(**base, text="x" * 1201))
    assert diag.constraint_name == "ck_regulation_passages_text_max_1200"
    with pg_models_engine.begin() as connection:  # deleting the rule keeps the passage
        connection.execute(text("DELETE FROM drl_rules WHERE id = :i"), {"i": rule})
        rows = connection.execute(select(RegulationPassage.rule_id)).scalars().all()
        assert rows == [None, None]
        connection.execute(text("DELETE FROM regulation_versions WHERE id = :i"), {"i": version})
        assert (
            connection.execute(text("SELECT count(*) FROM regulation_passages")).scalar_one() == 0
        )
