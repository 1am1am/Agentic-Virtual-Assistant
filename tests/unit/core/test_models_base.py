"""app/models/base.py: naming convention, mixins, CHECK helpers and the model-file rules.

No database needed: tables are compiled with the PostgreSQL dialect only.
"""

import ast
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import Column, ForeignKey, MetaData, Table, Text, UniqueConstraint, Uuid
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import CreateTable

from app.contracts.enums import ActivityField, ActivityStatus, RawStatus
from app.models import Base
from app.models.base import (
    NAMING_CONVENTION,
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_check,
    enum_values,
    in_list_sql,
    values_check,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
MODELS_DIR = REPO_ROOT / "app" / "models"
PG = postgresql.dialect()


def _ddl(table: Table) -> str:
    return str(CreateTable(table).compile(dialect=PG))


class _ScratchBase(DeclarativeBase):
    """Same settings as Base, but its own MetaData so the real schema is not polluted."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = Base.type_annotation_map


# --- naming convention ---------------------------------------------------------------------


def test_base_uses_the_shared_naming_convention() -> None:
    assert Base.metadata.naming_convention == NAMING_CONVENTION
    assert set(NAMING_CONVENTION) == {"ix", "uq", "ck", "fk", "pk"}


def test_convention_names_pk_fk_unique_index_and_check() -> None:
    md = MetaData(naming_convention=NAMING_CONVENTION)
    Table("parents", md, Column("id", Uuid(), primary_key=True))
    child = Table(
        "children",
        md,
        Column("id", Uuid(), primary_key=True),
        Column("parent_id", Uuid(), ForeignKey("parents.id"), index=True),
        Column("a", Text),
        Column("b", Text),
        Column("status", Text),
        enum_check("status", RawStatus),
    )
    child.append_constraint(UniqueConstraint("a", "b"))
    ddl = _ddl(child)
    assert "CONSTRAINT pk_children PRIMARY KEY (id)" in ddl
    assert "CONSTRAINT fk_children_parent_id_parents FOREIGN KEY(parent_id)" in ddl
    assert "CONSTRAINT uq_children_a_b UNIQUE (a, b)" in ddl
    assert "CONSTRAINT ck_children_status_valid CHECK" in ddl
    assert [index.name for index in child.indexes] == ["ix_children_parent_id"]


def test_overlong_generated_names_are_truncated_deterministically() -> None:
    """The longest FK of docs/02 (activity_revisions.source_raw_announcement_id) is 66 chars."""
    md = MetaData(naming_convention=NAMING_CONVENTION)
    Table("raw_announcements", md, Column("id", Uuid(), primary_key=True))
    revisions = Table(
        "activity_revisions",
        md,
        Column("id", Uuid(), primary_key=True),
        Column("source_raw_announcement_id", Uuid(), ForeignKey("raw_announcements.id")),
    )
    first, second = _ddl(revisions), _ddl(revisions)
    assert first == second
    name = first.split("CONSTRAINT ")[2].split(" FOREIGN KEY")[0]
    assert name.startswith("fk_activity_revisions_")
    assert len(name) <= PG.max_identifier_length == 63


# --- mixins --------------------------------------------------------------------------------


class _Thing(UUIDPrimaryKeyMixin, TimestampMixin, _ScratchBase):
    __tablename__ = "things"
    name: Mapped[str] = mapped_column()


class _Event(UUIDPrimaryKeyMixin, CreatedAtMixin, _ScratchBase):
    __tablename__ = "events"
    kind: Mapped[str | None] = mapped_column()


def test_mixin_columns_have_the_documented_types_and_order() -> None:
    table = _Thing.__table__
    assert [column.name for column in table.columns] == [
        "id",
        "name",
        "created_at",
        "updated_at",
    ]
    ddl = _ddl(table)
    assert "id UUID NOT NULL" in ddl
    assert "name TEXT NOT NULL" in ddl
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "CONSTRAINT pk_things PRIMARY KEY (id)" in ddl


def test_created_at_mixin_has_no_updated_at() -> None:
    assert [column.name for column in _Event.__table__.columns] == [
        "id",
        "kind",
        "created_at",
    ]
    assert "kind TEXT" in _ddl(_Event.__table__)
    assert "kind TEXT NOT NULL" not in _ddl(_Event.__table__)


def test_primary_key_is_generated_in_python_and_updated_at_has_onupdate() -> None:
    table = _Thing.__table__
    assert table.c.id.server_default is None
    generated = table.c.id.default.arg(None)  # SQLAlchemy wraps the callable: it takes a context
    assert isinstance(generated, uuid.UUID)
    assert table.c.updated_at.onupdate is not None
    assert table.c.created_at.onupdate is None


def test_datetime_and_uuid_annotations_map_to_timestamptz_and_native_uuid() -> None:
    table = _Thing.__table__
    assert table.c.created_at.type.timezone is True
    assert isinstance(table.c.id.type, Uuid)
    assert not table.c.created_at.nullable and not table.c.id.nullable


# --- CHECK helpers -------------------------------------------------------------------------


def test_enum_values_keep_definition_order() -> None:
    assert enum_values(RawStatus) == ("received", "processing", "done", "failed")
    assert enum_values(ActivityStatus)[0] == "draft"


def test_enum_check_text_and_name() -> None:
    check = enum_check("status", ActivityStatus)
    assert check.name == "status_valid"
    assert check.sqltext.text == (
        "status IN ('draft', 'pending_confirmation', 'pending_review', 'published', 'rejected', 'cancelled')"
    )


def test_enum_check_extra_literals_are_appended() -> None:
    check = enum_check("field", ActivityField, extra=("all",))
    assert check.sqltext.text.endswith(", 'status', 'all')")
    assert "'attendance_requirement'" in check.sqltext.text


def test_enum_check_covers_every_member() -> None:
    for enum in (RawStatus, ActivityStatus, ActivityField):
        text = enum_check("c", enum).sqltext.text
        assert all(f"'{value}'" in text for value in enum_values(enum))


def test_values_check_for_a_literal_set() -> None:
    assert values_check("provider", ["google"]).sqltext.text == "provider IN ('google')"


def test_enum_check_builds_a_new_object_each_time() -> None:
    assert enum_check("status", RawStatus) is not enum_check("status", RawStatus)


@pytest.mark.parametrize("bad", ["it's", "UPPER", "a b", "a;drop", "", "é", "a-b"])
def test_in_list_rejects_unsafe_values(bad: str) -> None:
    with pytest.raises(ValueError, match="unsafe or invalid"):
        in_list_sql([bad])


def test_in_list_rejects_empty_and_duplicates() -> None:
    with pytest.raises(ValueError, match="at least one"):
        in_list_sql([])
    with pytest.raises(ValueError, match="duplicate"):
        in_list_sql(["a", "a"])
    with pytest.raises(ValueError, match="duplicate"):
        enum_check("status", RawStatus, extra=("done",))


@pytest.mark.parametrize("bad", ["Status", "1col", "a b", "a;b", "", "a-b"])
def test_values_check_rejects_bad_column_names(bad: str) -> None:
    with pytest.raises(ValueError, match="invalid column name"):
        values_check(bad, ["a"])


# --- rules for every file in app/models ----------------------------------------------------

_MODEL_FILES = sorted(MODELS_DIR.glob("*.py"))
_ALLOWED_ROOTS = set(sys.stdlib_module_names) | {"sqlalchemy", "pgvector"}


def _imports(path: Path) -> list[ast.stmt]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [node for node in ast.walk(tree) if isinstance(node, ast.Import | ast.ImportFrom)]


def test_model_files_were_found() -> None:
    assert len(_MODEL_FILES) == 15  # 14 modules + __init__.py


@pytest.mark.parametrize("path", _MODEL_FILES, ids=lambda p: p.name)
def test_model_files_have_no_future_annotations_and_no_relative_imports(
    path: Path,
) -> None:
    for node in _imports(path):
        if isinstance(node, ast.ImportFrom):
            assert node.module != "__future__", f"{path.name}: no `from __future__` in models"
            assert node.level == 0, f"{path.name}: use absolute imports"


@pytest.mark.parametrize("path", _MODEL_FILES, ids=lambda p: p.name)
def test_model_files_import_only_allowed_modules(path: Path) -> None:
    """IO-02: stdlib, SQLAlchemy, pgvector, app.models.* and app.contracts.enums only."""
    for node in _imports(path):
        names = (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
        )
        for name in names:
            root = name.split(".")[0]
            ok = (
                root in _ALLOWED_ROOTS
                or name == "app.models"
                or name.startswith("app.models.")
                or name == "app.contracts.enums"
            )
            assert ok, f"{path.name} imports {name!r}"
