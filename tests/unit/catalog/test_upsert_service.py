"""Partial upsert: actual ORM/PG SQL, scripted execution and explicit test M1 ports.

These tests do not prove live PG rollback, concurrency or after-commit delivery.
"""

from __future__ import annotations

import inspect
import itertools
import operator
import socket
import subprocess
import sys
import unicodedata
from collections.abc import Mapping
from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import BigInteger, Select, event, or_
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, make_transient_to_detached
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    BooleanClauseList,
    ClauseList,
    ExpressionClauseList,
    Grouping,
    Null,
)
from sqlalchemy.sql.operators import between_op, in_op, is_

from app.config import Settings
from app.contracts.activity import UpsertOutcome
from app.contracts.enums import ActivityField, ActivityStatus, DuplicateDecision, ValueSource
from app.contracts.events import ActivityPublished
from app.contracts.extraction import NormalizedActivity, NormalizedSession
from app.modules.catalog import service
from app.modules.catalog.config import load_dedup_config
from app.modules.catalog.upsert import (
    _CANDIDATE_COLUMNS,
    _CANDIDATE_SESSION_COLUMNS,
    _creation_lock_key,
)
from tests.unit.catalog import test_apply_user_changes as write
from tests.unit.catalog import test_read_projection as fixtures

NOW = write.NOW
ACTOR = write.ACTOR
RAW = UUID("11111111-1111-4111-8111-111111111111")
URL = "https://public.example/activity"
VECTOR = [1.0] + [0.0] * 767


class GatewayUnavailable(Exception):
    """Test-only stand-in for M1's documented unavailable error."""


class RecordingSession:
    """Compile genuine statements; forbid unplanned SQL and transaction ownership."""

    def __init__(self, env, candidates=(), *, sessions=(), fail_at=None, error=None):
        self.env = env
        self.candidates = list(candidates)
        self.sessions = list(sessions)
        self.fail_at = fail_at
        self.error = error
        self.statements = []
        self.added = []
        self.flushed = False

    def execute(self, statement):
        assert isinstance(statement, Select)
        compiled = statement.compile(dialect=postgresql.dialect())
        self.statements.append(statement)
        step = len(self.statements)
        assert step <= 3, "Unexpected child/shared-table query"
        if step == 1:
            assert "pg_advisory_xact_lock" in str(compiled)
            assert not statement.get_final_froms()
            self.env.trace.append("lock")
        elif step == 2:
            assert [table.name for table in statement.get_final_froms()] == ["activities"]
            assert tuple(column.key for column in statement.selected_columns) == _CANDIDATE_COLUMNS
            self.env.trace.append("candidates")
        else:
            assert self.candidates, "No children for absent parents"
            assert [table.name for table in statement.get_final_froms()] == ["activity_sessions"]
            assert (
                tuple(column.key for column in statement.selected_columns)
                == _CANDIDATE_SESSION_COLUMNS
            )
            self.env.trace.append("sessions")
        if self.fail_at == step:
            raise self.error
        return write.Rows(self.candidates if step == 2 else self.sessions if step == 3 else [])

    def scalar(self, statement):
        assert "count(" in str(statement).lower()
        assert [table.name for table in statement.get_final_froms()] == ["activities"]
        count = 0
        for candidate in self.candidates:
            row = getattr(candidate, "_mapping", candidate)
            canonical_url = (
                row.get("canonical_url") if isinstance(row, Mapping) else row.canonical_url
            )
            count += canonical_url == URL
        return count

    def add(self, row):
        assert isinstance(row, self.env.models.Activity)
        self.env.trace.append("stage")
        self.added.append(row)

    def flush(self):
        self.env.trace.append("flush")
        if self.fail_at == "flush":
            raise self.error
        self.flushed = True

    def __getattr__(self, name):
        raise AssertionError(f"Unplanned session operation: {name}")


@pytest.fixture
def env(monkeypatch):
    models, clock, publisher, io = write.env.__wrapped__(monkeypatch)
    monkeypatch.setattr(service, "_source_io", None)
    monkeypatch.setattr(service, "_upsert_io", None)
    trace = []
    canonicalizer = Mock(return_value=URL)
    source_clock = Mock(side_effect=AssertionError("Only mutation clock is used"))
    service._bind_catalog_source_io(canonicalize_url=canonicalizer, now_fn=source_clock)
    gateway = Mock(return_value=[VECTOR.copy()])
    config = load_dedup_config()
    bound = service._bind_catalog_upsert(
        embed_texts=gateway,
        unavailable_errors=(GatewayUnavailable,),
        config=config,
    )
    clock.side_effect = lambda: (trace.append("clock"), NOW)[1]
    gateway.side_effect = lambda *a, **kw: (trace.append("embed"), [VECTOR.copy()])[1]
    publisher.side_effect = lambda db, event: trace.append("queue")
    monkeypatch.setattr(socket, "socket", Mock(side_effect=AssertionError("No network")))
    return SimpleNamespace(
        models=models,
        clock=clock,
        publisher=publisher,
        io=io,
        canonicalizer=canonicalizer,
        source_clock=source_clock,
        gateway=gateway,
        config=config,
        bound=bound,
        trace=trace,
    )


def normalized(env, **changes):
    parent = fixtures._make_valid_orm_activity(env.models)
    payload = {
        name: deepcopy(getattr(parent, name))
        for name in NormalizedActivity.model_fields
        if hasattr(parent, name) and name != "sessions"
    }
    payload.update(
        sessions=[
            dict(
                label="Buổi A",
                start_at=parent.start_at,
                start_has_time=True,
                end_at=parent.end_at,
                location_text="Giảng đường A",
                campus_code="LT",
            ),
            dict(
                label=None,
                start_at=None,
                start_has_time=False,
                end_at=None,
                location_text=None,
                campus_code=None,
            ),
        ],
        needs_user_confirmation=False,
        is_past_event=False,
        is_cancellation_notice=False,
    )
    payload.update(changes)
    return NormalizedActivity.model_validate(payload)


def upsert(db, activity, *, actor=ACTOR, raw=RAW, url=URL, batch=1):
    return service.upsert_from_extraction(db, raw, activity, actor, url, batch_activity_count=batch)


def assert_no_write(env, db):
    assert db.added == [] and not db.flushed
    env.publisher.assert_not_called()


def test_exact_signature_and_export():
    sig = inspect.signature(service.upsert_from_extraction)
    assert list(sig.parameters) == [
        "db",
        "raw_announcement_id",
        "activity",
        "submitter_user_id",
        "source_url",
        "batch_activity_count",
    ]
    assert all(
        p.kind == inspect.Parameter.POSITIONAL_OR_KEYWORD and p.default is inspect.Parameter.empty
        for p in list(sig.parameters.values())[:-1]
    )
    assert sig.parameters["batch_activity_count"].kind == inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["batch_activity_count"].default is None
    assert inspect.get_annotations(service.upsert_from_extraction, eval_str=True) == {
        "db": Session,
        "raw_announcement_id": UUID,
        "activity": NormalizedActivity,
        "submitter_user_id": UUID | None,
        "source_url": str | None,
        "batch_activity_count": int | None,
        "return": UpsertOutcome,
    }
    assert "upsert_from_extraction" in service.__all__


@pytest.mark.parametrize("pending", [True, False])
@pytest.mark.parametrize("actor", [ACTOR, None])
@pytest.mark.parametrize("url", [URL, None])
def test_no_candidate_creates_faithful_rows_and_outcome(env, pending, actor, url):
    activity = normalized(env, needs_user_confirmation=pending, title="  Hội thảo công khai  ")
    original = activity.model_dump(mode="python")
    db = RecordingSession(env)
    result = upsert(db, activity, actor=actor, url=url)
    assert result == UpsertOutcome(
        decision=DuplicateDecision.DIFFERENT,
        activity_id=db.added[0].id,
        created=True,
        status=ActivityStatus.PENDING_CONFIRMATION if pending else ActivityStatus.PUBLISHED,
        candidate_activity_id=None,
        similarity=None,
        changed_fields=[],
        conflicts=[],
        cancellation_conflict=False,
        needs_user_confirmation=pending,
    )
    row = db.added[0]
    assert isinstance(row.id, UUID) and row.created_by == actor
    assert row.confirmed_by is row.confirmed_at is row.reject_reason is row.merged_into_id is None
    assert row.created_at == row.updated_at == row.last_retrieved_at == NOW
    assert row.canonical_url == (URL if url else None)
    assert row.embedding == VECTOR
    assert row.field_sources == {field.value: ValueSource.AI.value for field in ActivityField}
    assert row.revisions == []
    assert not {"is_past_event", "is_cancellation_notice", "needs_user_confirmation"} & set(
        row.__dict__
    )
    # Project actual mapped parent/children using the accepted DTO reader.
    projected = service._activity_dto_from_row(
        row,
        sessions=[service._session_dto_from_row(s) for s in row.sessions],
        source_urls=[URL] if url else [],
        overall_basis=None,
    )
    for name in NormalizedActivity.model_fields.keys() - {
        "sessions",
        "is_past_event",
        "is_cancellation_notice",
        "notice",
        "needs_user_confirmation",
    }:
        assert getattr(projected, name) == getattr(activity, name), name
    assert len(row.sessions) == 2
    assert [s.position for s in row.sessions] == [0, 1]
    for child, expected in zip(row.sessions, activity.sessions, strict=True):
        assert isinstance(child, env.models.ActivitySession)
        assert child.activity_id == row.id and child.activity is row
        for name in NormalizedSession.model_fields:
            assert getattr(child, name) == getattr(expected, name)
    (link,) = row.source_links
    assert isinstance(link, env.models.ActivitySourceLink) and link.activity is row
    assert link.raw_announcement_id == RAW and link.activity_id == row.id
    assert link.url == row.canonical_url and link.first_seen_at == link.last_seen_at == NOW
    assert len({row.id, link.id, *(s.id for s in row.sessions)}) == 4
    assert activity.model_dump(mode="python") == original
    env.clock.assert_called_once_with()
    env.source_clock.assert_not_called()
    if url:
        env.canonicalizer.assert_called_once_with(url)
    else:
        env.canonicalizer.assert_not_called()
    env.gateway.assert_called_once_with(
        [f"{activity.title} — {activity.summary}"], task="similarity"
    )
    assert env.trace == ["clock", "embed", "lock", "candidates", "stage", "flush"] + (
        [] if pending else ["queue"]
    )
    if pending:
        env.publisher.assert_not_called()
    else:
        env.publisher.assert_called_once()
        assert env.publisher.call_args.args == (
            db,
            ActivityPublished(activity_id=row.id, actor_user_id=actor),
        )
        assert env.publisher.call_args.args[1].occurred_at is None


def test_persisted_mutable_payloads_are_detached_and_fresh_per_call(env):
    activity = normalized(env)
    first, second = RecordingSession(env), RecordingSession(env)
    upsert(first, activity)
    upsert(second, activity)
    a, b = first.added[0], second.added[0]
    a.eligibility["cohorts"].append("changed")
    a.explicit_drl[0]["excerpt"] = "changed"
    a.field_sources["title"] = "user"
    a.warnings.append({"changed": True})
    a.field_evidence["title"] = "changed"
    a.sessions[0].label = "changed"
    a.embedding[0] = 0.0
    assert b.eligibility == activity.eligibility.model_dump(mode="json")
    assert b.explicit_drl == [x.model_dump(mode="json") for x in activity.explicit_drl]
    assert b.field_sources["title"] == "ai"
    assert b.sessions[0].label == activity.sessions[0].label
    assert b.embedding == VECTOR
    assert b.warnings == [x.model_dump(mode="json") for x in activity.warnings]
    assert b.field_evidence == activity.field_evidence
    assert a.id != b.id and a.source_links[0].id != b.source_links[0].id
    activity.eligibility.cohorts.append("caller change")
    activity.tags.clear()
    assert "caller change" not in b.eligibility["cohorts"] and b.tags


@pytest.mark.parametrize("summary", [None, "", " "])
def test_public_text_only_embedding_exact_summary(env, summary):
    activity = normalized(env, summary=summary)
    upsert(RecordingSession(env), activity)
    expected = activity.title if summary in (None, "") else f"{activity.title} — {summary}"
    env.gateway.assert_called_once_with([expected], task="similarity")


def test_documented_unavailability_stores_none_and_fallback_order(env):
    env.gateway.side_effect = GatewayUnavailable("test outage")
    db = RecordingSession(env)
    upsert(db, normalized(env))
    assert db.added[0].embedding is None
    sql = str(db.statements[1].compile(dialect=postgresql.dialect()))
    assert "<=>" not in sql and "ORDER BY activities.created_at DESC, activities.id ASC" in sql


def test_lexical_upsert_avoids_gateway_and_vector_order(env, monkeypatch: pytest.MonkeyPatch):
    settings = Settings(_env_file=None, text_embeddings_provider="lexical")
    monkeypatch.setattr(service, "get_settings", lambda: settings)
    db = RecordingSession(env)
    upsert(db, normalized(env))
    env.gateway.assert_not_called()
    assert db.added[0].embedding is None
    assert "<=>" not in str(db.statements[1].compile(dialect=postgresql.dialect()))


@pytest.mark.parametrize(
    "failure", [ValueError("programming"), TypeError("programming"), RuntimeError("unexpected")]
)
def test_gateway_programming_errors_propagate_by_identity(env, failure):
    env.gateway.side_effect = failure
    db = RecordingSession(env)
    with pytest.raises(type(failure)) as caught:
        upsert(db, normalized(env))
    assert caught.value is failure
    assert db.statements == []
    assert_no_write(env, db)


@pytest.mark.parametrize(
    "output",
    [None, [], [[0.0] * 768], [[1.0] * 768], [[float("nan")] * 768], [[1.0]], [tuple(VECTOR)]],
)
def test_invalid_embedding_never_reaches_db(env, output):
    env.gateway.side_effect = None
    env.gateway.return_value = output
    db = RecordingSession(env)
    with pytest.raises((TypeError, ValueError)):
        upsert(db, normalized(env))
    assert db.statements == []
    assert_no_write(env, db)


@pytest.mark.parametrize(
    "status,creator,actor",
    [
        ("published", None, None),
        ("published", uuid4(), ACTOR),
        ("pending_confirmation", ACTOR, ACTOR),
    ],
)
@pytest.mark.parametrize("gateway_unavailable", [False, True])
def test_same_visible_candidate_gates_before_owned_writes(
    env, status, creator, actor, gateway_unavailable
):
    from tests.unit.catalog.test_upsert_same import gated_session

    candidate = fixtures._make_valid_orm_activity(
        env.models, status=status, created_by=creator, canonical_url=URL
    )
    if gateway_unavailable:
        env.gateway.side_effect = GatewayUnavailable("test outage")
    db = gated_session(env, [candidate])
    deleted_rows = []
    added_sessions = []
    db.delete = lambda r: deleted_rows.append(r)
    orig_add = db.add

    def tracking_add(r):
        if isinstance(r, env.models.ActivitySession):
            added_sessions.append(r)
            return
        orig_add(r)

    db.add = tracking_add

    result = upsert(db, normalized(env), actor=actor)
    assert result.decision == DuplicateDecision.SAME
    assert result.created is False
    assert result.activity_id == candidate.id
    assert ActivityField.SESSIONS in result.changed_fields
    assert len(added_sessions) == 2
    if status == "pending_confirmation":
        assert result.status == ActivityStatus.PENDING_CONFIRMATION
        assert result.needs_user_confirmation is True
    else:
        assert result.status == ActivityStatus.PUBLISHED


@pytest.mark.parametrize(
    "candidate,actor",
    [
        (dict(id=uuid4(), status="pending_confirmation", created_by=uuid4()), ACTOR),
        (dict(id=uuid4(), status="pending_confirmation", created_by=None), None),
        (dict(id=uuid4(), status="cancelled", created_by=ACTOR), ACTOR),
        (dict(id=uuid4(), status="rejected", created_by=ACTOR), ACTOR),
        (dict(id="not UUID", status="published", created_by=None), ACTOR),
        (dict(id=uuid4(), status="published", created_by="not UUID"), ACTOR),
        (dict(id=uuid4(), status="published"), ACTOR),
    ],
)
def test_malformed_or_private_candidate_fails_closed(env, candidate, actor):
    db = RecordingSession(env, [candidate])
    with pytest.raises((ValueError, AttributeError)):
        upsert(db, normalized(env), actor=actor)
    assert_no_write(env, db)


def test_expired_candidate_snapshot_does_not_lazy_load(env):
    candidate = fixtures._make_valid_orm_activity(env.models)
    make_transient_to_detached(candidate)
    with Session() as real_session:
        real_session.add(candidate)
        real_session.expire(candidate, ["status"])

        def forbidden(*args):
            pytest.fail("Expired candidate attempted SQL")

        event.listen(real_session, "do_orm_execute", forbidden)
        assert "status" in sa_inspect(candidate).unloaded
        db = RecordingSession(env, [candidate])
        with pytest.raises(ValueError, match="loaded attributes"):
            upsert(db, normalized(env))
        assert_no_write(env, db)


def test_legacy_notice_without_target_never_embeds_or_writes(env):
    class EmptyNoticeSession(RecordingSession):
        def scalars(self, statement):
            self.statements.append(statement)
            return write.Rows([])

    db = EmptyNoticeSession(env)
    with pytest.raises(service.NoticeTargetNotFoundError):
        upsert(db, normalized(env, is_cancellation_notice=True))
    assert env.trace == ["clock"]
    assert len(db.statements) == 1
    env.gateway.assert_not_called()
    assert_no_write(env, db)


@pytest.mark.parametrize("binding", ["_read_runtime", "_source_io", "_mutation_io", "_upsert_io"])
def test_missing_bindings_fail_closed(env, monkeypatch, binding):
    monkeypatch.setattr(service, binding, None)
    db = RecordingSession(env)
    with pytest.raises(RuntimeError, match="M1 platform binding"):
        upsert(db, normalized(env))
    assert env.trace == [] and db.statements == []
    assert_no_write(env, db)


class ProgrammingSubclass(ValueError):
    pass


class InterruptSubclass(BaseException):
    pass


@pytest.mark.parametrize(
    "types",
    [
        (),
        (Exception,),
        (BaseException,),
        (KeyboardInterrupt,),
        (ValueError,),
        (ProgrammingSubclass,),
        (InterruptSubclass,),
        (42,),
        [GatewayUnavailable],
    ],
)
def test_binding_rejects_unsafe_catch_types_before_processing(env, monkeypatch, types):
    monkeypatch.setattr(service, "_upsert_io", None)
    with pytest.raises((TypeError, ValueError)):
        service._bind_catalog_upsert(
            embed_texts=env.gateway, unavailable_errors=types, config=env.config
        )
    assert env.trace == []
    env.gateway.assert_not_called()


def test_binding_is_idempotent_and_conflicting_rebind_fails(env):
    assert (
        service._bind_catalog_upsert(
            embed_texts=env.gateway, unavailable_errors=(GatewayUnavailable,), config=env.config
        )
        is env.bound
    )
    with pytest.raises(RuntimeError, match="bound differently"):
        service._bind_catalog_upsert(
            embed_texts=Mock(), unavailable_errors=(GatewayUnavailable,), config=env.config
        )


@pytest.mark.parametrize(
    "arguments",
    [dict(raw=str(RAW)), dict(raw=None), dict(actor=str(ACTOR)), dict(actor=False), dict(url=42)],
)
def test_invalid_boundary_types_before_io(env, arguments):
    db = RecordingSession(env)
    with pytest.raises(TypeError):
        upsert(db, normalized(env), **arguments)
    assert env.trace == [] and db.statements == []
    assert_no_write(env, db)


@pytest.mark.parametrize(
    "changes,field",
    [
        ({"title": "  "}, "title"),
        ({"title": None}, "title"),
        ({"start_at": NOW.replace(tzinfo=None)}, "start"),
        ({"start_at": NOW.astimezone(timezone(timedelta(hours=7)))}, "start"),
        ({"start_has_time": "false"}, "start"),
        ({"start_has_time": None}, "start"),
        ({"start_at": NOW, "start_has_time": False}, "start"),
        ({"end_at": NOW - timedelta(days=100)}, "end"),
        ({"registration_deadline": NOW.replace(tzinfo=None)}, "registration_deadline"),
        ({"is_cancellation_notice": "true"}, None),
        ({"needs_user_confirmation": 1}, None),
        ({"is_past_event": 0}, None),
        ({"year_inferred": None}, None),
        ({"sessions": ["bad"]}, "sessions"),
        ({"tags": ["invented"]}, "tags"),
    ],
)
def test_invalid_corrupted_dto_before_io(env, changes, field):
    activity = normalized(env).model_copy(update=changes)
    db = RecordingSession(env)
    with pytest.raises(write.SimulatedValidation) as caught:
        upsert(db, activity)
    if field:
        assert field in caught.value.details
    assert caught.value.message_vi and env.trace == [] and db.statements == []
    env.canonicalizer.assert_not_called()
    assert_no_write(env, db)


@pytest.mark.parametrize(
    "corruption,field",
    [
        ("session_time", "sessions"),
        ("session_date_only", "sessions"),
        ("session_chronology", "sessions"),
        ("session_flag", "sessions"),
        ("eligibility", "eligibility"),
        ("points", "explicit_drl"),
        ("warning", None),
        ("evidence", None),
    ],
)
def test_nested_mutation_revalidated_before_io(env, corruption, field):
    activity = normalized(env)
    if corruption == "session_time":
        activity.sessions[0] = activity.sessions[0].model_copy(
            update={"start_at": NOW.replace(tzinfo=None)}
        )
    elif corruption == "session_date_only":
        activity.sessions[0] = activity.sessions[0].model_copy(update={"start_has_time": False})
    elif corruption == "session_chronology":
        activity.sessions[0] = activity.sessions[0].model_copy(
            update={"end_at": NOW - timedelta(days=100)}
        )
    elif corruption == "session_flag":
        activity.sessions[0] = activity.sessions[0].model_copy(update={"start_has_time": "false"})
    elif corruption == "eligibility":
        activity.eligibility.faculty_codes.append(42)
    elif corruption == "points":
        activity.explicit_drl[0] = activity.explicit_drl[0].model_copy(
            update={"points_min": float("nan")}
        )
    elif corruption == "warning":
        activity.warnings.append("not a warning")
    else:
        activity.field_evidence[ActivityField.TITLE] = None
    db = RecordingSession(env)
    with pytest.raises(write.SimulatedValidation) as caught:
        upsert(db, activity)
    if field:
        assert field in caught.value.details
    assert env.trace == [] and db.statements == []
    assert_no_write(env, db)


@pytest.mark.parametrize("stage", [1, 2, "flush", "publisher"])
def test_db_flush_publisher_errors_keep_identity_and_caller_transaction(env, stage):
    error = RuntimeError("simulated boundary failure")
    db = RecordingSession(env, fail_at=stage, error=error)
    if stage == "publisher":
        env.publisher.side_effect = error
    with pytest.raises(RuntimeError) as caught:
        upsert(db, normalized(env))
    assert caught.value is error
    if stage != "publisher":
        env.publisher.assert_not_called()
    if isinstance(stage, int):
        assert_no_write(env, db)
    else:
        # A scripted flush failure does NOT prove rollback; the caller must roll back.
        assert len(db.added) == 1


@pytest.mark.parametrize(
    "clock_value", [None, NOW.replace(tzinfo=None), NOW.astimezone(timezone(timedelta(hours=7)))]
)
def test_invalid_clock_does_not_reach_gateway_or_db(env, clock_value):
    env.clock.side_effect = None
    env.clock.return_value = clock_value
    db = RecordingSession(env)
    with pytest.raises((TypeError, ValueError)):
        upsert(db, normalized(env))
    env.gateway.assert_not_called()
    assert db.statements == []
    assert_no_write(env, db)


@pytest.mark.parametrize("url", [None, "", 42])
def test_invalid_canonicalizer_result_fails_before_clock(env, url):
    env.canonicalizer.return_value = url
    with pytest.raises(TypeError):
        upsert(RecordingSession(env), normalized(env))
    assert env.trace == []


def test_lock_deterministic_signed_int64_and_equivalent_keys_across_processes():
    day = datetime(2026, 11, 20, 17, tzinfo=UTC)
    expected = _creation_lock_key(None, " Hội   Thảo ", day)
    assert expected == _creation_lock_key(None, "hội thảo", day + timedelta(hours=1))
    assert expected == _creation_lock_key(None, unicodedata.normalize("NFD", "hội thảo"), day)
    assert expected != _creation_lock_key(None, "hội thảo", day - timedelta(hours=1))
    assert expected != _creation_lock_key(None, "hội thảo", None)
    assert _creation_lock_key(URL, "A", day) == _creation_lock_key(URL, "B", None)
    assert _creation_lock_key(URL, "A", day) != _creation_lock_key(URL + "/2", "A", day)
    code = (
        "from app.modules.catalog.upsert import _creation_lock_key; "
        "from datetime import datetime, UTC; "
        "print(_creation_lock_key(None, ' Hội   Thảo ', datetime(2026,11,20,17,tzinfo=UTC)))"
    )
    for _ in range(2):
        actual = int(subprocess.check_output([sys.executable, "-c", code], text=True))
        assert actual == expected and -(2**63) <= actual < 2**63


def eval_ast(node, values):
    """SQL three-valued evaluator of executed expressions, not copied predicates."""
    if isinstance(node, Grouping):
        return eval_ast(node.element, values)
    if isinstance(node, BindParameter):
        return node.value
    if isinstance(node, Null):
        return None
    if isinstance(node, (ClauseList, ExpressionClauseList)) and not isinstance(
        node, BooleanClauseList
    ):
        return [eval_ast(c, values) for c in node.clauses]
    if isinstance(node, BooleanClauseList):
        vals = [eval_ast(c, values) for c in node.clauses]
        if node.operator is operator.and_:
            return False if False in vals else None if None in vals else True
        if node.operator is operator.or_:
            return True if True in vals else None if None in vals else False
        raise AssertionError(node.operator)
    if isinstance(node, BinaryExpression):
        left, right = eval_ast(node.left, values), eval_ast(node.right, values)
        if node.operator is is_:
            return left is right
        if left is None or right is None:
            return None
        if node.operator is between_op:
            return right[0] <= left <= right[1]
        if node.operator is in_op:
            return left in right
        if node.operator in (operator.eq, operator.gt):
            return node.operator(left, right)
        raise AssertionError(node.operator)
    if getattr(node, "table", None) is not None:
        assert node.table.name == "activities"
        return values[node.key]
    raise AssertionError(type(node))


@pytest.mark.parametrize("actor", [ACTOR, None])
@pytest.mark.parametrize("known_start", [True, False])
@pytest.mark.parametrize("url", [URL, None])
def test_executed_candidate_sql_visibility_blocking_order_limit_and_mutation(
    env, actor, known_start, url
):
    activity = normalized(env)
    if not known_start:
        activity = activity.model_copy(
            update={"start_at": None, "end_at": None, "start_has_time": False}
        )
    db = RecordingSession(env)
    upsert(db, activity, actor=actor, url=url)
    lock, query = db.statements
    compiled_lock = lock.compile(dialect=postgresql.dialect())
    key_param = list(lock.selected_columns)[0].clauses.clauses[0]
    assert isinstance(key_param.type, BigInteger)
    assert compiled_lock.params == {
        "catalog_lock_key": _creation_lock_key(url, activity.title, activity.start_at)
    }
    assert "xact_lock" in str(compiled_lock) and "unlock" not in str(compiled_lock)
    assert query._limit_clause.value == env.config.blocking.max_candidates
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert "<=>" in sql and "ASC NULLS LAST" in sql
    assert "activities.embedding" in sql.split("FROM")[0]
    cutoff = NOW - timedelta(days=env.config.blocking.unknown_date_created_within_days)
    window = timedelta(days=env.config.blocking.date_window_days)
    dates = (
        [
            None,
            activity.start_at,
            activity.start_at - window,
            activity.start_at + window,
            activity.start_at + window + timedelta(microseconds=1),
            NOW - timedelta(days=100),
        ]
        if known_start
        else [None, NOW]
    )
    witnesses = 0
    clauses = list(query.whereclause.clauses)
    mutant = or_(*clauses)
    for status, creator, stored_start, created, stored_url in itertools.product(
        ActivityStatus,
        [ACTOR, uuid4(), None],
        dates,
        [cutoff, cutoff + timedelta(seconds=1)],
        [URL, None],
    ):
        visible = status in (ActivityStatus.PUBLISHED, ActivityStatus.PENDING_REVIEW) or (
            status == ActivityStatus.PENDING_CONFIRMATION and actor is not None and actor == creator
        )
        date_match = (
            known_start
            and stored_start is not None
            and abs(stored_start - activity.start_at)
            <= timedelta(days=env.config.blocking.date_window_days)
        )
        blocked = (
            (url is not None and stored_url == url)
            or date_match
            or (stored_start is None and created > cutoff)
        )
        values = dict(
            status=status.value,
            created_by=creator,
            start_at=stored_start,
            created_at=created,
            canonical_url=stored_url,
        )
        expected = bool(visible and blocked)
        assert (eval_ast(query.whereclause, values) is True) == expected
        witnesses += (eval_ast(mutant, values) is True) != expected
    assert witnesses > 0, "Matrix must detect production outer AND changed to OR"


def test_date_only_and_unknown_facts_preserved_without_inference(env):
    midnight = fixtures.VALID_VN_DATE_ONLY_UTC
    activity = normalized(
        env,
        start_at=midnight,
        start_has_time=False,
        end_at=None,
        sessions=[
            NormalizedSession(
                label=None,
                start_at=midnight,
                start_has_time=False,
                end_at=None,
                location_text=None,
                campus_code=None,
            )
        ],
        is_past_event=True,
    )
    db = RecordingSession(env)
    result = upsert(db, activity)
    row = db.added[0]
    assert row.start_at == midnight and row.end_at is None and row.start_has_time is False
    assert row.sessions[0].start_at == midnight and row.sessions[0].end_at is None
    assert result.status == ActivityStatus.PUBLISHED  # flag creates no new rule


def test_real_session_cascades_only_owned_parent_session_and_source_rows(env):
    db = RecordingSession(env)
    upsert(db, normalized(env))
    parent = db.added[0]
    with Session() as real_session:
        real_session.add(parent)  # actual UOW staging, no engine and no SQL
        assert set(real_session.new) == {parent, *parent.sessions, *parent.source_links}
        assert {sa_inspect(row).mapper.local_table.name for row in real_session.new} == {
            "activities",
            "activity_sessions",
            "activity_source_links",
        }
        assert not any(isinstance(row, env.models.ActivityRevision) for row in real_session.new)


@pytest.mark.parametrize("attribute", ["title", "sessions"])
def test_missing_constructed_fields_become_injected_validation_errors(env, attribute):
    activity = normalized(env)
    del activity.__dict__[attribute]
    db = RecordingSession(env)
    with pytest.raises(write.SimulatedValidation) as caught:
        upsert(db, activity)
    assert ("title" if attribute == "title" else "sessions") in caught.value.details
    assert env.trace == [] and db.statements == []


def test_nested_constructed_missing_field_is_revalidated(env):
    activity = normalized(env)
    del activity.sessions[0].__dict__["start_has_time"]
    with pytest.raises(write.SimulatedValidation) as caught:
        upsert(RecordingSession(env), activity)
    assert "sessions" in caught.value.details and env.trace == []


@pytest.mark.parametrize("stage", ["canonicalizer", "clock"])
def test_platform_adapter_errors_propagate_unchanged_before_db(env, stage):
    error = ValueError("simulated platform failure")
    adapter = env.canonicalizer if stage == "canonicalizer" else env.clock
    adapter.side_effect = error
    db = RecordingSession(env)
    with pytest.raises(ValueError) as caught:
        upsert(db, normalized(env))
    assert caught.value is error
    assert db.statements == []
    env.gateway.assert_not_called()
    assert_no_write(env, db)


def test_real_result_mapping_candidate_gate_and_detached_candidate_loadedness(env):
    from tests.unit.catalog.test_upsert_same import gated_session

    candidate = fixtures._make_valid_orm_activity(env.models, canonical_url=URL)
    make_transient_to_detached(candidate)
    db = gated_session(env, [candidate])
    db.delete = lambda r: None
    orig_add = db.add
    db.add = lambda r: None if isinstance(r, env.models.ActivitySession) else orig_add(r)
    result = upsert(db, normalized(env))
    assert result.decision == DuplicateDecision.SAME
    assert result.created is False

    # The actual expanded SQL result path supplies the selected feature mapping.
    mapped = SimpleNamespace(
        _mapping={name: getattr(candidate, name) for name in _CANDIDATE_COLUMNS}
    )
    db2 = gated_session(env, [mapped])
    db2.delete = lambda r: None
    orig_add2 = db2.add
    db2.add = lambda r: None if isinstance(r, env.models.ActivitySession) else orig_add2(r)
    result2 = upsert(db2, normalized(env))
    assert result2.decision == DuplicateDecision.SAME
    assert result2.created is False


def test_no_candidate_query_does_not_require_view_or_shared_factories(env):
    assert service._read_runtime.use_drl_filter_view is False
    assert service._read_runtime.now_fn is None
    assert service._read_runtime.validation_error_factory is None
    assert service._mutation_io.invalid_state_error_factory is None
    upsert(RecordingSession(env), normalized(env))


@pytest.mark.parametrize("activity", [None, {}, "public text"])
def test_non_dto_input_is_programmer_type_error_before_io(env, activity):
    db = RecordingSession(env)
    with pytest.raises(TypeError, match="NormalizedActivity"):
        upsert(db, activity)
    assert env.trace == [] and db.statements == []


def test_bound_config_is_required_and_not_read_at_call_time(env, monkeypatch):
    monkeypatch.setattr(service, "_upsert_io", None)
    with pytest.raises(TypeError, match="DedupConfig"):
        service._bind_catalog_upsert(
            embed_texts=env.gateway, unavailable_errors=(GatewayUnavailable,), config={}
        )
    monkeypatch.setattr(service, "_upsert_io", env.bound)
    monkeypatch.setattr("builtins.open", Mock(side_effect=AssertionError("No per-call config IO")))
    upsert(RecordingSession(env), normalized(env))
