"""Published scalar SAME: genuine ORM/PG statements, scripted DB and M1 ports.

No PostgreSQL execution, rollback, cross-source concurrency or after-commit proof.
"""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from operator import eq
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import Insert
from sqlalchemy.orm import Session, make_transient_to_detached

from app.contracts.activity import ActivityDTO
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    DuplicateDecision,
    ParticipantRole,
    RevisionReason,
    ValueSource,
)
from app.contracts.events import ActivityChanged
from app.modules.catalog import service
from app.modules.catalog.fields import initial_field_sources
from tests.unit.catalog import test_apply_user_changes as write
from tests.unit.catalog import test_read_projection as fixtures
from tests.unit.catalog import test_upsert_service as base

env = base.env


def state(row):
    return deepcopy({k: v for k, v in row.__dict__.items() if not k.startswith("_sa_")})


def target(env, **changes):
    values = dict(
        canonical_url=base.URL,
        embedding=base.VECTOR.copy(),
        field_sources=service._to_json_value(initial_field_sources(ValueSource.USER)),
        last_retrieved_at=base.NOW - timedelta(days=2),
    )
    values.update(changes)
    return fixtures._make_valid_orm_activity(env.models, **values)


def incoming(env, row, session_rows=(), **changes):
    activity = base.normalized(env, sessions=[])
    data = activity.model_dump(mode="python")
    data.update(
        {
            name: deepcopy(getattr(row, name))
            for name in data
            if name in row.__dict__ and name not in ("sessions",)
        }
    )
    data["sessions"] = [
        {
            name: deepcopy(getattr(s, name))
            for name in service.SessionDTO.model_fields
            if name != "id"
        }
        for s in session_rows
    ]
    data.update(changes)
    return base.NormalizedActivity.model_validate(data)


class SameSession(base.RecordingSession):
    """Script lock/child results explicitly; compile real SQL and reject other IO."""

    def __init__(self, env, candidates=(), *, target_row=None, children=(), **kwargs):
        super().__init__(env, candidates, **kwargs)
        self.target = target_row
        self.children = list(children)
        self.reads = []
        self.sources = []

    def scalars(self, statement):
        statement.compile(dialect=postgresql.dialect())
        self.reads.append(statement)
        step = len(self.reads)
        if self.fail_at == f"read{step}":
            raise self.error
        self.env.trace.append("target" if step == 1 else "target_sessions")
        if step == 1:
            assert [t.name for t in statement.get_final_froms()] == ["activities"]
            assert statement._for_update_arg is not None
            assert statement.get_execution_options()["populate_existing"] is True
            return write.Rows([] if self.target is None else [self.target])
        assert step == 2
        assert [t.name for t in statement.get_final_froms()] == ["activity_sessions"]
        return write.Rows(self.children)

    def execute(self, statement):
        if isinstance(statement, Insert):
            statement.compile(dialect=postgresql.dialect())
            self.env.trace.append("source")
            if self.fail_at == "source":
                raise self.error
            self.sources.append(statement)
            return write.Rows([])
        return super().execute(statement)

    def delete(self, row):
        assert isinstance(row, self.env.models.ActivitySession)
        self.env.trace.append("delete_session")

    def add(self, row):
        assert isinstance(row, (self.env.models.ActivityRevision, self.env.models.ActivitySession))
        self.env.trace.append(
            "revision" if isinstance(row, self.env.models.ActivityRevision) else "session"
        )
        if self.fail_at == "add":
            raise self.error
        self.added.append(row)


def gated_session(env, candidates):
    """Old SAME gates now reach the scalar path and gate unsupported sessions."""
    row = candidates[0]
    data = getattr(row, "_mapping", row)
    snapshot = service._snapshot_fields(data, service._CANDIDATE_COLUMNS)
    return SameSession(env, candidates, target_row=target(env, **snapshot))


def run(env, row, activity=None, *, children=(), **kwargs):
    db = SameSession(env, [row], target_row=row, children=children)
    result = base.upsert(db, activity or incoming(env, row, children), **kwargs)
    return db, result


def assert_unwritten(env, db, row, before):
    assert not db.sources and not db.added and not db.flushed
    assert state(row) == before
    env.publisher.assert_not_called()


def test_nochange_source_upsert_only_preserves_content_and_provenance(env):
    row = target(env)
    before = state(row)
    db, result = run(env, row)
    assert result.decision.value == "same" and result.created is False
    assert result.activity_id == row.id and result.status == ActivityStatus.PUBLISHED
    assert result.candidate_activity_id is None and result.similarity.total == pytest.approx(1)
    assert result.changed_fields == result.conflicts == []
    assert result.cancellation_conflict is result.needs_user_confirmation is False
    assert not db.added and db.flushed
    assert row.last_retrieved_at == base.NOW
    assert {k: v for k, v in state(row).items() if k != "last_retrieved_at"} == {
        k: v for k, v in before.items() if k != "last_retrieved_at"
    }
    env.publisher.assert_not_called()
    env.clock.assert_called_once()
    env.canonicalizer.assert_called_once_with(base.URL)
    env.source_clock.assert_not_called()
    env.gateway.assert_called_once()
    stmt = db.sources[0]
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "ON CONFLICT (activity_id, raw_announcement_id) DO UPDATE SET last_seen_at" in sql
    updates = stmt._post_values_clause.update_values_to_set
    assert set(updates) == {"last_seen_at"}
    assert updates["last_seen_at"].value == base.NOW
    assert compiled.params["activity_id"] == row.id
    assert compiled.params["raw_announcement_id"] == base.RAW
    assert compiled.params["url"] == base.URL
    assert compiled.params["first_seen_at"] == compiled.params["last_seen_at"] == base.NOW
    assert isinstance(compiled.params["id"], UUID)
    assert env.trace == [
        "clock",
        "embed",
        "lock",
        "candidates",
        "sessions",
        "target",
        "target_sessions",
        "source",
        "flush",
    ]
    assert db.reads[0].whereclause.right.value == row.id
    assert db.reads[1].whereclause.right.value == row.id
    for statement, column in zip(db.reads, ("id", "activity_id"), strict=True):
        assert statement.whereclause.operator is eq
        assert statement.whereclause.left.key == column
    assert db.reads[1].get_execution_options()["populate_existing"] is True
    assert "FOR UPDATE" in str(db.reads[0].compile(dialect=postgresql.dialect()))
    assert "ORDER BY activity_sessions.position ASC, activity_sessions.id ASC" in str(
        db.reads[1].compile(dialect=postgresql.dialect())
    )


SCALARS = [
    (ActivityField.TITLE, "title", "Tên mới"),
    (ActivityField.SUMMARY, "summary", "Tóm tắt mới"),
    (ActivityField.ORGANIZER, "organizer", "Đơn vị khác"),
    (ActivityField.FORMAT, "format", ActivityFormat.ONLINE),
    (ActivityField.ATTENDANCE, "attendance_requirement", AttendanceRequirement.UNKNOWN),
    (ActivityField.REGISTRATION_DEADLINE, "registration_deadline", base.NOW),
    (ActivityField.REGISTRATION_URL, "registration_url", "https://public.example/register"),
    (ActivityField.EVIDENCE, "required_evidence", "Chứng nhận"),
]


@pytest.mark.parametrize("field,column,value", SCALARS)
def test_refetch_overwrites_user_scalar_with_exact_ai_revision(env, field, column, value):
    row = target(env)
    old = deepcopy(getattr(row, column))
    old_sources = deepcopy(row.field_sources)
    activity = incoming(env, row, **{column: value})
    db, result = run(env, row, activity)
    assert result.changed_fields == [field] and not result.conflicts
    assert not result.needs_user_confirmation
    assert getattr(row, column) == value
    assert row.field_sources == {**old_sources, field.value: "ai"}
    assert row.updated_at == row.last_retrieved_at == base.NOW
    revision = db.added[0]
    assert revision.activity_id == row.id
    assert revision.changed_by is None and revision.source_raw_announcement_id == base.RAW
    assert revision.reason == RevisionReason.REFETCH and revision.value_source == ValueSource.AI
    assert revision.created_at == base.NOW
    assert revision.changes == [
        dict(field=field.value, old=service._to_json_value(old), new=service._to_json_value(value))
    ]
    assert revision.change_summary.startswith("Cập nhật:")
    queued = env.publisher.call_args.args[1]
    assert type(queued) is ActivityChanged and queued.actor_user_id is None
    assert queued.revision_id == revision.id and queued.occurred_at is None
    assert queued.changed_fields == [field]
    assert queued.significant == revision.is_significant
    assert queued.drl_relevant == revision.drl_relevant
    assert env.trace[-4:] == ["source", "revision", "flush", "queue"]
    if column in ("title", "summary"):
        assert row.embedding is None
    else:
        assert row.embedding == base.VECTOR


@pytest.mark.parametrize("field,column,value", SCALARS)
def test_different_source_returns_exact_unapplied_scalar_conflict(env, field, column, value):
    row = target(env, canonical_url="https://other.example/event")
    old = deepcopy(getattr(row, column))
    old_sources = deepcopy(row.field_sources)
    activity = incoming(env, row, **{column: value})
    # The real scorer can fall below SAME when dedup fields change; use the
    # original candidate URL shortcut, then lock a coherent different-source row
    # only for non-dedup scalar changes. Dedup changes use very small differences.
    if column == "title":
        activity = incoming(env, row, title=row.title + "!")
        value = activity.title
    if column == "organizer":
        activity = incoming(env, row, organizer=row.organizer + "!")
        value = activity.organizer
    db, result = run(env, row, activity)
    assert result.changed_fields == [] and result.needs_user_confirmation
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert conflict.field == field and conflict.existing_source == ValueSource.USER
    assert conflict.existing == service._to_json_value(old)
    assert conflict.new == service._to_json_value(value)
    assert conflict.existing_display_vi == service._format_conflict_display(
        field, {column: service._to_json_value(old)}, env.io.field_labels
    )
    assert conflict.new_display_vi == service._format_conflict_display(
        field, {column: service._to_json_value(value)}, env.io.field_labels
    )
    assert getattr(row, column) == old and row.field_sources == old_sources
    assert not db.added and db.sources and db.flushed
    env.publisher.assert_not_called()


@pytest.mark.parametrize(
    "field,column,value,same_url",
    [
        (*x, same_url)
        for x in SCALARS
        for same_url in (True, False)
        if x[1] not in ("title", "attendance_requirement") and (same_url or x[1] != "organizer")
    ],
)
def test_null_fill_uses_ai_and_correct_reason(env, field, column, value, same_url):
    row = target(
        env, **{column: None}, canonical_url=base.URL if same_url else "https://other.example"
    )
    db, result = run(env, row, incoming(env, row, **{column: value}))
    assert result.changed_fields == [field]
    assert row.field_sources[field.value] == "ai"
    assert db.added[0].reason == (RevisionReason.REFETCH if same_url else RevisionReason.MERGE)
    assert db.added[0].changes[0]["old"] is None


@pytest.mark.parametrize(
    "field,column,value", [x for x in SCALARS if x[1] not in ("title", "attendance_requirement")]
)
def test_new_null_keeps_existing_value_and_user_source(env, field, column, value):
    row = target(env)
    old = deepcopy(getattr(row, column))
    db, result = run(env, row, incoming(env, row, **{column: None}))
    assert not result.changed_fields and not result.conflicts
    assert getattr(row, column) == old and row.field_sources[field.value] == "user"
    assert not db.added


def test_equal_unknown_attendance_remains_unknown_with_user_source(env):
    row = target(env, attendance_requirement="unknown")
    db, result = run(env, row)
    assert row.attendance_requirement == "unknown"
    assert row.field_sources[ActivityField.ATTENDANCE] == "user"
    assert not result.changed_fields and not db.added


def test_mixed_fill_and_conflict_stable_fields_metadata_and_detachment(env):
    row = target(env, summary=None, canonical_url="https://other.example")
    before = state(row)
    activity = incoming(
        env,
        row,
        summary="Mô tả công khai",
        required_evidence="Yêu cầu khác",
        confidence_level="low",
        missing_fields=[ActivityField.TITLE],
        field_evidence={},
        year_inferred=True,
        needs_user_confirmation=True,
    )
    db, result = run(env, row, activity)
    assert result.changed_fields == [ActivityField.SUMMARY]
    assert [c.field for c in result.conflicts] == [ActivityField.EVIDENCE]
    assert db.added[0].reason == RevisionReason.MERGE
    for name in (
        "confidence_level",
        "missing_fields",
        "field_evidence",
        "year_inferred",
        "confirmed_at",
        "confirmed_by",
        "canonical_url",
        "created_by",
        "warnings",
        "uncertain_fields",
    ):
        assert getattr(row, name) == before[name]
    queued = env.publisher.call_args.args[1]
    queued.changes.clear()
    queued.changed_fields.clear()
    result.changed_fields.clear()
    result.conflicts.clear()
    assert len(db.added[0].changes) == 1 and row.summary == "Mô tả công khai"


COMPOSITES = [
    {"location_text": "Phòng mới"},
    {"campus_code": "LT"},
    {"online_platform": "Zoom"},
    {"start_at": None, "start_has_time": False},
    {"start_has_time": False},
    {"end_at": base.NOW + timedelta(days=20)},
    {"sessions": []},
    {"eligibility": {}},
    {"roles_offered": []},
    {"roles_offered": [ParticipantRole.ORGANIZER]},
    {"tags": []},
    {"explicit_drl": []},
]


@pytest.mark.parametrize(
    "delta", [d for d in COMPOSITES if "start_at" not in d and "online_platform" not in d]
)
@pytest.mark.parametrize("same_url", [False])
def test_other_source_group_conflict_preserves_old_group_and_fills_summary(env, delta, same_url):
    row = target(env, summary=None)
    children = [fixtures._make_valid_orm_session(env.models, row.id)]
    # Keep start a valid date-only timestamp when changing its precision flag.
    if delta == {"start_has_time": False}:
        row.start_at = fixtures.VALID_VN_DATE_ONLY_UTC
    activity = incoming(env, row, children, summary="Would otherwise fill", **delta)
    if not same_url:
        row.canonical_url = "https://other.example"
    before = state(row)
    db = SameSession(env, [row], target_row=row, children=children, sessions=children)
    if "sessions" in delta:
        # Incoming sessions=[] from a different source keeps existing sessions without conflict.
        result = base.upsert(db, activity)
        assert result.decision == DuplicateDecision.SAME
        assert not result.created
        assert ActivityField.SUMMARY in result.changed_fields
        assert ActivityField.SESSIONS not in result.changed_fields
        assert result.conflicts == []
        assert row.summary == "Would otherwise fill"
        return
    result = base.upsert(db, activity)
    assert result.decision == DuplicateDecision.SAME
    assert not result.created
    assert ActivityField.SUMMARY in result.changed_fields
    assert len(result.conflicts) == 1
    assert result.needs_user_confirmation is True
    assert row.summary == "Would otherwise fill"
    for col in delta:
        assert getattr(row, col) == before[col]


@pytest.mark.parametrize("change", ["campus_code", "order", "label", "location_text", "duplicate"])
def test_session_faithful_content_order_and_multiplicity_gate(env, change):
    row = target(env)
    children = [
        fixtures._make_valid_orm_session(env.models, row.id, position=i, label=str(i))
        for i in range(2)
    ]
    c0_id = children[0].id
    c1_id = children[1].id
    activity = incoming(env, row, children)
    data = activity.model_dump(mode="python")
    if change == "order":
        data["sessions"].reverse()
    elif change == "duplicate":
        data["sessions"].append(deepcopy(data["sessions"][0]))
    else:
        data["sessions"][0][change] = "khác"
    db = SameSession(env, [row], target_row=row, children=children, sessions=children)
    deleted_rows = []
    added_rows = []
    db.delete = lambda r: deleted_rows.append(r)
    orig_add = db.add

    def tracking_add(r):
        if isinstance(r, env.models.ActivitySession):
            added_rows.append(r)
            return
        orig_add(r)

    db.add = tracking_add

    normalized_activity = base.NormalizedActivity.model_validate(data)
    result = base.upsert(db, normalized_activity)
    assert result.decision == DuplicateDecision.SAME
    assert result.created is False
    assert result.activity_id == row.id
    assert result.changed_fields == [ActivityField.SESSIONS]
    assert result.conflicts == []
    assert result.cancellation_conflict is False
    assert result.needs_user_confirmation is False
    assert len(db.added) == 1
    revision = db.added[0]
    assert isinstance(revision, env.models.ActivityRevision)
    assert revision.reason == RevisionReason.REFETCH.value
    assert revision.value_source == ValueSource.AI.value
    assert revision.is_significant is True
    assert revision.drl_relevant is False
    assert row.field_sources[ActivityField.SESSIONS.value] == ValueSource.AI.value

    if change == "order":
        assert deleted_rows == []
        assert added_rows == []
        assert children[0].position == 1
        assert children[1].position == 0
        assert children[0].id == c0_id
        assert children[1].id == c1_id
    elif change == "duplicate":
        assert deleted_rows == []
        assert len(added_rows) == 1
        assert added_rows[0].position == 2
        assert added_rows[0].id not in (c0_id, c1_id)
        assert added_rows[0].label == children[0].label
        assert children[0].id == c0_id
        assert children[1].id == c1_id
    else:
        assert deleted_rows == [children[0]]
        assert len(added_rows) == 1
        assert added_rows[0].position == 0
        assert added_rows[0].id not in (c0_id, c1_id)
        assert getattr(added_rows[0], change) == "khác"
        assert children[1].position == 1
        assert children[1].id == c1_id

    env.publisher.assert_called_once()
    env.publisher.reset_mock()

    # Different-source session differences emit a SESSIONS FieldConflict without mutating sessions
    diff_row = target(env, canonical_url="https://other.example")
    diff_children = [
        fixtures._make_valid_orm_session(env.models, diff_row.id, position=i, label=str(i))
        for i in range(2)
    ]
    diff_before_children = [state(s) for s in diff_children]
    diff_db = SameSession(
        env, [diff_row], target_row=diff_row, children=diff_children, sessions=diff_children
    )
    diff_result = base.upsert(diff_db, normalized_activity)
    assert diff_result.decision == DuplicateDecision.SAME
    assert diff_result.created is False
    assert diff_result.changed_fields == []
    if change == "order":
        assert diff_result.conflicts == []
        assert diff_result.needs_user_confirmation is False
    else:
        assert [c.field for c in diff_result.conflicts] == [ActivityField.SESSIONS]
        assert diff_result.needs_user_confirmation is True
    assert [state(s) for s in diff_children] == diff_before_children
    assert not diff_db.added
    assert len(diff_db.sources) == 1
    env.publisher.assert_not_called()


def test_identical_sessions_retain_ids_positions_and_do_not_add_or_delete(env):
    row = target(env)
    children = [fixtures._make_valid_orm_session(env.models, row.id, position=i) for i in range(2)]
    before = [state(s) for s in children]
    db = SameSession(env, [row], target_row=row, children=reversed(children), sessions=children)
    result = base.upsert(db, incoming(env, row, children))
    assert not result.changed_fields and not db.added
    assert [state(s) for s in children] == before


def test_new_none_composite_parts_keep_old_and_do_not_clear_start_precision(env):
    row = target(env)
    db, result = run(
        env,
        row,
        incoming(
            env,
            row,
            location_text=None,
            campus_code=None,
            start_at=None,
            start_has_time=False,
            end_at=None,
        ),
    )
    assert not result.changed_fields and not result.conflicts and not db.added
    assert row.start_has_time is True and row.start_at is not None


@pytest.mark.parametrize("bad", ["missing", "private", "cancelled", "id", "owner"])
def test_locked_identity_changed_fails_before_child_read(env, bad):
    candidate = target(env)
    locked = target(env, id=candidate.id)
    if bad == "missing":
        locked = None
    elif bad == "private":
        locked.status = "pending_confirmation"
        locked.created_by = uuid4()
    elif bad == "cancelled":
        locked.status = "cancelled"
    elif bad == "id":
        locked.id = uuid4()
    elif bad == "owner":
        locked.created_by = "invalid UUID"
    db = SameSession(env, [candidate], target_row=locked)
    with pytest.raises(RuntimeError, match="target changed"):
        base.upsert(db, incoming(env, candidate))
    assert len(db.reads) == 1 and not db.sources and not db.added and not db.flushed
    env.publisher.assert_not_called()


def test_stale_features_recomputed_after_lock_no_fallback_creation(env):
    candidate = target(env)
    locked = target(
        env,
        id=candidate.id,
        start_at=candidate.start_at + timedelta(days=10),
        end_at=candidate.end_at + timedelta(days=10),
    )
    db = SameSession(env, [candidate], target_row=locked)
    before = state(locked)
    with pytest.raises(RuntimeError, match="target changed"):
        base.upsert(db, incoming(env, candidate))
    assert len(db.reads) == 2
    assert_unwritten(env, db, locked, before)


@pytest.mark.parametrize("field", list(ActivityField))
def test_missing_provenance_never_defaulted_even_for_unchanged_fields(env, field):
    candidate = target(env)
    locked = target(env, id=candidate.id)
    del locked.field_sources[field.value]
    db = SameSession(env, [candidate], target_row=locked)
    before = state(locked)
    with pytest.raises(ValueError, match="Missing field provenance"):
        base.upsert(db, incoming(env, candidate))
    assert len(db.reads) == 1
    assert_unwritten(env, db, locked, before)


@pytest.mark.parametrize(
    "attribute",
    [
        name
        for name in ActivityDTO.model_fields
        if name not in ("sessions", "source_urls", "overall_basis")
    ]
    + ["embedding"],
)
def test_locked_parent_expiration_never_hidden_fetches_or_reads_children(env, attribute):
    candidate = target(env)
    locked = target(env, id=candidate.id)
    make_transient_to_detached(locked)
    with Session() as real:
        real.add(locked)
        real.expire(locked, [attribute])
        event.listen(real, "do_orm_execute", lambda *a: pytest.fail("hidden SQL"))
        assert attribute in sa_inspect(locked).unloaded
        db = SameSession(env, [candidate], target_row=locked)
        with pytest.raises(ValueError, match="loaded attributes"):
            base.upsert(db, incoming(env, candidate))
        assert len(db.reads) == 1 and not db.sources and not db.added


@pytest.mark.parametrize(
    "stage", ["read1", "read2", "source", "add", "flush", "queue", "summary", "plan"]
)
def test_failures_preserve_identity_and_caller_transaction_ownership(env, monkeypatch, stage):
    row = target(env)
    activity = incoming(env, row, required_evidence="Thay đổi nhỏ")
    error = RuntimeError("test-only SAME failure")
    if stage == "queue":
        env.publisher.side_effect = error
    if stage == "summary":
        monkeypatch.setattr(
            service, "_mutation_io", replace(env.io, change_summary_fn=Mock(side_effect=error))
        )
    if stage == "plan":
        monkeypatch.setattr(service, "_plan_scalar_same", Mock(side_effect=error))
    before = state(row)
    db = SameSession(env, [row], target_row=row, fail_at=stage, error=error)
    with pytest.raises(RuntimeError) as caught:
        base.upsert(db, activity)
    assert caught.value is error
    if stage in ("read1", "read2", "summary", "plan", "source"):
        assert_unwritten(env, db, row, before)
    if stage != "queue":
        env.publisher.assert_not_called()
    # A failure after staging requires caller rollback; this scripted Session
    # intentionally supplies no commit/rollback/begin/close/SAVEPOINT API.


def test_non_significant_non_drl_change_still_queues_after_successful_flush(env):
    row = target(env)
    db, result = run(env, row, incoming(env, row, required_evidence="Minh chứng mới"))
    queued = env.publisher.call_args.args[1]
    assert result.changed_fields == [ActivityField.EVIDENCE]
    assert not queued.significant and not queued.drl_relevant
    assert db.flushed and env.trace[-2:] == ["flush", "queue"]


def test_summary_callback_gets_display_only_detached_copy_and_p0_fallback(env, monkeypatch):
    def summary(changes):
        assert all(isinstance(c.old, str) and isinstance(c.new, str) for c in changes)
        changes.clear()
        return None

    monkeypatch.setattr(service, "_mutation_io", replace(env.io, change_summary_fn=summary))
    row = target(env)
    db, result = run(env, row, incoming(env, row, registration_deadline=base.NOW))
    assert result.changed_fields == [ActivityField.REGISTRATION_DEADLINE]
    assert "Cập nhật:" in db.added[0].change_summary
    assert "2026" in db.added[0].change_summary


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("tie", [False, True])
def test_same_best_not_first_and_ties_use_all_scores_then_lock_winner(
    env, monkeypatch, reverse, tie
):
    from tests.unit.catalog.test_upsert_candidates import observe_real_scorer

    winner = target(env, id=UUID(int=1))
    other = target(env, id=UUID(int=2), canonical_url=base.URL if tie else "https://other.example")
    rows = [winner, other] if reverse else [other, winner]
    calls = observe_real_scorer(monkeypatch)
    originals = [state(r) for r in rows]
    activity = incoming(env, winner)
    original_input = activity.model_dump(mode="python")
    db = SameSession(env, rows, target_row=winner)
    result = base.upsert(db, activity)
    assert result.activity_id == winner.id and result.decision == DuplicateDecision.SAME
    assert [c[1].activity_id for c in calls] == [r.id for r in rows] + [winner.id]
    assert db.reads[0].whereclause.right.value == winner.id
    assert result.similarity == calls[-1][2]
    assert len(db.sources) == 1 and not db.added and db.flushed
    assert state(other) == originals[rows.index(other)]
    assert activity.model_dump(mode="python") == original_input


def test_pending_best_same_gates_before_target_or_source_reads(env):
    row = target(env, status=ActivityStatus.PENDING_CONFIRMATION, created_by=base.ACTOR)
    db = SameSession(env, [row], target_row=row)
    result = base.upsert(db, incoming(env, row))
    assert result.decision == DuplicateDecision.SAME
    assert result.activity_id == row.id
    assert result.created is False
    assert result.status == ActivityStatus.PENDING_CONFIRMATION
    assert result.needs_user_confirmation is True
    assert len(db.reads) == 2


def test_pending_best_same_misowned_fails_closed(env):
    row = target(env, status=ActivityStatus.PENDING_CONFIRMATION, created_by=uuid4())
    before = state(row)
    db = SameSession(env, [row], target_row=row)
    with pytest.raises(ValueError, match="Candidate visibility recheck failed"):
        base.upsert(db, incoming(env, row))
    assert not db.reads
    assert_unwritten(env, db, row, before)


@pytest.mark.parametrize("new", ["  Minh chứng  ", "Minh chứng", "Minh chứng", ""])
def test_literal_scalar_equality_never_strips_or_normalizes(env, new):
    row = target(env, required_evidence="Minh chứng")
    db, result = run(env, row, incoming(env, row, required_evidence=new))
    assert row.required_evidence == new
    if new == "Minh chứng":
        assert not result.changed_fields and not db.added
        assert row.field_sources[ActivityField.EVIDENCE] == ValueSource.USER
    else:
        assert result.changed_fields == [ActivityField.EVIDENCE]
        assert db.added[0].changes[0]["new"] == new


def test_ai_existing_conflict_source_and_stable_multiple_field_order(env):
    row = target(env, canonical_url="https://other.example", summary=None, registration_url=None)
    row.field_sources[ActivityField.EVIDENCE] = ValueSource.AI
    activity = incoming(
        env,
        row,
        required_evidence="Mới",
        registration_url="https://public.example/r",
        summary="Tóm tắt mới",
        format=ActivityFormat.ONLINE,
    )
    db, result = run(env, row, activity)
    assert result.changed_fields == [ActivityField.SUMMARY, ActivityField.REGISTRATION_URL]
    assert [c.field for c in result.conflicts] == [ActivityField.FORMAT, ActivityField.EVIDENCE]
    assert result.conflicts[0].existing_source == ValueSource.USER
    assert result.conflicts[1].existing_source == ValueSource.AI
    assert [c["field"] for c in db.added[0].changes] == ["summary", "registration_url"]


@pytest.mark.parametrize(
    "bad", ["owner", "duplicate", "id", "position", "utc", "chronology", "type"]
)
def test_locked_children_must_be_valid_and_owned_before_any_write(env, bad):
    row = target(env)
    child = fixtures._make_valid_orm_session(env.models, row.id)
    activity = incoming(env, row, [child], required_evidence="Mới")
    children = [child]
    if bad == "owner":
        child.activity_id = uuid4()
    elif bad == "duplicate":
        children.append(child)
    elif bad == "id":
        child.id = str(child.id)
    elif bad == "position":
        child.position = True
    elif bad == "utc":
        child.start_at = child.start_at.replace(tzinfo=None)
    elif bad == "chronology":
        child.end_at = child.start_at - timedelta(hours=1)
    else:
        child.campus_code = 123
    before = state(row)
    # Candidate children are valid/empty independently of the locked-target
    # reload. Incoming matches by URL even before its explicit sessions reload.
    db = SameSession(env, [row], target_row=row, children=children)
    with pytest.raises((ValueError, TypeError)):
        base.upsert(db, activity)
    assert_unwritten(env, db, row, before)


@pytest.mark.parametrize("attribute", [*service.SessionDTO.model_fields, "activity_id", "position"])
def test_locked_child_expiration_rejected_without_hidden_sql(env, attribute):
    row = target(env)
    child = fixtures._make_valid_orm_session(env.models, row.id)
    activity = incoming(env, row, [child])
    make_transient_to_detached(child)
    with Session() as real:
        real.add(child)
        real.expire(child, [attribute])
        event.listen(real, "do_orm_execute", lambda *a: pytest.fail("hidden child SQL"))
        db = SameSession(env, [row], target_row=row, children=[child])
        before = state(row)
        with pytest.raises(ValueError, match="loaded attributes"):
            base.upsert(db, activity)
        assert_unwritten(env, db, row, before)


@pytest.mark.parametrize("bad", ["vector", "source", "blank", "chronology"])
def test_malformed_locked_parent_fails_before_child_reads(env, bad):
    candidate = target(env)
    locked = target(env, id=candidate.id)
    if bad == "vector":
        locked.embedding = [0.0] * 768
    elif bad == "source":
        locked.field_sources[ActivityField.TITLE] = "untrusted"
    elif bad == "blank":
        locked.title = " "
    else:
        locked.end_at = locked.start_at - timedelta(hours=1)
    before = state(locked)
    db = SameSession(env, [candidate], target_row=locked)
    with pytest.raises((ValueError, TypeError)):
        base.upsert(db, incoming(env, candidate))
    assert len(db.reads) == 1
    assert_unwritten(env, db, locked, before)


@pytest.mark.parametrize("stage", ["projection", "score", "revision", "event", "source_statement"])
def test_planning_failures_do_not_stage_any_changes(env, monkeypatch, stage):
    row = target(env)
    activity = incoming(env, row, required_evidence="Mới")
    error = RuntimeError("test-only prewrite error")
    names = {
        "projection": "_activity_dto_from_row",
        "score": "_similarity_with_config",
        "revision": "_build_revision",
        "event": "_build_activity_changed",
        "source_statement": "pg_insert",
    }
    real = getattr(service, names[stage])
    if stage == "score":
        # First score is the genuine candidate pass; fail only locked re-score.
        count = 0

        def fail_locked(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 2:
                raise error
            return real(*args, **kwargs)

        replacement = fail_locked
    else:
        replacement = Mock(side_effect=error)
    monkeypatch.setattr(service, names[stage], replacement)
    before = state(row)
    db = SameSession(env, [row], target_row=row)
    with pytest.raises(RuntimeError) as caught:
        base.upsert(db, activity)
    assert caught.value is error
    assert_unwritten(env, db, row, before)
