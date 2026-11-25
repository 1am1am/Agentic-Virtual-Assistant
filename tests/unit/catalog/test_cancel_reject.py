"""Unit tests for set_cancelled and reject_activity orchestration.

Covers exact signatures, fail-closed bindings, validation before SQL, FOR UPDATE
queries, status/creator/actorNone privacy matrix, cancellation revisions/events,
all 3 reject reasons, and error propagation with transactional cleanliness.
"""

from datetime import UTC, datetime
from inspect import signature
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
import yaml
from sqlalchemy.dialects import postgresql

from app.contracts.activity import FieldChange, RevisionDTO
from app.contracts.enums import (
    ActivityField,
    RejectReason,
    RevisionReason,
    ValueSource,
)
from app.contracts.events import ActivityCancelled, ActivityChanged
from app.modules.catalog import service
from tests.unit.catalog import test_read_projection as fixtures

NOW = datetime(2026, 11, 27, 4, tzinfo=UTC)
ACTOR = uuid4()
OTHER_ACTOR = uuid4()
RAW_ID = uuid4()
DRIVER_ERROR = RuntimeError("simulated database driver error")


class SimulatedValidation(Exception):
    def __init__(self, message_vi, details):
        self.message_vi = message_vi
        self.details = details


class SimulatedNotFound(Exception):
    code = "NOT_FOUND"


class SimulatedInvalidState(Exception):
    code = "INVALID_STATE"


class Rows:
    def __init__(self, rows):
        self.rows = list(rows)

    def all(self):
        return list(self.rows)

    def one_or_none(self):
        assert len(self.rows) <= 1
        return self.rows[0] if self.rows else None


class CancelRejectSession:
    """Record actual query statements and staged ORM writes, never execute SQL."""

    def __init__(self, parent=None, *, error_at=None):
        self.results = [[parent] if parent is not None else []]
        self.calls = []
        self.added = []
        self.deleted = []
        self.error_at = error_at

    def scalars(self, stmt):
        self.calls.append(stmt)
        stmt.compile(dialect=postgresql.dialect())
        if len(self.calls) == self.error_at:
            raise DRIVER_ERROR
        return Rows(self.results.pop(0))

    def add(self, row):
        self.added.append(row)

    def delete(self, row):
        self.deleted.append(row)

    def commit(self):
        raise AssertionError("caller owns commit")

    def rollback(self):
        raise AssertionError("caller owns rollback")

    def flush(self):
        raise AssertionError("no explicit flush")


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(service, "_read_runtime", None)
    monkeypatch.setattr(service, "_mutation_io", None)
    models = fixtures.orm_bundle.__wrapped__()
    service._bind_catalog_reads(
        models, not_found_error_factory=SimulatedNotFound, use_drl_filter_view=False
    )
    labels = yaml.safe_load(
        (Path(__file__).resolve().parents[3] / "data/vocab/activity_fields.yaml").read_text(
            encoding="utf-8"
        )
    )
    clock = Mock(return_value=NOW)
    publisher = Mock()
    io = service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=labels,
        invalid_state_error_factory=SimulatedInvalidState,
    )
    return models, clock, publisher, io


def make_activity(env, **changes):
    return fixtures._make_valid_orm_activity(env[0], **changes)


# -----------------------------------------------------------------------------
# 1. Signatures and exports
# -----------------------------------------------------------------------------


def test_set_cancelled_exact_public_signature():
    sig = signature(service.set_cancelled)
    assert list(sig.parameters) == [
        "db",
        "actor_user_id",
        "activity_id",
        "source_raw_announcement_id",
    ]
    assert "set_cancelled" in service.__all__


def test_reject_activity_exact_public_signature():
    sig = signature(service.reject_activity)
    assert list(sig.parameters) == [
        "db",
        "actor_user_id",
        "activity_id",
        "reason",
    ]
    assert "reject_activity" in service.__all__


# -----------------------------------------------------------------------------
# 2. Dependency binding fails closed before SQL
# -----------------------------------------------------------------------------


def test_set_cancelled_fails_closed_when_read_runtime_unbound(monkeypatch):
    monkeypatch.setattr(service, "_read_runtime", None)
    db = CancelRejectSession()
    with pytest.raises(RuntimeError, match="Catalog read runtime is not configured"):
        service.set_cancelled(db, ACTOR, uuid4(), None)
    assert db.calls == []


def test_set_cancelled_fails_closed_when_mutation_io_unbound(env, monkeypatch):
    monkeypatch.setattr(service, "_mutation_io", None)
    db = CancelRejectSession()
    with pytest.raises(RuntimeError, match="Catalog mutation IO is not configured"):
        service.set_cancelled(db, ACTOR, uuid4(), None)
    assert db.calls == []


def test_set_cancelled_fails_closed_when_invalid_state_factory_missing(env, monkeypatch):
    models, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=io.field_labels,
        invalid_state_error_factory=None,
    )
    db = CancelRejectSession()
    with pytest.raises(RuntimeError, match="Catalog mutation IO is not configured"):
        service.set_cancelled(db, ACTOR, uuid4(), None)
    assert db.calls == []


def test_reject_activity_fails_closed_when_read_runtime_unbound(monkeypatch):
    monkeypatch.setattr(service, "_read_runtime", None)
    db = CancelRejectSession()
    with pytest.raises(RuntimeError, match="Catalog read runtime is not configured"):
        service.reject_activity(db, ACTOR, uuid4(), RejectReason.NOT_ACTIVITY)
    assert db.calls == []


def test_reject_activity_fails_closed_when_mutation_io_unbound(env, monkeypatch):
    monkeypatch.setattr(service, "_mutation_io", None)
    db = CancelRejectSession()
    with pytest.raises(RuntimeError, match="Catalog mutation IO is not configured"):
        service.reject_activity(db, ACTOR, uuid4(), RejectReason.NOT_ACTIVITY)
    assert db.calls == []


def test_reject_activity_fails_closed_when_invalid_state_factory_missing(env, monkeypatch):
    models, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=io.field_labels,
        invalid_state_error_factory=None,
    )
    db = CancelRejectSession()
    with pytest.raises(RuntimeError, match="Catalog mutation IO is not configured"):
        service.reject_activity(db, ACTOR, uuid4(), RejectReason.NOT_ACTIVITY)
    assert db.calls == []


# -----------------------------------------------------------------------------
# 3. Input validation before SQL
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("bad_id", [None, "not-a-uuid", 12345, object()])
def test_set_cancelled_validates_activity_id_before_sql(env, bad_id):
    db = CancelRejectSession()
    with pytest.raises(SimulatedValidation):
        service.set_cancelled(db, ACTOR, bad_id, None)
    assert db.calls == []


@pytest.mark.parametrize("bad_actor", ["not-a-uuid", 12345, object()])
def test_set_cancelled_validates_actor_id_before_sql(env, bad_actor):
    db = CancelRejectSession()
    with pytest.raises(SimulatedValidation):
        service.set_cancelled(db, bad_actor, uuid4(), None)
    assert db.calls == []


@pytest.mark.parametrize("bad_raw", ["not-a-uuid", 12345, object()])
def test_set_cancelled_validates_source_raw_id_before_sql(env, bad_raw):
    db = CancelRejectSession()
    with pytest.raises(SimulatedValidation):
        service.set_cancelled(db, ACTOR, uuid4(), bad_raw)
    assert db.calls == []


@pytest.mark.parametrize("bad_id", [None, "not-a-uuid", 12345, object()])
def test_reject_activity_validates_activity_id_before_sql(env, bad_id):
    db = CancelRejectSession()
    with pytest.raises(SimulatedValidation):
        service.reject_activity(db, ACTOR, bad_id, RejectReason.NOT_ACTIVITY)
    assert db.calls == []


@pytest.mark.parametrize("bad_actor", ["not-a-uuid", 12345, object()])
def test_reject_activity_validates_actor_id_before_sql(env, bad_actor):
    db = CancelRejectSession()
    with pytest.raises(SimulatedValidation):
        service.reject_activity(db, bad_actor, uuid4(), RejectReason.NOT_ACTIVITY)
    assert db.calls == []


@pytest.mark.parametrize(
    "bad_reason", [None, "invalid_reason", 12345, "cancelled", "published", object()]
)
def test_reject_activity_validates_reason_before_sql(env, bad_reason):
    db = CancelRejectSession()
    with pytest.raises(SimulatedValidation):
        service.reject_activity(db, ACTOR, uuid4(), bad_reason)
    assert db.calls == []


def test_invalid_programmer_error_factory_outputs_type_error(env, monkeypatch):
    models, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=lambda msg, details: "not an exception",
        field_labels=io.field_labels,
        invalid_state_error_factory=SimulatedInvalidState,
    )
    db = CancelRejectSession()
    with pytest.raises(TypeError, match="validation_error_factory must return an exception"):
        service.set_cancelled(db, ACTOR, "bad-id", None)
    with pytest.raises(TypeError, match="validation_error_factory must return an exception"):
        service.reject_activity(db, ACTOR, "bad-id", RejectReason.NOT_ACTIVITY)


def test_invalid_programmer_invalid_state_factory_outputs_type_error(env, monkeypatch):
    models, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=io.field_labels,
        invalid_state_error_factory=lambda: "not an exception",
    )
    row = make_activity(env, status="cancelled")
    db = CancelRejectSession(row)
    with pytest.raises(TypeError, match="invalid_state_error_factory must return an exception"):
        service.set_cancelled(db, ACTOR, row.id, None)

    pending_row = make_activity(env, status="published", created_by=ACTOR)
    db2 = CancelRejectSession(pending_row)
    with pytest.raises(TypeError, match="invalid_state_error_factory must return an exception"):
        service.reject_activity(db2, ACTOR, pending_row.id, RejectReason.NOT_ACTIVITY)


# -----------------------------------------------------------------------------
# 4. SQL compilation, bounds, FOR UPDATE, populate_existing
# -----------------------------------------------------------------------------


def test_set_cancelled_compiles_for_update_with_populate_existing(env):
    row = make_activity(env, status="published")
    db = CancelRejectSession(row)
    service.set_cancelled(db, ACTOR, row.id, RAW_ID)
    assert len(db.calls) == 1
    stmt = db.calls[0]
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "FOR UPDATE" in sql
    assert "WHERE activities.id = " in sql
    assert stmt._execution_options.get("populate_existing") is True
    assert compiled.params["id_1"] == row.id


def test_reject_activity_compiles_for_update_with_populate_existing(env):
    row = make_activity(env, status="pending_confirmation", created_by=ACTOR)
    db = CancelRejectSession(row)
    service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    assert len(db.calls) == 1
    stmt = db.calls[0]
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "FOR UPDATE" in sql
    assert "WHERE activities.id = %(id_1)s::UUID" in sql
    assert stmt._execution_options.get("populate_existing") is True
    assert compiled.params["id_1"] == row.id


# -----------------------------------------------------------------------------
# 5. Missing / private / bad state & Privacy Matrix
# -----------------------------------------------------------------------------


def test_set_cancelled_missing_activity_raises_not_found(env):
    db = CancelRejectSession(None)
    with pytest.raises(SimulatedNotFound):
        service.set_cancelled(db, ACTOR, uuid4(), None)
    assert env[1].call_count == 0
    assert env[2].call_count == 0
    assert db.added == []


@pytest.mark.parametrize("status", ["draft", "rejected"])
def test_set_cancelled_draft_or_rejected_raises_not_found(env, status):
    row = make_activity(env, status=status)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedNotFound):
        service.set_cancelled(db, ACTOR, row.id, None)
    assert env[1].call_count == 0
    assert env[2].call_count == 0
    assert db.added == []


def test_set_cancelled_other_user_pending_raises_not_found(env):
    row = make_activity(env, status="pending_confirmation", created_by=OTHER_ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedNotFound):
        service.set_cancelled(db, ACTOR, row.id, None)
    assert env[1].call_count == 0
    assert env[2].call_count == 0
    assert db.added == []


def test_set_cancelled_anonymous_actor_on_pending_raises_not_found(env):
    row = make_activity(env, status="pending_confirmation", created_by=ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedNotFound):
        service.set_cancelled(db, None, row.id, None)
    assert env[1].call_count == 0
    assert env[2].call_count == 0
    assert db.added == []


def test_set_cancelled_own_pending_raises_invalid_state_before_clock(env):
    row = make_activity(env, status="pending_confirmation", created_by=ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedInvalidState):
        service.set_cancelled(db, ACTOR, row.id, None)
    # Clock NOT called, no writes, no events
    assert env[1].call_count == 0
    assert env[2].call_count == 0
    assert db.added == []


def test_set_cancelled_already_cancelled_raises_invalid_state_no_duplicate(env):
    row = make_activity(env, status="cancelled")
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedInvalidState):
        service.set_cancelled(db, ACTOR, row.id, None)
    # Clock NOT called, no writes, no events
    assert env[1].call_count == 0
    assert env[2].call_count == 0
    assert db.added == []


# Reject privacy matrix:
def test_reject_activity_missing_raises_not_found(env):
    db = CancelRejectSession(None)
    with pytest.raises(SimulatedNotFound):
        service.reject_activity(db, ACTOR, uuid4(), RejectReason.NOT_ACTIVITY)
    assert env[1].call_count == 0
    assert db.added == []


def test_reject_activity_other_user_pending_raises_not_found(env):
    row = make_activity(env, status="pending_confirmation", created_by=OTHER_ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedNotFound):
        service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    assert row.status == "pending_confirmation"
    assert env[1].call_count == 0


def test_reject_activity_own_published_raises_invalid_state(env):
    row = make_activity(env, status="published", created_by=ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedInvalidState):
        service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    assert row.status == "published"
    assert env[1].call_count == 0


def test_reject_activity_own_cancelled_raises_invalid_state(env):
    row = make_activity(env, status="cancelled", created_by=ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedInvalidState):
        service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    assert row.status == "cancelled"
    assert env[1].call_count == 0


def test_reject_activity_own_rejected_raises_invalid_state(env):
    row = make_activity(env, status="rejected", created_by=ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedInvalidState):
        service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    assert row.status == "rejected"
    assert env[1].call_count == 0


def test_reject_activity_other_published_raises_not_found(env):
    row = make_activity(env, status="published", created_by=OTHER_ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedNotFound):
        service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    assert row.status == "published"
    assert env[1].call_count == 0


def test_reject_activity_anonymous_actor_on_published_raises_invalid_state(env):
    row = make_activity(env, status="published", created_by=ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedInvalidState):
        service.reject_activity(db, None, row.id, RejectReason.EXPIRED)
    assert row.status == "published"
    assert env[1].call_count == 0


def test_reject_activity_anonymous_actor_on_cancelled_raises_invalid_state(env):
    row = make_activity(env, status="cancelled", created_by=ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedInvalidState):
        service.reject_activity(db, None, row.id, RejectReason.EXPIRED)
    assert row.status == "cancelled"
    assert env[1].call_count == 0


def test_reject_activity_known_actor_on_anonymous_pending_raises_not_found(env):
    # Pending activity with NULL created_by
    row = make_activity(env, status="pending_confirmation", created_by=None)
    db = CancelRejectSession(row)
    with pytest.raises(SimulatedNotFound):
        service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    assert row.status == "pending_confirmation"
    assert env[1].call_count == 0


def test_reject_activity_anonymous_system_on_anonymous_pending_succeeds(env):
    # Pending activity with NULL created_by rejected by anonymous system
    row = make_activity(env, status="pending_confirmation", created_by=None)
    db = CancelRejectSession(row)
    service.reject_activity(db, None, row.id, RejectReason.EXPIRED)
    assert row.status == "rejected"
    assert row.reject_reason == "expired"
    assert row.updated_at == NOW
    assert env[1].call_count == 1


# -----------------------------------------------------------------------------
# 6. Cancellation: successful transition, revisions, events, summary
# -----------------------------------------------------------------------------


def test_set_cancelled_success_user_actor(env):
    row = make_activity(env, status="published")
    old_title = row.title
    db = CancelRejectSession(row)
    result = service.set_cancelled(db, ACTOR, row.id, RAW_ID)

    # Return type & independence
    assert isinstance(result, RevisionDTO)
    assert result.reason == RevisionReason.CANCELLATION
    assert result.value_source == ValueSource.USER
    assert result.is_significant is True
    assert result.drl_relevant is False
    assert result.created_at == NOW
    assert len(result.changes) == 1
    change = result.changes[0]
    assert isinstance(change, FieldChange)
    assert change == FieldChange(field=ActivityField.STATUS, old="published", new="cancelled")
    assert change.field == ActivityField.STATUS
    assert change.old == "published"
    assert change.new == "cancelled"
    assert result.change_summary == "Cập nhật: Trạng thái đổi từ Đã công bố sang Đã hủy."

    # ORM parent state
    assert row.status == "cancelled"
    assert row.updated_at == NOW
    assert row.field_sources["status"] == "user"
    assert row.title == old_title

    # ORM revision added
    assert len(db.added) == 1
    rev_orm = db.added[0]
    assert rev_orm.activity_id == row.id
    assert rev_orm.reason == "cancellation"
    assert rev_orm.value_source == "user"
    assert rev_orm.changed_by == ACTOR
    assert rev_orm.source_raw_announcement_id == RAW_ID
    assert rev_orm.created_at == NOW
    assert rev_orm.is_significant is True
    assert rev_orm.drl_relevant is False
    assert rev_orm.change_summary == "Cập nhật: Trạng thái đổi từ Đã công bố sang Đã hủy."
    assert rev_orm.changes == [{"field": "status", "old": "published", "new": "cancelled"}]

    # Exactly ActivityCancelled emitted, NOT ActivityChanged
    publisher = env[2]
    assert publisher.call_count == 1
    published_session, published_event = publisher.call_args[0]
    assert published_session is db
    assert isinstance(published_event, ActivityCancelled)
    assert not isinstance(published_event, ActivityChanged)
    assert published_event.activity_id == row.id
    assert published_event.revision_id == result.id
    assert published_event.actor_user_id == ACTOR
    assert published_event.occurred_at is None


def test_set_cancelled_success_anonymous_actor(env):
    row = make_activity(env, status="published")
    db = CancelRejectSession(row)
    result = service.set_cancelled(db, None, row.id, None)

    assert result.value_source == ValueSource.AI
    assert row.status == "cancelled"
    assert row.field_sources["status"] == "ai"

    rev_orm = db.added[0]
    assert rev_orm.value_source == "ai"
    assert rev_orm.changed_by is None
    assert rev_orm.source_raw_announcement_id is None

    publisher = env[2]
    assert publisher.call_count == 1
    _, event = publisher.call_args[0]
    assert isinstance(event, ActivityCancelled)
    assert event.actor_user_id is None


def test_set_cancelled_p1_summary_callback_success(env, monkeypatch):
    models, clock, publisher, old_io = env
    p1_summary = "Thông báo: Hoạt động đã chính thức bị hủy bỏ."
    received_displays = []

    def custom_summary(changes):
        received_displays.extend(changes)
        return p1_summary

    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=old_io.field_labels,
        invalid_state_error_factory=SimulatedInvalidState,
        change_summary_fn=custom_summary,
    )

    row = make_activity(env, status="published")
    db = CancelRejectSession(row)
    result = service.set_cancelled(db, ACTOR, row.id, None)

    assert result.change_summary == p1_summary
    assert db.added[0].change_summary == p1_summary
    assert len(received_displays) == 1
    assert received_displays[0].field == ActivityField.STATUS
    assert received_displays[0].old == "Đã công bố"
    assert received_displays[0].new == "Đã hủy"


def test_set_cancelled_p1_summary_callback_none_falls_back_to_p0(env, monkeypatch):
    models, clock, publisher, old_io = env

    def custom_summary(changes):
        return None

    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=old_io.field_labels,
        invalid_state_error_factory=SimulatedInvalidState,
        change_summary_fn=custom_summary,
    )

    row = make_activity(env, status="published")
    db = CancelRejectSession(row)
    result = service.set_cancelled(db, ACTOR, row.id, None)

    assert result.change_summary == "Cập nhật: Trạng thái đổi từ Đã công bố sang Đã hủy."


def test_set_cancelled_p1_summary_callback_nonstring_raises_type_error(env, monkeypatch):
    models, clock, publisher, old_io = env

    def custom_summary(changes):
        return 12345

    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=old_io.field_labels,
        invalid_state_error_factory=SimulatedInvalidState,
        change_summary_fn=custom_summary,
    )

    row = make_activity(env, status="published")
    db = CancelRejectSession(row)
    with pytest.raises(TypeError, match="change_summary_fn must return str or None"):
        service.set_cancelled(db, ACTOR, row.id, None)

    assert row.status == "published"
    assert db.added == []
    assert publisher.call_count == 0


def test_set_cancelled_loads_no_children_or_urls(env):
    row = make_activity(env, status="published")
    db = CancelRejectSession(row)
    service.set_cancelled(db, ACTOR, row.id, None)
    # Exactly one statement was executed: the parent activity query FOR UPDATE
    assert len(db.calls) == 1


# -----------------------------------------------------------------------------
# 7. Reject activity: all 3 reasons, metadata preservation, no events/history
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [RejectReason.NOT_ACTIVITY, RejectReason.EXPIRED, RejectReason.MERGED],
)
def test_reject_activity_success_all_reasons(env, reason):
    row = make_activity(
        env,
        status="pending_confirmation",
        created_by=ACTOR,
        title="Tiêu đề ban đầu",
        summary="Mô tả ban đầu",
        field_sources={"title": "ai", "summary": "ai"},
        confirmed_by=None,
        confirmed_at=None,
    )
    db = CancelRejectSession(row)
    service.reject_activity(db, ACTOR, row.id, reason)

    # Status & reject_reason updated
    assert row.status == "rejected"
    assert row.reject_reason == reason.value
    assert row.updated_at == NOW

    # Existing content, provenance, confirmed metadata preserved
    assert row.title == "Tiêu đề ban đầu"
    assert row.summary == "Mô tả ban đầu"
    assert row.field_sources == {"title": "ai", "summary": "ai"}
    assert row.confirmed_by is None
    assert row.confirmed_at is None

    # NO revisions created
    assert db.added == []

    # NO events emitted
    assert env[2].call_count == 0


def test_reject_activity_trusted_anonymous_system_expiration(env):
    row = make_activity(env, status="pending_confirmation", created_by=ACTOR)
    db = CancelRejectSession(row)
    service.reject_activity(db, None, row.id, RejectReason.EXPIRED)

    assert row.status == "rejected"
    assert row.reject_reason == "expired"
    assert row.updated_at == NOW
    assert db.added == []
    assert env[2].call_count == 0


# -----------------------------------------------------------------------------
# 8. Error propagation and transactional cleanliness
# -----------------------------------------------------------------------------


def test_set_cancelled_propagates_db_error(env):
    row = make_activity(env, status="published")
    db = CancelRejectSession(row, error_at=1)
    with pytest.raises(RuntimeError, match="simulated database driver error"):
        service.set_cancelled(db, ACTOR, row.id, None)
    assert env[1].call_count == 0
    assert env[2].call_count == 0
    assert db.added == []


def test_reject_activity_propagates_db_error(env):
    row = make_activity(env, status="pending_confirmation", created_by=ACTOR)
    db = CancelRejectSession(row, error_at=1)
    with pytest.raises(RuntimeError, match="simulated database driver error"):
        service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    assert env[1].call_count == 0
    assert env[2].call_count == 0
    assert db.added == []


def test_set_cancelled_propagates_clock_error(env):
    models, clock, publisher, io = env
    clock.return_value = "invalid datetime"
    row = make_activity(env, status="published")
    db = CancelRejectSession(row)
    with pytest.raises(TypeError, match="now_fn must return a timezone-aware UTC datetime"):
        service.set_cancelled(db, ACTOR, row.id, None)
    assert row.status == "published"
    assert db.added == []
    assert publisher.call_count == 0


def test_set_cancelled_propagates_naive_clock_error(env):
    models, clock, publisher, io = env
    clock.return_value = datetime(2026, 11, 27, 4)  # naive
    row = make_activity(env, status="published")
    db = CancelRejectSession(row)
    with pytest.raises(ValueError, match="UTC"):
        service.set_cancelled(db, ACTOR, row.id, None)
    assert row.status == "published"
    assert db.added == []
    assert publisher.call_count == 0


def test_reject_activity_propagates_clock_error(env):
    models, clock, publisher, io = env
    clock.return_value = "invalid datetime"
    row = make_activity(env, status="pending_confirmation", created_by=ACTOR)
    db = CancelRejectSession(row)
    with pytest.raises(TypeError, match="now_fn must return a timezone-aware UTC datetime"):
        service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    assert row.status == "pending_confirmation"
    assert db.added == []
    assert publisher.call_count == 0


def test_set_cancelled_queue_failure_propagates_caller_owns_rollback(env):
    models, clock, publisher, io = env
    queue_error = RuntimeError("M1 event queue unavailable")
    publisher.side_effect = queue_error

    row = make_activity(env, status="published")
    db = CancelRejectSession(row)
    with pytest.raises(RuntimeError, match="M1 event queue unavailable"):
        service.set_cancelled(db, ACTOR, row.id, None)


@pytest.mark.parametrize(
    "invalid_sources", [None, [], ["broken"], {"title": None}, {"unexpected": "ai"}]
)
def test_invalid_persisted_provenance_never_partially_cancels(env, invalid_sources):
    row = make_activity(env, status="published", field_sources=invalid_sources)
    old_updated = row.updated_at
    db = CancelRejectSession(row)
    with pytest.raises((TypeError, ValueError)):
        service.set_cancelled(db, ACTOR, row.id, RAW_ID)
    assert row.status == "published" and row.updated_at == old_updated
    assert db.added == []
    env[1].assert_not_called()
    env[2].assert_not_called()


def test_cancellation_summary_uses_vietnamese_values_and_keeps_raw_history(env):
    row = make_activity(env, status="published")
    result = service.set_cancelled(CancelRejectSession(row), ACTOR, row.id, RAW_ID)
    assert "Đã công bố" in result.change_summary and "Đã hủy" in result.change_summary
    assert result.changes[0].old == "published"
    assert result.changes[0].new == "cancelled"


def test_known_reject_actor_is_scoped_in_actual_sql(env):
    row = make_activity(env, status="pending_confirmation", created_by=ACTOR)
    db = CancelRejectSession(row)
    service.reject_activity(db, ACTOR, row.id, RejectReason.NOT_ACTIVITY)
    compiled = db.calls[0].compile(dialect=postgresql.dialect())
    assert "activities.created_by = " in str(compiled)
    assert ACTOR in compiled.params.values()
