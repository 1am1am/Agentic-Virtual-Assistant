"""Source-link transaction contract using real PG statements and scripted results.

No SQL is executed here: ON CONFLICT shape is checked, not live PG concurrency,
FK enforcement, or M1 startup/canonicalization integration.
"""

from datetime import UTC, datetime, timedelta, timezone
from inspect import signature
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.catalog import service
from tests.unit.catalog import test_read_projection as fixtures

STAMP = datetime(2026, 11, 17, 3, tzinfo=UTC)


class SimulatedNotFound(Exception):
    pass


class Rows:
    def __init__(self, value):
        self.value = value

    def one_or_none(self):
        return self.value


class ScriptedWriteSession:
    """Only records statements; does not implement a fake database/upsert."""

    def __init__(self, parent_id, *, fail=None):
        self.parent_id = parent_id
        self.calls = []
        self.fail = fail

    def scalars(self, stmt):
        self.calls.append(("parent", stmt))
        if self.fail == "parent":
            raise DRIVER_ERROR
        return Rows(self.parent_id)

    def execute(self, stmt):
        self.calls.append(("write", stmt))
        if self.fail == "write":
            raise DRIVER_ERROR

    def commit(self):
        raise AssertionError("M6 must not commit")

    def rollback(self):
        raise AssertionError("M6 must not rollback")

    def flush(self):
        raise AssertionError("M6 must not explicitly flush")


DRIVER_ERROR = RuntimeError("simulated driver disconnect")


@pytest.fixture
def bound(monkeypatch):
    monkeypatch.setattr(service, "_read_runtime", None)
    monkeypatch.setattr(service, "_source_io", None)
    models = fixtures.orm_bundle.__wrapped__()
    service._bind_catalog_reads(
        models, not_found_error_factory=SimulatedNotFound, use_drl_filter_view=False
    )
    calls = []

    def canonicalize(url):
        calls.append(url)
        return "https://example.edu.vn/canonical"

    def clock():
        return STAMP

    service._bind_catalog_source_io(canonicalize_url=canonicalize, now_fn=clock)
    return models, calls, canonicalize, clock


def compiled(stmt):
    result = stmt.compile(dialect=postgresql.dialect())
    return str(result), result.params


def test_exact_public_source_signature(bound):
    assert "link_source" in service.__all__
    assert list(signature(service.link_source).parameters) == [
        "db",
        "activity_id",
        "raw_announcement_id",
        "url",
    ]
    assert signature(service.link_source).return_annotation == "None"
    assert not any(name.startswith("_") for name in service.__all__)


def test_binding_is_explicit_lazy_and_idempotent(bound):
    _, calls, canonicalize, clock = bound
    first = service._bind_catalog_source_io(canonicalize_url=canonicalize, now_fn=clock)
    assert service._bind_catalog_source_io(canonicalize_url=canonicalize, now_fn=clock) is first
    assert calls == []
    with pytest.raises(RuntimeError, match="bound differently"):
        service._bind_catalog_source_io(canonicalize_url=canonicalize, now_fn=lambda: STAMP)
    with pytest.raises(TypeError):
        service._bind_catalog_source_io(canonicalize_url=None, now_fn=clock)


def test_no_source_defaults_or_sql_when_unbound(bound, monkeypatch):
    monkeypatch.setattr(service, "_source_io", None)
    db = ScriptedWriteSession(uuid4())
    with pytest.raises(RuntimeError, match="M1 platform binding"):
        service.link_source(db, uuid4(), uuid4(), None)
    assert db.calls == []


def test_actual_native_pg_upsert_preserves_original_source_identity(bound):
    models, calls, _, _ = bound
    activity_id, raw_id = uuid4(), uuid4()
    db = ScriptedWriteSession(activity_id)
    assert service.link_source(db, activity_id, raw_id, "RAW URL") is None
    assert calls == ["RAW URL"]
    assert [name for name, _ in db.calls] == ["parent", "write"]
    parent, params = compiled(db.calls[0][1])
    assert parent.startswith("SELECT activities.id ")
    assert parent.endswith("FOR UPDATE")
    assert list(params.values()) == [activity_id]
    assert "status" not in parent  # internal reuse must allow pending, not public-read scope
    assert "created_by" not in parent
    assert "embedding" not in parent
    stmt = db.calls[1][1]
    sql, values = compiled(stmt)
    # ORM-enabled INSERT annotates/clones its table; compare actual target shape.
    assert stmt.table.name == models.ActivitySourceLink.__table__.name == "activity_source_links"
    assert set(stmt.table.columns.keys()) == set(models.ActivitySourceLink.__table__.columns.keys())
    assert "ON CONFLICT (activity_id, raw_announcement_id) DO UPDATE SET last_seen_at = " in sql
    update_clause = sql.split(" DO UPDATE SET ", 1)[1]
    assert "first_seen_at" not in update_clause
    assert "url" not in update_clause
    assert "id =" not in update_clause
    assert "activity_revisions" not in sql
    assert "raw_announcements" not in parent + sql
    assert values["activity_id"] == activity_id
    assert values["raw_announcement_id"] == raw_id
    assert values["url"] == "https://example.edu.vn/canonical"
    assert values["first_seen_at"] == STAMP
    assert values["last_seen_at"] == STAMP
    assert isinstance(values["id"], UUID)


def test_repeated_call_targets_same_unique_key_with_only_timestamp_update(bound):
    activity_id, raw_id = uuid4(), uuid4()
    db = ScriptedWriteSession(activity_id)
    service.link_source(db, activity_id, raw_id, "old URL")
    service.link_source(db, activity_id, raw_id, "new URL")
    writes = [stmt for kind, stmt in db.calls if kind == "write"]
    assert len(writes) == 2
    for stmt in writes:
        _, params = compiled(stmt)
        assert params["activity_id"] == activity_id
        assert params["raw_announcement_id"] == raw_id
        assert set(stmt._post_values_clause.update_values_to_set) == {"last_seen_at"}
    # This asserts PG statement semantics; no fake dictionary claims an executed upsert.


def test_none_url_does_not_call_canonicalizer(bound):
    _, calls, _, _ = bound
    activity_id = uuid4()
    db = ScriptedWriteSession(activity_id)
    service.link_source(db, activity_id, uuid4(), None)
    _, params = compiled(db.calls[1][1])
    assert params["url"] is None
    assert calls == []


@pytest.mark.parametrize("wrong_parent", [None, "other"])
def test_parent_not_found_or_mismatched_identity_has_no_write(bound, wrong_parent):
    activity_id = uuid4()
    db = ScriptedWriteSession(None if wrong_parent is None else uuid4())
    with pytest.raises(SimulatedNotFound):
        service.link_source(db, activity_id, uuid4(), None)
    assert len(db.calls) == 1


@pytest.mark.parametrize("field", ["activity_id", "raw_announcement_id", "url"])
def test_invalid_input_has_no_sql(bound, field):
    args = dict(activity_id=uuid4(), raw_announcement_id=uuid4(), url=None)
    args[field] = object()
    db = ScriptedWriteSession(args["activity_id"])
    with pytest.raises((TypeError, ValueError, AttributeError)):
        service.link_source(db, **args)
    assert db.calls == []


@pytest.mark.parametrize("value", [None, False, "", 42])
def test_bad_canonicalizer_output_has_no_sql(bound, monkeypatch, value):
    monkeypatch.setattr(
        service, "_source_io", service._CatalogSourceIO(lambda _: value, lambda: STAMP)
    )
    db = ScriptedWriteSession(uuid4())
    with pytest.raises(TypeError, match="canonicalize_url"):
        service.link_source(db, uuid4(), uuid4(), "raw")
    assert db.calls == []


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        "now",
        datetime(2026, 11, 17),
        datetime(2026, 11, 17, tzinfo=timezone(timedelta(hours=7))),
    ],
)
def test_bad_clock_output_has_no_sql(bound, monkeypatch, value):
    monkeypatch.setattr(service, "_source_io", service._CatalogSourceIO(lambda x: x, lambda: value))
    db = ScriptedWriteSession(uuid4())
    with pytest.raises((TypeError, ValueError)):
        service.link_source(db, uuid4(), uuid4(), None)
    assert db.calls == []


@pytest.mark.parametrize("callback", ["clock", "url"])
def test_callback_error_is_unchanged_and_no_sql(bound, monkeypatch, callback):
    def fail(*args):
        raise DRIVER_ERROR

    monkeypatch.setattr(
        service,
        "_source_io",
        service._CatalogSourceIO(
            fail if callback == "url" else lambda x: x,
            fail if callback == "clock" else lambda: STAMP,
        ),
    )
    db = ScriptedWriteSession(uuid4())
    with pytest.raises(RuntimeError) as caught:
        service.link_source(db, uuid4(), uuid4(), "raw")
    assert caught.value is DRIVER_ERROR
    assert db.calls == []


@pytest.mark.parametrize("stage", ["parent", "write"])
def test_driver_errors_propagate_without_transaction_ownership(bound, stage):
    activity_id = uuid4()
    db = ScriptedWriteSession(activity_id, fail=stage)
    with pytest.raises(RuntimeError) as caught:
        service.link_source(db, activity_id, uuid4(), None)
    assert caught.value is DRIVER_ERROR
    assert len(db.calls) == (1 if stage == "parent" else 2)
