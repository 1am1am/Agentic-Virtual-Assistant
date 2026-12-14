"""M6 write orchestration: real ORM/PG statements, scripted results, queue spy.

No live PostgreSQL, M1 event bus, FK/concurrency, or after-commit delivery proof.
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from inspect import signature
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
import yaml
from sqlalchemy.dialects import postgresql

from app.contracts.activity import ActivityEdit, FieldChange, RevisionDTO, SessionEdit
from app.contracts.enums import ActivityField, RevisionReason
from app.contracts.events import ActivityChanged
from app.modules.catalog import service
from tests.unit.catalog import test_read_projection as fixtures

NOW = datetime(2026, 11, 27, 4, tzinfo=UTC)
ACTOR = uuid4()


class SimulatedValidation(Exception):
    def __init__(self, message_vi, details):
        self.message_vi = message_vi
        self.details = details


class SimulatedNotFound(Exception):
    pass


class Rows:
    def __init__(self, rows):
        self.rows = list(rows)

    def all(self):
        return list(self.rows)

    def one_or_none(self):
        assert len(self.rows) <= 1
        return self.rows[0] if self.rows else None


class WriteSession:
    """Record actual query statements and staged ORM writes, never execute SQL."""

    def __init__(self, parent, sessions=(), *, error_at=None):
        self.results = [[parent] if parent is not None else [], list(sessions)]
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


DRIVER_ERROR = RuntimeError("simulated database error")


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
    )
    return models, clock, publisher, io


def activity(env, **changes):
    return fixtures._make_valid_orm_activity(env[0], **changes)


def apply(db, row, edit, *, actor=ACTOR, reason=RevisionReason.SUBMITTER_EDIT):
    return service.apply_user_changes(db, actor, row.id, edit, reason)


def session_edit(row, **changes):
    values = dict(
        id=row.id,
        label=row.label,
        start_at=row.start_at,
        start_has_time=row.start_has_time,
        end_at=row.end_at,
        location_text=row.location_text,
    )
    values.update(changes)
    return SessionEdit(**values)


def test_signature_and_binding_are_explicit_and_immutable(env):
    assert list(signature(service.apply_user_changes).parameters) == [
        "db",
        "actor_user_id",
        "activity_id",
        "edit",
        "reason",
    ]
    models, clock, publisher, io = env
    assert (
        service._bind_catalog_mutations(
            now_fn=clock,
            publish=publisher,
            validation_error_factory=SimulatedValidation,
            field_labels=io.field_labels,
        )
        is io
    )
    clock.assert_not_called()
    publisher.assert_not_called()
    with pytest.raises(TypeError):
        io.field_labels[ActivityField.TITLE] = "other"
    with pytest.raises(RuntimeError, match="differently"):
        service._bind_catalog_mutations(
            now_fn=lambda: NOW,
            publish=publisher,
            validation_error_factory=SimulatedValidation,
            field_labels=io.field_labels,
        )


def test_unbound_write_port_fails_without_sql(env, monkeypatch):
    row = activity(env)
    monkeypatch.setattr(service, "_mutation_io", None)
    db = WriteSession(row)
    with pytest.raises(RuntimeError, match="M1 platform"):
        apply(db, row, ActivityEdit(title="new"))
    assert db.calls == []


@pytest.mark.parametrize(
    "edit", [ActivityEdit(), ActivityEdit(summary="Giới thiệu các đề tài nghiên cứu.")]
)
def test_noop_has_no_clock_event_revision_or_metadata_mutation(env, edit):
    row = activity(env)
    before = deepcopy(row.field_sources)
    updated_at = row.updated_at
    db = WriteSession(row)
    assert apply(db, row, edit) is None
    assert len(db.calls) == 2
    assert db.added == db.deleted == []
    assert row.field_sources == before and row.updated_at == updated_at
    env[1].assert_not_called()
    env[2].assert_not_called()


def test_title_change_records_history_invalidates_embedding_and_queues_exact_event(env):
    row = activity(env, embedding=[0.5] * 768)
    old_title = row.title
    db = WriteSession(row)
    revision = apply(db, row, ActivityEdit(title="Tên hoạt động mới"))
    assert isinstance(revision, RevisionDTO)
    assert row.title == "Tên hoạt động mới"
    assert row.embedding is None
    assert row.field_sources["title"] == "user"
    assert row.updated_at == NOW
    assert revision.reason == RevisionReason.SUBMITTER_EDIT
    assert revision.value_source.value == "user"
    assert [(c.field, c.old, c.new) for c in revision.changes] == [
        (ActivityField.TITLE, old_title, "Tên hoạt động mới")
    ]
    assert len(db.added) == 1
    persisted = db.added[0]
    assert persisted.changed_by == ACTOR
    assert persisted.source_raw_announcement_id is None
    assert persisted.id == revision.id
    assert str(ACTOR) not in revision.change_summary
    assert "Tên hoạt động" in revision.change_summary
    env[1].assert_called_once_with()
    env[2].assert_called_once()
    passed_db, event = env[2].call_args.args
    assert passed_db is db
    assert isinstance(event, ActivityChanged)
    assert event.occurred_at is None
    assert event.actor_user_id == ACTOR
    assert event.revision_id == revision.id
    assert event.changed_fields == [ActivityField.TITLE]
    assert event.significant is False and event.drl_relevant is True
    assert event.summary_vi == revision.change_summary
    assert event.changes == revision.changes
    assert event.changes[0] is not revision.changes[0]
    assert event.changes is not revision.changes
    assert persisted.changes is not revision.changes
    sql = str(db.calls[0].compile(dialect=postgresql.dialect()))
    assert sql.endswith("FOR UPDATE")
    assert "activities.embedding" not in sql
    assert "WHERE activities.id = " in sql
    assert "created_by =" not in sql  # M9 authorizes conflict target, not only original creator.


def test_event_not_suppressed_when_both_classification_flags_false(env):
    row = activity(env)
    db = WriteSession(row)
    revision = apply(db, row, ActivityEdit(attendance_requirement=None))
    assert row.attendance_requirement == "unknown"
    assert revision.is_significant is False and revision.drl_relevant is False
    env[2].assert_called_once()
    assert env[2].call_args.args[1].changed_fields == [ActivityField.ATTENDANCE]


@pytest.mark.parametrize(
    "reason",
    [
        RevisionReason.CONFLICT_RESOLUTION,
        RevisionReason.REPORT_CORRECTION,
        RevisionReason.SUBMITTER_EDIT,
    ],
)
def test_allowed_reasons_and_trusted_m9_actor(env, reason):
    row = activity(env, created_by=uuid4())
    revision = apply(WriteSession(row), row, ActivityEdit(summary=None), reason=reason)
    assert revision.reason == reason
    assert row.summary is None


def test_none_actor_only_report_correction(env):
    row = activity(env)
    db = WriteSession(row)
    revision = apply(
        db, row, ActivityEdit(summary=None), actor=None, reason=RevisionReason.REPORT_CORRECTION
    )
    assert db.added[0].changed_by is None
    assert env[2].call_args.args[1].actor_user_id is None
    assert revision.reason == RevisionReason.REPORT_CORRECTION


@pytest.mark.parametrize(
    "reason,actor",
    [
        (RevisionReason.MERGE, ACTOR),
        (RevisionReason.REFETCH, ACTOR),
        (RevisionReason.CANCELLATION, ACTOR),
        (RevisionReason.USER_CONFIRMATION, ACTOR),
        (RevisionReason.SUBMITTER_EDIT, None),
        ("invalid", ACTOR),
    ],
)
def test_invalid_reason_actor_has_no_sql_or_mutation(env, reason, actor):
    row = activity(env)
    db = WriteSession(row)
    with pytest.raises(SimulatedValidation):
        apply(db, row, ActivityEdit(summary=None), actor=actor, reason=reason)
    assert db.calls == db.added == []
    env[1].assert_not_called()
    env[2].assert_not_called()


def test_location_partial_edit_keeps_omitted_columns_and_records_atomic_group(env):
    row = activity(env)
    old_text, old_platform = row.location_text, row.online_platform
    revision = apply(WriteSession(row), row, ActivityEdit(campus_code="LT"))
    assert row.location_text == old_text and row.online_platform == old_platform
    assert row.campus_code == "LT"
    change = revision.changes[0]
    assert change.field == ActivityField.LOCATION
    assert set(change.new) == {"location_text", "campus_code", "online_platform"}
    assert change.new["location_text"] == old_text
    assert "campus_code" not in revision.change_summary


def test_clear_collections_and_eligibility_are_nonnullable_storage_representations(env):
    row = activity(env)
    revision = apply(
        WriteSession(row),
        row,
        ActivityEdit(roles_offered=None, tags=None, explicit_drl=None, eligibility=None),
    )
    assert row.roles_offered == [] and row.tags == [] and row.explicit_drl == []
    assert row.eligibility["open_to_all_students"] is None
    assert row.eligibility["faculty_codes"] == []
    assert {c.field for c in revision.changes} == {
        ActivityField.ROLES,
        ActivityField.TAGS,
        ActivityField.EXPLICIT_DRL,
        ActivityField.ELIGIBILITY,
    }
    assert "open_to_all_students" not in revision.change_summary


def test_explicit_clear_date_keeps_omitted_flag_and_records_both_start_columns(env):
    row = activity(env)
    revision = apply(WriteSession(row), row, ActivityEdit(start_at=None))
    assert row.start_at is None and row.start_has_time is True
    change = revision.changes[0]
    assert change.field == ActivityField.START
    assert change.new == {"start_at": None, "start_has_time": True}
    assert set(change.old) == set(change.new)


def test_valid_dateonly_pair_preserves_datetime_storage_and_json_history(env):
    row = activity(env)
    row.end_at = None
    midnight_vn = datetime(2026, 11, 27, 17, tzinfo=UTC)
    revision = apply(
        WriteSession(row), row, ActivityEdit(start_at=midnight_vn, start_has_time=False)
    )
    assert row.start_at is midnight_vn or row.start_at == midnight_vn
    assert isinstance(row.start_at, datetime)
    assert row.start_has_time is False
    assert revision.changes[0].new["start_at"] == midnight_vn.isoformat()
    assert "28/11/2026" in revision.change_summary
    assert "start_has_time" not in revision.change_summary
    assert RevisionDTO.model_validate_json(revision.model_dump_json()) == revision


@pytest.mark.parametrize(
    "edit,field",
    [
        (ActivityEdit(title=None), "title"),
        (ActivityEdit(start_has_time=None), "start"),
        (ActivityEdit(start_at=None, start_has_time=None), "start"),
    ],
)
def test_required_title_and_unresolved_p05_are_explicit_pre_sql_guards(env, edit, field):
    row = activity(env)
    db = WriteSession(row)
    with pytest.raises(SimulatedValidation) as caught:
        apply(db, row, edit)
    assert field in caught.value.details
    assert db.calls == db.added == []
    env[1].assert_not_called()


@pytest.mark.parametrize(
    "edit",
    [
        ActivityEdit(start_has_time=False),
        ActivityEdit(start_at=datetime(2026, 11, 29, 9, tzinfo=UTC), start_has_time=False),
    ],
)
def test_invalid_projected_dateonly_never_partially_mutates(env, edit):
    row = activity(env)
    before = (row.start_at, row.start_has_time, deepcopy(row.field_sources), row.updated_at)
    db = WriteSession(row)
    with pytest.raises(SimulatedValidation):
        apply(db, row, edit)
    assert (row.start_at, row.start_has_time, row.field_sources, row.updated_at) == before
    assert db.added == db.deleted == []
    env[1].assert_not_called()
    env[2].assert_not_called()


@pytest.mark.parametrize(
    "bad", [datetime(2026, 11, 28), datetime(2026, 11, 28, tzinfo=timezone(timedelta(hours=7)))]
)
def test_non_utc_edit_is_rejected_without_sql(env, bad):
    row = activity(env)
    db = WriteSession(row)
    with pytest.raises(SimulatedValidation):
        apply(db, row, ActivityEdit(start_at=bad, start_has_time=True))
    assert db.calls == []


def test_mutated_input_is_revalidated_before_sql(env):
    row = activity(env)
    edit = ActivityEdit(summary="valid")
    edit.summary = 42
    db = WriteSession(row)
    with pytest.raises(SimulatedValidation):
        apply(db, row, edit)
    assert db.calls == []


def test_missing_parent_does_not_read_sessions(env):
    row = activity(env)
    db = WriteSession(None)
    with pytest.raises(SimulatedNotFound):
        apply(db, row, ActivityEdit(title="new"))
    assert len(db.calls) == 1


def test_foreign_session_result_is_not_mutated(env):
    row = activity(env)
    foreign = fixtures._make_valid_orm_session(env[0], uuid4())
    db = WriteSession(row, [foreign])
    with pytest.raises(ValueError, match="mutation scope"):
        apply(db, row, ActivityEdit(title="new"))
    assert db.added == db.deleted == []


def test_existing_session_update_preserves_id_and_campus(env):
    row = activity(env)
    session = fixtures._make_valid_orm_session(env[0], row.id)
    db = WriteSession(row, [session])
    revision = apply(db, row, ActivityEdit(sessions=[session_edit(session, label="Tên buổi mới")]))
    assert session.label == "Tên buổi mới"
    assert session.campus_code == "NVL"
    assert revision.changes[0].old[0]["id"] == str(session.id)
    assert revision.changes[0].new[0]["id"] == str(session.id)
    assert str(session.id) not in revision.change_summary
    assert "campus_code" not in revision.change_summary
    assert db.deleted == []
    assert len(db.added) == 1  # only the revision, not a replaced session


def test_session_replacement_deletion_creation_and_reordering_keep_history(env):
    row = activity(env)
    first = fixtures._make_valid_orm_session(env[0], row.id, position=0, label="Cũ A")
    removed = fixtures._make_valid_orm_session(env[0], row.id, position=1, label="Cũ B")
    last = fixtures._make_valid_orm_session(env[0], row.id, position=2, label="Cũ C")
    db = WriteSession(row, [first, removed, last])
    new = SessionEdit(
        label="Buổi mới", start_at=datetime(2026, 11, 30, 3, tzinfo=UTC), start_has_time=True
    )
    revision = apply(db, row, ActivityEdit(sessions=[session_edit(last), new, session_edit(first)]))
    assert db.deleted == [removed]
    assert last.position == 0 and first.position == 2
    created = next(r for r in db.added if isinstance(r, env[0].ActivitySession))
    assert created.position == 1 and created.campus_code is None
    assert created.id not in {first.id, removed.id, last.id}
    change = revision.changes[0]
    assert [s["id"] for s in change.old] == [str(first.id), str(removed.id), str(last.id)]
    assert [s["id"] for s in change.new] == [str(last.id), str(created.id), str(first.id)]
    assert str(removed.id) not in revision.change_summary
    assert env[2].call_args.args[1].significant is True


def test_explicit_none_sessions_clears_all_preserving_deleted_ids_in_history(env):
    row = activity(env)
    session = fixtures._make_valid_orm_session(env[0], row.id)
    db = WriteSession(row, [session])
    revision = apply(db, row, ActivityEdit(sessions=None))
    assert db.deleted == [session]
    assert revision.changes[0].new == []
    assert revision.changes[0].old[0]["id"] == str(session.id)


@pytest.mark.parametrize("duplicate", [False, True])
def test_foreign_or_duplicate_session_edit_id_has_no_writes(env, duplicate):
    row = activity(env)
    session = fixtures._make_valid_orm_session(env[0], row.id)
    edits = (
        [session_edit(session), session_edit(session)] if duplicate else [SessionEdit(id=uuid4())]
    )
    db = WriteSession(row, [session])
    with pytest.raises(SimulatedValidation) as caught:
        apply(db, row, ActivityEdit(sessions=edits))
    assert "sessions" in caught.value.details
    assert db.added == db.deleted == []
    assert session.label == "Phiên sáng"
    env[2].assert_not_called()


def test_identical_addressed_sessions_are_noop_without_position_rewrite(env):
    row = activity(env)
    session = fixtures._make_valid_orm_session(env[0], row.id, position=7)
    db = WriteSession(row, [session])
    assert apply(db, row, ActivityEdit(sessions=[session_edit(session)])) is None
    assert session.position == 7
    env[1].assert_not_called()
    env[2].assert_not_called()


@pytest.mark.parametrize("bad", [None, "now", datetime(2026, 11, 28)])
def test_bad_clock_cannot_partially_mutate_orm(env, bad):
    row = activity(env)
    old = row.title
    env[1].return_value = bad
    db = WriteSession(row)
    with pytest.raises((TypeError, ValueError)):
        apply(db, row, ActivityEdit(title="new"))
    assert row.title == old and db.added == []
    env[2].assert_not_called()


@pytest.mark.parametrize("stage", [1, 2])
def test_driver_error_propagates_unchanged_before_writes(env, stage):
    row = activity(env)
    db = WriteSession(row, error_at=stage)
    with pytest.raises(RuntimeError) as caught:
        apply(db, row, ActivityEdit(title="new"))
    assert caught.value is DRIVER_ERROR
    assert db.added == db.deleted == []


def test_queue_failure_propagates_to_caller_for_rollback(env):
    row = activity(env)
    db = WriteSession(row)
    env[2].side_effect = DRIVER_ERROR
    with pytest.raises(RuntimeError) as caught:
        apply(db, row, ActivityEdit(title="new"))
    assert caught.value is DRIVER_ERROR
    assert len(db.added) == 1  # staged in caller transaction, never committed here


def test_raw_revision_return_and_event_nested_data_are_independent(env):
    row = activity(env)
    db = WriteSession(row)
    result = apply(db, row, ActivityEdit(campus_code="LT"))
    persisted = db.added[0]
    event = env[2].call_args.args[1]
    event.changes[0].new["campus_code"] = "event mutation"
    assert result.changes[0].new["campus_code"] == "LT"
    assert persisted.changes[0]["new"]["campus_code"] == "LT"
    result.changes[0].old["campus_code"] = "result mutation"
    assert event.changes[0].old["campus_code"] != "result mutation"
    assert persisted.changes[0]["old"]["campus_code"] != "result mutation"
    assert row.campus_code == "LT"


@pytest.mark.parametrize("column", ["end_at", "registration_deadline"])
def test_timestamp_columns_are_datetime_while_history_is_json(env, column):
    row = activity(env)
    timestamp = datetime(2026, 12, 1, 3, tzinfo=UTC)
    result = apply(WriteSession(row), row, ActivityEdit(**{column: timestamp}))
    assert isinstance(getattr(row, column), datetime)
    assert getattr(row, column) == timestamp
    assert result.changes[0].new == timestamp.isoformat()


def test_mutated_nonfinite_nested_input_has_no_sql(env):
    row = activity(env)
    claim = deepcopy(row.explicit_drl[0])
    claim["points_min"] = float("inf")
    edit = ActivityEdit(explicit_drl=[claim])
    db = WriteSession(row)
    with pytest.raises(SimulatedValidation):
        apply(db, row, edit)
    assert db.calls == []
    assert db.added == []
    env[2].assert_not_called()


def test_uuid_error_and_wrong_parent_identity_do_not_write(env):
    row = activity(env)
    db = WriteSession(row)
    with pytest.raises(SimulatedValidation):
        service.apply_user_changes(
            db, ACTOR, "not uuid", ActivityEdit(title="new"), RevisionReason.SUBMITTER_EDIT
        )
    assert db.calls == []
    with pytest.raises(SimulatedNotFound):
        service.apply_user_changes(
            db, ACTOR, uuid4(), ActivityEdit(title="new"), RevisionReason.SUBMITTER_EDIT
        )
    assert db.added == [] and len(db.calls) == 1


def test_change_summary_fn_binding_and_validation(env, monkeypatch):
    models, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)

    # Rejects non-callable non-None change_summary_fn
    with pytest.raises(TypeError, match="change_summary_fn must be callable or None"):
        service._bind_catalog_mutations(
            now_fn=clock,
            publish=publisher,
            validation_error_factory=SimulatedValidation,
            field_labels=io.field_labels,
            change_summary_fn="not callable",
        )

    callback = Mock(return_value="Tóm tắt thay đổi")
    new_io = service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=io.field_labels,
        change_summary_fn=callback,
    )
    assert new_io.change_summary_fn is callback

    # Idempotent rebind with identical callback succeeds
    assert (
        service._bind_catalog_mutations(
            now_fn=clock,
            publish=publisher,
            validation_error_factory=SimulatedValidation,
            field_labels=io.field_labels,
            change_summary_fn=callback,
        )
        is new_io
    )

    # Rebind with different callback fails closed
    with pytest.raises(RuntimeError, match="differently"):
        service._bind_catalog_mutations(
            now_fn=clock,
            publish=publisher,
            validation_error_factory=SimulatedValidation,
            field_labels=io.field_labels,
            change_summary_fn=lambda changes: "other",
        )


def test_apply_user_changes_invokes_change_summary_fn_with_display_only(env, monkeypatch):
    models, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)

    recorded_args = []

    def custom_summary(display_changes):
        recorded_args.append(list(display_changes))
        return "Tóm tắt từ callback tùy chỉnh."

    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=io.field_labels,
        change_summary_fn=custom_summary,
    )

    row = activity(env)
    db = WriteSession(row)
    result = apply(db, row, ActivityEdit(title="Tên sự kiện mới", campus_code="LT"))

    assert len(recorded_args) == 1
    passed_changes = recorded_args[0]
    assert all(isinstance(c, FieldChange) for c in passed_changes)
    assert all(isinstance(c.old, str) and isinstance(c.new, str) for c in passed_changes)
    fields = [c.field for c in passed_changes]
    assert ActivityField.TITLE in fields
    assert ActivityField.LOCATION in fields

    # Revision and event match the callback summary
    assert result.change_summary == "Tóm tắt từ callback tùy chỉnh."
    persisted = db.added[0]
    assert persisted.change_summary == "Tóm tắt từ callback tùy chỉnh."
    event = publisher.call_args.args[1]
    assert event.summary_vi == "Tóm tắt từ callback tùy chỉnh."


def test_apply_user_changes_callback_returning_none_falls_back_to_p0(env, monkeypatch):
    models, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)

    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=io.field_labels,
        change_summary_fn=lambda changes: None,
    )

    row = activity(env)
    db = WriteSession(row)
    result = apply(db, row, ActivityEdit(title="Tiêu đề mới"))

    # Falls back to standard P0 deterministic template
    assert result.change_summary is not None
    assert result.change_summary.startswith("Cập nhật: Tên hoạt động đổi từ")
    persisted = db.added[0]
    assert persisted.change_summary == result.change_summary


def test_apply_user_changes_callback_returning_non_str_raises_type_error_before_writes(
    env, monkeypatch
):
    models, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)

    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=io.field_labels,
        change_summary_fn=lambda changes: 12345,
    )

    row = activity(env)
    db = WriteSession(row)
    with pytest.raises(TypeError, match="change_summary_fn must return str or None"):
        apply(db, row, ActivityEdit(title="Tiêu đề mới"))

    # No writes staged, no event published
    assert db.added == []
    publisher.assert_not_called()


def test_callback_mutation_cannot_erase_original_p0_fallback(env, monkeypatch):
    _, clock, publisher, io = env
    monkeypatch.setattr(service, "_mutation_io", None)

    def clear_then_none(changes):
        changes.clear()
        return None

    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=io.field_labels,
        change_summary_fn=clear_then_none,
    )
    row = activity(env)
    result = apply(WriteSession(row), row, ActivityEdit(title="Tên mới"))
    assert result.change_summary.startswith("Cập nhật: Tên hoạt động đổi từ")
    assert publisher.call_args.args[1].summary_vi == result.change_summary


def test_apply_to_p1_helper_gateway_revision_and_event_chain(env, monkeypatch):
    import json
    from functools import partial
    from types import SimpleNamespace

    from app.modules.catalog.summary import generate_change_summary

    _, clock, publisher, io = env
    gateway = Mock(return_value=SimpleNamespace(value="Đổi tên buổi học thành Buổi mới."))
    callback = partial(
        generate_change_summary,
        field_labels=io.field_labels,
        enabled=True,
        generate_text=gateway,
        system_instruction="Instruction",
    )
    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=publisher,
        validation_error_factory=SimulatedValidation,
        field_labels=io.field_labels,
        change_summary_fn=callback,
    )
    row = activity(env)
    session = fixtures._make_valid_orm_session(env[0], row.id)
    db = WriteSession(row, [session])
    result = apply(db, row, ActivityEdit(sessions=[session_edit(session, label="Buổi mới")]))
    assert result.change_summary == "Đổi tên buổi học thành Buổi mới."
    assert publisher.call_args.args[1].summary_vi == result.change_summary
    assert db.added[0].change_summary == result.change_summary
    payload = gateway.call_args.kwargs["user_content"]
    assert str(session.id) not in payload
    assert str(ACTOR) not in payload
    assert "campus_code" not in payload and "start_has_time" not in payload
    assert json.loads(payload.split("\n")[1])[0]["field"] == io.field_labels[ActivityField.SESSIONS]


def test_edit_snapshot_refreshes_locked_parent_and_sessions_after_prior_reads(env):
    row = activity(env)
    db = WriteSession(row)
    apply(db, row, ActivityEdit(title="Tên mới"))
    assert db.calls[0].get_execution_options()["populate_existing"] is True
    assert db.calls[1].get_execution_options()["populate_existing"] is True
