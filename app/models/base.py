"""ORM models: Declarative base, UUID primary key and timestamp mixins.

Owner: M1 | Layer: L0 | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import re
import uuid
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, MetaData, Numeric, Text, Uuid, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# One naming convention for the whole schema (docs/02 §1): every PK, FK, unique, index and CHECK
# gets a deterministic name, so migrations, tests and `downgrade` can rely on it. The "ck" pattern
# needs a name on every CheckConstraint: `values_check` / `enum_check` always give one.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# ĐRL points are numeric(5,2) everywhere (docs/02 §1, IO-36).
POINTS = Numeric(5, 2)

# SQL text of the server defaults used by several tables. Wrap with `sqlalchemy.text(...)`.
EMPTY_JSONB_OBJECT = "'{}'::jsonb"
EMPTY_JSONB_ARRAY = "'[]'::jsonb"
EMPTY_TEXT_ARRAY = "'{}'::text[]"
EMPTY_UUID_ARRAY = "'{}'::uuid[]"

_VALUE_PATTERN = re.compile(r"^[a-z0-9_]+$")
_COLUMN_PATTERN = re.compile(r"^[a-z_][a-z0-9_]*$")


class Base(DeclarativeBase):
    """Declarative base of every table. `Base.metadata` is what Alembic compares against.

    `type_annotation_map` makes a bare `Mapped[str]` a Postgres `text`, `Mapped[datetime]` a
    `timestamptz` and `Mapped[uuid.UUID]` a native `uuid` (docs/02 §1).
    """

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {
        str: Text,
        datetime: DateTime(timezone=True),
        uuid.UUID: Uuid(),
    }


class UUIDPrimaryKeyMixin:
    """`id uuid primary key`, generated in Python (docs/02 §1: no server-side default)."""

    # sort_order puts the key before the model's own columns in CREATE TABLE.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4, sort_order=-1000)


class CreatedAtMixin:
    """`created_at timestamptz not null default now()` (database clock, docs/02 §1)."""

    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), sort_order=1000)


class TimestampMixin(CreatedAtMixin):
    """`created_at` plus `updated_at`, both `timestamptz not null default now()`.

    `updated_at` is refreshed by the ORM on UPDATE (`onupdate`); there is no database trigger,
    so a raw SQL UPDATE does not change it.
    """

    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), sort_order=1001
    )


def enum_values(enum: type[StrEnum]) -> tuple[str, ...]:
    """Return the values of a StrEnum in definition order.

    >>> from app.contracts.enums import RawStatus
    >>> enum_values(RawStatus)
    ('received', 'processing', 'done', 'failed')
    """
    return tuple(member.value for member in enum)


def in_list_sql(values: Iterable[str]) -> str:
    """Return the body of an SQL `IN (...)` list, e.g. `'a', 'b'`.

    Values must match `[a-z0-9_]+` and be unique, so no quoting or escaping is ever needed.

    >>> in_list_sql(["a", "b_1"])
    "'a', 'b_1'"
    """
    items = list(values)
    if not items:
        raise ValueError("an IN list needs at least one value")
    for value in items:
        if not _VALUE_PATTERN.fullmatch(value):
            raise ValueError(f"unsafe or invalid value for a CHECK list: {value!r}")
    if len(set(items)) != len(items):
        raise ValueError(f"duplicate values in a CHECK list: {items!r}")
    return ", ".join(f"'{value}'" for value in items)


def values_check(column: str, values: Iterable[str]) -> CheckConstraint:
    """Build a named `CHECK (column IN (...))` for a fixed set of literal values.

    The constraint is named `<column>_valid`; the naming convention turns it into
    `ck_<table>_<column>_valid`.

    >>> values_check("provider", ["google"]).sqltext.text
    "provider IN ('google')"
    """
    if not _COLUMN_PATTERN.fullmatch(column):
        raise ValueError(f"invalid column name: {column!r}")
    return CheckConstraint(f"{column} IN ({in_list_sql(values)})", name=f"{column}_valid")


def enum_check(column: str, enum: type[StrEnum], *, extra: Iterable[str] = ()) -> CheckConstraint:
    """Build the CHECK of a `text` column holding a StrEnum (docs/02 §1, IO-38).

    `extra` appends literal values that are not enum members (for example `all` in
    `activity_feedback.field`). Values are never retyped: they come from the enum.

    >>> from app.contracts.enums import TermScope
    >>> enum_check("term_scope", TermScope).sqltext.text
    "term_scope IN ('semester', 'school_year')"
    """
    return values_check(column, (*enum_values(enum), *extra))
