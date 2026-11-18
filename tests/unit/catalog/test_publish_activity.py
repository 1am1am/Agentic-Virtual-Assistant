"""Publish business flow with actual ORM/PG compilation and simulated M1 ports.

Scripted query results do not prove live PG authorization, rollback, or delivery
of events after commit. The real M1 bootstrap remains required.
"""

from copy import deepcopy
from datetime import datetime
from inspect import signature
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.contracts.activity import ActivityEdit
from app.contracts.enums import ActivityField, ActivityStatus, OverallBasis, RevisionReason
from app.contracts.events import ActivityChanged, ActivityPublished
from app.modules.catalog import service
from tests.unit.catalog import test_apply_user_changes as write
from tests.unit.catalog import test_read_projection as fixtures


class SimulatedInvalidState(Exception):
    code = "INVALID_STATE"


class PublishSession(write.WriteSession):
    def __init__(self, parent, sessions=(), urls=(), *, basis=(), error_at=None):
        super().__init__(parent, sessions, error_at=error_at)
        self.results += [list(urls), list(basis)]

    def execute(self, stmt):
        self.calls.append(stmt)
        stmt.compile(dialect=postgresql.dialect())
        if len(self.calls) == self.error_at:
            raise write.DRIVER_ERROR
        return write.Rows(self.results.pop(0))


@pytest.fixture
def env(monkeypatch):
    models, clock, publisher, old = write.env.__wrapped__(monkeypatch)
    monkeypatch.setattr(service, "_mutation_io", None)
    io = service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=write.SimulatedValidation,
        field_labels=old.field_labels,
        invalid_state_error_factory=SimulatedInvalidState,
    )
    return models, clock, publisher, io


def parent(env, **kwargs):
    return write.activity(env, status="pending_confirmation", created_by=write.ACTOR, **kwargs)


def publish(db, row, edit=None, fields=None, actor=write.ACTOR):
    return service.publish_activity(db, actor, row.id, edit, fields if fields is not None else [])


def test_exact_signature_and_required_state_error_binding(env, monkeypatch):
    assert list(signature(service.publish_activity).parameters) == [
        "db",
        "actor_user_id",
        "activity_id",
        "edit",
        "confirmed_fields",
    ]
    assert "publish_activity" in service.__all__
    models, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=write.SimulatedValidation,
        field_labels=io.field_labels,
    )
    row = parent(env)
    db = PublishSession(row)
    with pytest.raises(RuntimeError, match="M1 platform"):
        publish(db, row)
    assert db.calls == []


def test_no_edit_publishes_confirmation_metadata_without_empty_revision(env):
    row = parent(
        env, uncertain_fields=[{"field": "title", "code": "missing", "message_vi": "Cần kiểm tra"}]
    )
    old_title = row.title
    db = PublishSession(row, urls=["https://source.test", "https://source.test"])
    result = publish(db, row, fields=[ActivityField.TITLE, ActivityField.TITLE])
    assert result.status == ActivityStatus.PUBLISHED
    assert row.status == "published" and row.title == old_title
    assert row.uncertain_fields == [] and result.uncertain_fields == []
    assert row.confirmed_by == write.ACTOR and result.confirmed_by == write.ACTOR
    assert row.confirmed_at == write.NOW and result.confirmed_at == write.NOW
    assert row.updated_at == write.NOW
    assert row.field_sources["title"] == "user"
    assert row.field_sources["status"] == "user"
    assert result.source_urls == ["https://source.test", "https://source.test"]
    assert result.overall_basis is None
    assert db.added == db.deleted == []
    env[1].assert_called_once_with()
    assert env[2].call_count == 1
    assert isinstance(env[2].call_args.args[1], ActivityPublished)
    assert env[2].call_args.args[1].occurred_at is None
    sql = str(db.calls[0].compile(dialect=postgresql.dialect()))
    assert sql.endswith("FOR UPDATE") and "activities.embedding" not in sql
    assert len(db.calls) == 3


@pytest.mark.parametrize(
    "edit",
    [None, ActivityEdit(), ActivityEdit(title="Hội thảo Nghiên cứu Khoa học Sinh viên 2026")],
)
def test_no_content_change_never_fabricates_revision_or_changed_event(env, edit):
    row = parent(env)
    db = PublishSession(row)
    publish(db, row, edit)
    assert db.added == []
    assert env[2].call_count == 1
    assert isinstance(env[2].call_args.args[1], ActivityPublished)


def test_real_edit_revision_and_event_pair_match(env):
    row = parent(env, embedding=[0.2] * 768)
    db = PublishSession(row)
    result = publish(
        db, row, ActivityEdit(title="Tên mới", campus_code="LT"), fields=[ActivityField.ORGANIZER]
    )
    assert row.title == result.title == "Tên mới"
    assert row.campus_code == "LT" and row.embedding is None
    assert result.field_sources[ActivityField.TITLE].value == "user"
    assert result.field_sources[ActivityField.LOCATION].value == "user"
    assert result.field_sources[ActivityField.ORGANIZER].value == "user"
    assert len(db.added) == 1
    revision = db.added[0]
    assert revision.reason == RevisionReason.USER_CONFIRMATION
    assert revision.value_source == "user" and revision.changed_by == write.ACTOR
    assert {c["field"] for c in revision.changes} == {"title", "location"}
    assert revision.created_at == row.confirmed_at
    events = [call.args[1] for call in env[2].call_args_list]
    assert [type(event) for event in events] == [ActivityPublished, ActivityChanged]
    assert events[1].revision_id == revision.id
    assert events[1].summary_vi == revision.change_summary
    assert all(event.actor_user_id == write.ACTOR and event.occurred_at is None for event in events)
    assert str(write.ACTOR) not in revision.change_summary


@pytest.mark.parametrize("creator", [None, uuid4()])
def test_other_or_deleted_creator_has_generic_notfound_before_children(env, creator):
    row = write.activity(env, status="pending_confirmation", created_by=creator)
    db = PublishSession(row)
    with pytest.raises(write.SimulatedNotFound):
        publish(db, row)
    assert len(db.calls) == 1 and db.added == []
    env[1].assert_not_called()
    env[2].assert_not_called()


@pytest.mark.parametrize("status", ["published", "cancelled", "draft", "rejected"])
def test_own_nonpending_activity_raises_actual_state_error_without_children(env, status):
    row = write.activity(env, status=status, created_by=write.ACTOR)
    db = PublishSession(row)
    with pytest.raises(SimulatedInvalidState):
        publish(db, row)
    assert len(db.calls) == 1 and row.status == status
    env[1].assert_not_called()


def test_missing_or_wrong_id_result_is_notfound(env):
    row = parent(env)
    db = PublishSession(None)
    with pytest.raises(write.SimulatedNotFound):
        publish(db, row)
    assert len(db.calls) == 1
    db = PublishSession(row)
    with pytest.raises(write.SimulatedNotFound):
        service.publish_activity(db, write.ACTOR, uuid4(), None, [])
    assert len(db.calls) == 1


@pytest.mark.parametrize("fields", [None, "title", [None], ["unknown"], [True]])
def test_malformed_confirmed_field_list_has_no_sql(env, fields):
    row = parent(env)
    db = PublishSession(row)
    with pytest.raises(write.SimulatedValidation):
        service.publish_activity(db, write.ACTOR, row.id, None, fields)
    assert db.calls == []


@pytest.mark.parametrize(
    "edit", [ActivityEdit(title=None), ActivityEdit(start_has_time=None), False]
)
def test_bad_edit_and_p05_guard_have_no_sql(env, edit):
    row = parent(env)
    db = PublishSession(row)
    with pytest.raises(write.SimulatedValidation):
        publish(db, row, edit)
    assert db.calls == []
    assert row.status == "pending_confirmation"


def test_invalid_projected_time_does_not_publish_or_change_content(env):
    row = parent(env)
    old = (row.start_at, row.start_has_time, row.confirmed_at, deepcopy(row.field_sources))
    db = PublishSession(row)
    with pytest.raises(write.SimulatedValidation):
        publish(db, row, ActivityEdit(start_has_time=False))
    assert (row.start_at, row.start_has_time, row.confirmed_at, row.field_sources) == old
    assert row.status == "pending_confirmation" and db.added == []
    env[2].assert_not_called()


def test_session_change_preserves_identity_campus_and_detached_result(env):
    row = parent(env)
    session = fixtures._make_valid_orm_session(env[0], row.id)
    db = PublishSession(row, [session])
    result = publish(
        db, row, ActivityEdit(sessions=[write.session_edit(session, label="Tên buổi mới")])
    )
    assert session.id == result.sessions[0].id
    assert session.campus_code == result.sessions[0].campus_code == "NVL"
    assert session.label == result.sessions[0].label == "Tên buổi mới"
    assert len(db.added) == 1  # one revision, no replacement session
    result.source_urls.append("only DTO")
    result.field_sources[ActivityField.TITLE] = "ai"
    assert row.field_sources["status"] == "user"
    session.label = "later ORM change"
    assert result.sessions[0].label == "Tên buổi mới"
    assert str(session.id) not in db.added[0].change_summary


def test_wrong_child_scope_stops_before_mutations(env):
    row = parent(env)
    session = fixtures._make_valid_orm_session(env[0], uuid4())
    db = PublishSession(row, [session])
    with pytest.raises(ValueError, match="mutation scope"):
        publish(db, row)
    assert row.status == "pending_confirmation" and db.added == []
    env[1].assert_not_called()


@pytest.mark.parametrize("basis", [OverallBasis.EXPLICIT, OverallBasis.MIXED])
def test_actual_view_result_appears_in_return_without_row_multiplication(env, monkeypatch, basis):
    models, _, _, _ = env
    old = service._read_runtime
    monkeypatch.setattr(service, "_read_runtime", None)
    service._bind_catalog_reads(
        models, not_found_error_factory=old.not_found_error_factory, use_drl_filter_view=True
    )
    row = parent(env)
    db = PublishSession(row, basis=[(row.id, basis), (row.id, basis)])
    result = publish(db, row)
    assert result.overall_basis == basis
    assert len(db.calls) == 4


@pytest.mark.parametrize("stage", [1, 2, 3])
def test_query_errors_propagate_without_publishing_or_mutation(env, stage):
    row = parent(env)
    db = PublishSession(row, error_at=stage)
    with pytest.raises(RuntimeError) as caught:
        publish(db, row)
    assert caught.value is write.DRIVER_ERROR
    assert row.status == "pending_confirmation" and db.added == []
    env[2].assert_not_called()


def test_summary_error_occurs_before_publish_metadata_is_mutated(env, monkeypatch):
    _, clock, publisher, old = env

    def bad_summary(changes):
        raise write.DRIVER_ERROR

    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=write.SimulatedValidation,
        field_labels=old.field_labels,
        change_summary_fn=bad_summary,
        invalid_state_error_factory=SimulatedInvalidState,
    )
    row = parent(env)
    title = row.title
    db = PublishSession(row)
    with pytest.raises(RuntimeError) as caught:
        publish(db, row, ActivityEdit(title="new"))
    assert caught.value is write.DRIVER_ERROR
    assert row.title == title and row.status == "pending_confirmation"
    assert db.added == []
    publisher.assert_not_called()


def test_bad_clock_cannot_publish(env):
    row = parent(env)
    env[1].return_value = datetime(2026, 11, 17)
    db = PublishSession(row)
    with pytest.raises(ValueError):
        publish(db, row)
    assert row.status == "pending_confirmation" and db.added == []
    env[2].assert_not_called()


def test_queue_error_propagates_to_caller_without_internal_commit(env):
    row = parent(env)
    db = PublishSession(row)
    env[2].side_effect = write.DRIVER_ERROR
    with pytest.raises(RuntimeError) as caught:
        publish(db, row)
    assert caught.value is write.DRIVER_ERROR
    assert row.status == "published"  # staged only; caller must rollback on exception


def test_owner_scope_and_locked_snapshot_request_fresh_identity_map_values(env):
    row = parent(env)
    db = PublishSession(row)
    publish(db, row)
    stmt = db.calls[0]
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert "activities.created_by = " in str(compiled)
    assert write.ACTOR in compiled.params.values()
    assert row.id in compiled.params.values()
    assert stmt.get_execution_options()["populate_existing"] is True
    assert db.calls[1].get_execution_options()["populate_existing"] is True
