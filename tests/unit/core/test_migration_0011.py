"""Revision 0011 (change emails) adds exactly what the models declare. No database needed."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from app.models.notifications import Notification
from app.models.platform import User

PATH = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "0011_change_email.py"
ADDED = {
    "users": ["email_change_notices"],
    "notifications": ["email_attempts", "email_next_at", "email_sent_at", "email_done_at"],
}
MODELS = {"users": User, "notifications": Notification}
PG = postgresql.dialect()


@pytest.fixture
def migration(monkeypatch: pytest.MonkeyPatch):
    """The revision module with Alembic's ``op`` replaced by a recorder."""
    spec = importlib.util.spec_from_file_location("migration_0011", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "op", MagicMock())
    return module


def test_it_follows_0010(migration) -> None:
    assert (migration.revision, migration.down_revision) == ("0011", "0010")


def test_upgrade_adds_the_columns_of_the_models(migration) -> None:
    migration.upgrade()
    added: dict[str, list[str]] = {}
    for call in migration.op.add_column.call_args_list:
        table, column = call.args
        added.setdefault(table, []).append(column.name)
        model = MODELS[table].__table__.c[column.name]
        assert column.type.compile(dialect=PG) == model.type.compile(dialect=PG)
        assert column.nullable == model.nullable
        default = column.server_default
        model_default = model.server_default
        assert (default is None) == (model_default is None)
        if default is not None:
            assert default.arg.text == model_default.arg.text
    assert added == ADDED


def test_upgrade_creates_the_index_of_the_model(migration) -> None:
    migration.upgrade()
    name, table, columns = migration.op.create_index.call_args.args
    where = migration.op.create_index.call_args.kwargs["postgresql_where"].text
    index = next(i for i in Notification.__table__.indexes if i.name == name)
    assert table == "notifications"
    assert columns == [c.name for c in index.columns]
    assert where == index.dialect_options["postgresql"]["where"].text


def test_downgrade_drops_everything_it_added(migration) -> None:
    migration.downgrade()
    dropped: dict[str, set[str]] = {}
    for call in migration.op.drop_column.call_args_list:
        table, column = call.args
        dropped.setdefault(table, set()).add(column)
    assert dropped == {table: set(columns) for table, columns in ADDED.items()}
    migration.op.drop_index.assert_called_once_with(
        "ix_notifications_email_pending", table_name="notifications"
    )
