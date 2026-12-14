"""Candidate upsert capability: real scorer/ORM/SQL with scripted DB execution.

No live PostgreSQL, production M1 gateway or after-commit delivery is exercised.
"""

from __future__ import annotations

import inspect
import math
from array import array
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from pgvector import Vector as DriverVector
from pgvector.sqlalchemy import Vector
from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, make_transient_to_detached

from app.contracts.activity import DedupFeatures, UpsertOutcome
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    DuplicateDecision,
    RevisionReason,
    ValueSource,
)
from app.contracts.events import ActivityChanged
from app.modules.catalog import dedup, service
from app.modules.catalog.upsert import (
    _CANDIDATE_COLUMNS,
    _CANDIDATE_SESSION_COLUMNS,
    _baseline_dates_disjoint,
    _candidate_features,
    _stored_candidate_vector,
)
from tests.unit.catalog import test_upsert_service as base

# Reuse the explicit platform test ports and operation-forbidding scripted Session.
env = base.env
VECTOR = base.VECTOR
OTHER_URL = "https://public.example/different-source"
POSSIBLE_VECTOR = [0.5, math.sqrt(0.75)] + [0.0] * 766
ORTHOGONAL_VECTOR = [0.0, 1.0] + [0.0] * 766
LOW_ID = UUID(int=1)
HIGH_ID = UUID(int=2)


def candidate(env, **changes):
    return base.fixtures._make_valid_orm_activity(
        env.models,
        **dict(dict(canonical_url=OTHER_URL, embedding=POSSIBLE_VECTOR.copy()), **changes),
    )


def snapshot(row):
    return {name: deepcopy(getattr(row, name)) for name in _CANDIDATE_COLUMNS}


def session(env, parent, **changes):
    return base.fixtures._make_valid_orm_session(env.models, parent.id, **changes)


def observe_real_scorer(monkeypatch):
    calls = []
    real = service._similarity_with_config

    def observed(a, b, config):
        result = real(a, b, config)
        calls.append((deepcopy(a), deepcopy(b), result.breakdown))
        return result

    monkeypatch.setattr(service, "_similarity_with_config", observed)
    return calls


def assert_creation(env, db, result, *, decision, pending, best=None, similarity=None):
    (row,) = db.added
    assert db.flushed
    assert result == UpsertOutcome(
        decision=decision,
        activity_id=row.id,
        created=True,
        status=ActivityStatus.PENDING_CONFIRMATION if pending else ActivityStatus.PUBLISHED,
        candidate_activity_id=best if decision == DuplicateDecision.POSSIBLE else None,
        similarity=similarity,
        changed_fields=[],
        conflicts=[],
        cancellation_conflict=False,
        needs_user_confirmation=pending,
    )
    assert row.revisions == []
    assert row.field_sources == {field.value: ValueSource.AI.value for field in ActivityField}
    assert env.trace == ["clock", "embed", "lock", "candidates", "sessions", "stage", "flush"] + (
        [] if pending else ["queue"]
    )
    if pending:
        env.publisher.assert_not_called()
    else:
        env.publisher.assert_called_once_with(
            db, base.ActivityPublished(activity_id=row.id, actor_user_id=base.ACTOR)
        )
    env.gateway.assert_called_once()
    env.clock.assert_called_once()
    env.canonicalizer.assert_called_once_with(base.URL)
    return row


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("pending", [False, True])
def test_possible_ranks_every_candidate_not_first_and_preserves_full_input(
    env, monkeypatch, reverse, pending
):
    activity = base.normalized(env, needs_user_confirmation=pending)
    before = activity.model_dump(mode="python")
    weak = candidate(env, title="zzzz", embedding=ORTHOGONAL_VECTOR.copy(), organizer=None)
    best = candidate(env)
    originals = [snapshot(weak), snapshot(best)]
    calls = observe_real_scorer(monkeypatch)
    db = base.RecordingSession(env, [best, weak] if reverse else [weak, best])
    result = base.upsert(db, activity)
    expected = dedup._similarity_with_config(
        service.dedup_features(activity, VECTOR, base.URL),
        _candidate_features(snapshot(best), []),
        env.config,
    ).breakdown
    assert expected.total == pytest.approx(0.725)
    assert len(calls) == 2 and {call[1].activity_id for call in calls} == {weak.id, best.id}
    assert all(call[0].activity_id is None for call in calls)
    row = assert_creation(
        env,
        db,
        result,
        decision=DuplicateDecision.POSSIBLE,
        pending=True,
        best=best.id,
        similarity=expected,
    )
    assert [snapshot(weak), snapshot(best)] == originals
    assert activity.model_dump(mode="python") == before
    projected = service._activity_dto_from_row(
        row,
        sessions=[service._session_dto_from_row(s) for s in row.sessions],
        source_urls=[base.URL],
        overall_basis=None,
    )
    for name in type(activity).model_fields.keys() - {
        "sessions",
        "needs_user_confirmation",
        "is_past_event",
        "is_cancellation_notice",
        "notice",
    }:
        assert getattr(projected, name) == getattr(activity, name), name
    for actual, wanted in zip(row.sessions, activity.sessions, strict=True):
        for name in type(wanted).model_fields:
            assert getattr(actual, name) == getattr(wanted, name)
    assert row.source_links[0].raw_announcement_id == base.RAW
    assert row.source_links[0].url == base.URL
    row.eligibility["cohorts"].append("detached")
    assert activity.model_dump(mode="python") == before


@pytest.mark.parametrize("reverse", [False, True])
def test_possible_tie_uses_uuid_ascending_independent_of_query_order(env, reverse):
    small, big = candidate(env, id=LOW_ID), candidate(env, id=HIGH_ID)
    db = base.RecordingSession(env, [big, small] if reverse else [small, big])
    result = base.upsert(db, base.normalized(env))
    assert result.decision == DuplicateDecision.POSSIBLE
    assert result.candidate_activity_id == LOW_ID
    assert len(db.statements) == 3


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("missing", [False, True])
def test_best_candidate_uses_fallback_only_when_semantic_is_unavailable(
    env, monkeypatch, pending, missing
):
    if missing:

        def unavailable(*args, **kwargs):
            env.trace.append("embed")
            raise base.GatewayUnavailable("test only")

        env.gateway.side_effect = unavailable
    activity = base.normalized(env, needs_user_confirmation=pending)
    weak = candidate(
        env,
        title="zzzz",
        organizer=None,
        location_text=None,
        campus_code=None,
        online_platform=None,
        embedding=ORTHOGONAL_VECTOR.copy(),
    )
    best = candidate(env, embedding=ORTHOGONAL_VECTOR.copy())
    calls = observe_real_scorer(monkeypatch)
    db = base.RecordingSession(env, [weak, best])
    result = base.upsert(db, activity)
    assert len(calls) == 2
    breakdown = next(c[2] for c in calls if c[1].activity_id == best.id)
    assert breakdown.total == pytest.approx(0.55)
    if missing:
        assert result.similarity.total == pytest.approx(0.55 / 0.65)
        assert_creation(
            env,
            db,
            result,
            decision=DuplicateDecision.POSSIBLE,
            pending=True,
            best=best.id,
            similarity=result.similarity,
        )
    else:
        assert_creation(
            env,
            db,
            result,
            decision=DuplicateDecision.DIFFERENT,
            pending=pending,
            similarity=breakdown,
        )
    assert db.added[0].embedding == (None if missing else VECTOR)


@pytest.mark.parametrize("which", [0, 1, 2])
def test_any_same_pair_gates_after_all_scored_even_below_best_total(env, monkeypatch, which):
    # URL shortcut SAME has a lower score than the non-URL POSSIBLE candidate.
    same = candidate(
        env,
        canonical_url=base.URL,
        title="zzzz",
        organizer=None,
        location_text=None,
        campus_code=None,
        embedding=None,
    )
    possible = candidate(env)
    low = candidate(env, title="qqqq", embedding=ORTHOGONAL_VECTOR.copy())
    parents = [possible, low]
    parents.insert(which, same)
    calls = observe_real_scorer(monkeypatch)
    from tests.unit.catalog.test_upsert_same import SameSession, target

    db = SameSession(env, parents, target_row=target(env, **snapshot(same)), children=same.sessions)
    result = base.upsert(db, base.normalized(env))
    assert len(calls) == 4
    candidate_calls = calls[:3]
    assert next(c[2].total for c in candidate_calls if c[1].activity_id == same.id) < 0.725
    assert result.decision == DuplicateDecision.SAME
    assert result.activity_id == same.id
    assert result.created is False
    assert result.status == ActivityStatus.PUBLISHED


def test_high_score_same_non_url_fills_empty_sessions(env):
    from tests.unit.catalog.test_upsert_same import gated_session

    db = gated_session(env, [candidate(env, embedding=VECTOR.copy())])
    result = base.upsert(db, base.normalized(env))
    assert result.decision == DuplicateDecision.SAME
    assert result.created is False
    assert result.status == ActivityStatus.PUBLISHED
    assert ActivityField.SESSIONS in result.changed_fields
    assert result.conflicts == []


def test_missing_semantic_uses_b02_without_enabling_b01(env, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("Sandbox policy must stay isolated"))
    monkeypatch.setattr(dedup, "_decide_with_policy", forbidden)
    env.gateway.side_effect = base.GatewayUnavailable("test only")
    parent = candidate(env, embedding=None)
    db = base.RecordingSession(env, [parent])
    result = base.upsert(db, base.normalized(env))
    assert result.similarity.semantic == 0
    assert result.similarity.total == pytest.approx(0.55 / 0.65)
    assert result.decision == DuplicateDecision.POSSIBLE
    forbidden.assert_not_called()


def test_uses_explicitly_bound_config_for_score_and_decision(env, monkeypatch):
    custom = replace(env.config, thresholds=replace(env.config.thresholds, possible=0.74))
    monkeypatch.setattr(service, "_upsert_io", replace(env.bound, config=custom))
    db = base.RecordingSession(env, [candidate(env)])
    result = base.upsert(db, base.normalized(env))
    assert result.similarity.total == pytest.approx(0.725)
    assert result.decision == DuplicateDecision.DIFFERENT


def features(*, start=None, end=None, sessions=()):
    return DedupFeatures(
        activity_id=None,
        title="test",
        summary=None,
        organizer=None,
        start_at=start,
        end_at=end,
        session_starts=list(sessions),
        location_text=None,
        campus_code=None,
        online_platform=None,
        canonical_url=None,
        embedding=None,
    )


DAY = datetime(2026, 11, 20, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    "offset,expected", [(0, False), (1, False), (-1, False), (2, True), (-2, True), (7, True)]
)
def test_disjoint_local_day_boundary(offset, expected):
    assert (
        _baseline_dates_disjoint(features(start=DAY), features(start=DAY + timedelta(days=offset)))
        is expected
    )


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (features(), features(start=DAY), False),
        (features(end=DAY), features(start=DAY), False),
        (
            features(sessions=[DAY, DAY + timedelta(days=10)]),
            features(start=DAY + timedelta(days=11)),
            False,
        ),
        (features(sessions=[DAY, DAY]), features(start=DAY + timedelta(days=2)), True),
        (features(start=DAY, sessions=[DAY + timedelta(days=5)]), features(start=DAY), True),
        (
            features(start=DAY, end=DAY + timedelta(days=10), sessions=[DAY]),
            features(start=DAY + timedelta(days=5), end=DAY + timedelta(days=6)),
            False,
        ),
        (
            features(start=DAY, end=DAY + timedelta(days=2)),
            features(start=DAY + timedelta(days=2), end=DAY + timedelta(days=3)),
            True,
        ),
        # UTC days differ by 2; Vietnam days differ by 1, so compatible.
        (features(start=DAY.replace(hour=18)), features(start=DAY + timedelta(days=2)), False),
        # UTC days differ by 1; Vietnam days differ by 2, so disjoint.
        (
            features(start=DAY.replace(hour=16)),
            features(start=(DAY + timedelta(days=1)).replace(hour=18)),
            True,
        ),
    ],
)
def test_disjoint_sessions_unknown_range_overlap_and_local_midnight(a, b, expected):
    assert _baseline_dates_disjoint(a, b) is expected
    assert _baseline_dates_disjoint(b, a) is expected


@pytest.mark.parametrize("days,gate", [(0, True), (1, True), (2, False)])
def test_actual_upsert_date_guard_does_not_confuse_adjacent_with_disjoint(env, days, gate):
    from tests.unit.catalog.test_upsert_same import gated_session

    activity = base.normalized(env, sessions=[])
    parent = candidate(
        env,
        canonical_url=base.URL,
        start_at=activity.start_at + timedelta(days=days),
        end_at=activity.end_at + timedelta(days=days),
    )
    db = gated_session(env, [parent]) if gate else base.RecordingSession(env, [parent])
    if gate and days == 0:
        result = base.upsert(db, activity)
        assert result.decision == DuplicateDecision.SAME and not result.created
        assert result.similarity.date == 1 and db.flushed and not db.added
    elif gate:
        _assert_date_refetch(env, db, activity, date_score=0, change_end=True)
    else:
        result = base.upsert(db, activity)
        assert result.decision != DuplicateDecision.SAME
        assert result.similarity.date == 0
        assert db.flushed


def test_bulk_session_query_scope_order_duplicate_starts_and_unknowns(env, monkeypatch):
    parents = [candidate(env, id=LOW_ID), candidate(env, id=HIGH_ID)]
    children = [
        session(env, parents[0], position=3, start_at=DAY, end_at=None),
        session(env, parents[0], position=0, start_at=DAY + timedelta(days=4), end_at=None),
        session(env, parents[0], position=2, start_at=None, end_at=None, start_has_time=False),
        session(env, parents[0], position=4, start_at=DAY, end_at=None),
        session(env, parents[1], position=0, start_at=None, end_at=None),
    ]
    calls = observe_real_scorer(monkeypatch)
    db = base.RecordingSession(env, parents, sessions=list(reversed(children)))
    base.upsert(db, base.normalized(env))
    assert len(db.statements) == 3
    query = db.statements[2]
    assert set(query.whereclause.right.value) == {LOW_ID, HIGH_ID}
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert "activity_sessions.activity_id IN" in sql
    assert (
        "ORDER BY activity_sessions.activity_id, activity_sessions.position, activity_sessions.id"
        in sql
    )
    assert tuple(c.key for c in query.selected_columns) == _CANDIDATE_SESSION_COLUMNS
    observed = {c[1].activity_id: c[1] for c in calls}
    assert observed[LOW_ID].session_starts == [DAY + timedelta(days=4), DAY, DAY]
    assert observed[HIGH_ID].session_starts == []
    assert observed[LOW_ID].start_at == parents[0].start_at
    assert observed[LOW_ID].end_at == parents[0].end_at


@pytest.mark.parametrize(
    "status,owner,actor,accepted",
    [
        ("published", None, None, True),
        ("published", uuid4(), base.ACTOR, True),
        ("pending_confirmation", base.ACTOR, base.ACTOR, True),
        ("pending_confirmation", uuid4(), base.ACTOR, False),
        ("pending_confirmation", None, None, False),
        ("cancelled", base.ACTOR, base.ACTOR, False),
        ("draft", base.ACTOR, base.ACTOR, False),
        ("rejected", base.ACTOR, base.ACTOR, False),
    ],
)
def test_parent_visibility_recheck_before_any_children(env, status, owner, actor, accepted):
    db = base.RecordingSession(env, [candidate(env, status=status, created_by=owner)])
    if accepted:
        result = base.upsert(db, base.normalized(env), actor=actor)
        assert result.decision == DuplicateDecision.POSSIBLE and len(db.statements) == 3
    else:
        with pytest.raises(ValueError, match="visibility"):
            base.upsert(db, base.normalized(env), actor=actor)
        assert len(db.statements) == 2
        base.assert_no_write(env, db)


@pytest.mark.parametrize(
    "bad",
    ["duplicate", "last_private", "missing_id", "string_id", "invalid_owner", "invalid_status"],
)
def test_all_parent_identities_validated_before_children(env, bad):
    first = candidate(env, id=LOW_ID)
    second = snapshot(candidate(env, id=HIGH_ID))
    if bad == "duplicate":
        second["id"] = LOW_ID
    elif bad == "last_private":
        second.update(status="pending_confirmation", created_by=uuid4())
    elif bad == "missing_id":
        del second["id"]
    elif bad == "string_id":
        second["id"] = str(HIGH_ID)
    elif bad == "invalid_owner":
        second["created_by"] = str(base.ACTOR)
    else:
        second["status"] = 1
    db = base.RecordingSession(env, [first, second])
    with pytest.raises((ValueError, AttributeError)):
        base.upsert(db, base.normalized(env))
    assert len(db.statements) == 2
    base.assert_no_write(env, db)


@pytest.mark.parametrize("attribute", _CANDIDATE_COLUMNS)
def test_real_parent_expiration_never_issues_hidden_sql(env, attribute):
    parent = candidate(env)
    make_transient_to_detached(parent)
    with Session() as real:
        real.add(parent)
        real.expire(parent, [attribute])
        event.listen(real, "do_orm_execute", lambda *args: pytest.fail("Hidden expired SQL"))
        assert attribute in sa_inspect(parent).unloaded
        db = base.RecordingSession(env, [parent])
        with pytest.raises(ValueError, match="loaded attributes"):
            base.upsert(db, base.normalized(env))
        assert len(db.statements) == 2
        base.assert_no_write(env, db)


@pytest.mark.parametrize(
    "changes",
    [
        {"title": " "},
        {"title": None},
        {"title": 1},
        {"summary": 1},
        {"organizer": []},
        {"location_text": 1},
        {"campus_code": False},
        {"online_platform": []},
        {"canonical_url": 1},
        {"start_at": "2026-11-20"},
        {"start_at": DAY.replace(tzinfo=None)},
        {"start_has_time": "true"},
        {"start_has_time": None},
        {"start_has_time": False, "start_at": DAY},
        {"end_at": "tomorrow"},
        {"end_at": DAY.replace(tzinfo=None)},
        {"embedding": []},
        {"embedding": [0.0] * 768},
        {"embedding": [float("nan")] * 768},
        {"embedding": [float("inf")] * 768},
        {"embedding": [True] * 768},
        {"embedding": [1e39] * 768},
        {"embedding": [1e-100] * 768},
        {"embedding": "vector"},
    ],
)
def test_bad_feature_projection_fails_before_children_and_writes(env, changes):
    parent = snapshot(candidate(env))
    parent.update(changes)
    db = base.RecordingSession(env, [parent])
    with pytest.raises((ValueError, TypeError)):
        base.upsert(db, base.normalized(env))
    assert len(db.statements) == 2
    base.assert_no_write(env, db)


@pytest.mark.parametrize("attribute", _CANDIDATE_COLUMNS)
def test_required_nullable_feature_is_not_defaulted_when_missing(env, attribute):
    parent = snapshot(candidate(env))
    del parent[attribute]
    db = base.RecordingSession(env, [parent])
    with pytest.raises(AttributeError):
        base.upsert(db, base.normalized(env))
    assert len(db.statements) == 2
    base.assert_no_write(env, db)


@pytest.mark.parametrize(
    "changes",
    [
        {"activity_id": uuid4()},
        {"activity_id": str(LOW_ID)},
        {"id": "bad"},
        {"position": -1},
        {"position": True},
        {"position": "1"},
        {"start_at": DAY.replace(tzinfo=None)},
        {"start_at": "tomorrow"},
        {"start_at": DAY, "start_has_time": False},
        {"start_has_time": None},
    ],
)
def test_bad_or_misowned_child_rejected_before_staging(env, changes):
    parent = candidate(env)
    child = session(env, parent)
    payload = {name: getattr(child, name) for name in _CANDIDATE_SESSION_COLUMNS}
    payload.update(changes)
    db = base.RecordingSession(env, [parent], sessions=[payload])
    with pytest.raises((ValueError, TypeError)):
        base.upsert(db, base.normalized(env))
    assert len(db.statements) == 3
    base.assert_no_write(env, db)


@pytest.mark.parametrize("attribute", _CANDIDATE_SESSION_COLUMNS)
def test_expired_child_is_not_lazy_loaded(env, attribute):
    parent = candidate(env)
    child = session(env, parent)
    make_transient_to_detached(child)
    with Session() as real:
        real.add(child)
        real.expire(child, [attribute])
        event.listen(real, "do_orm_execute", lambda *args: pytest.fail("Hidden child SQL"))
        db = base.RecordingSession(env, [parent], sessions=[child])
        with pytest.raises(ValueError, match="loaded attributes"):
            base.upsert(db, base.normalized(env))
        base.assert_no_write(env, db)


def test_duplicate_child_ids_rejected(env):
    parent = candidate(env)
    child = session(env, parent)
    db = base.RecordingSession(env, [parent], sessions=[child, child])
    with pytest.raises(ValueError, match="candidate session"):
        base.upsert(db, base.normalized(env))
    base.assert_no_write(env, db)


def test_pgvector_installed_result_processor_and_storage_copy(env):
    process = Vector(768).result_processor(postgresql.dialect(), None)
    text = "[" + ",".join(str(x) for x in POSSIBLE_VECTOR) + "]"
    actual = process(text)
    assert isinstance(actual, list) and all(isinstance(x, float) for x in actual)
    assert process(None) is None
    assert process(DriverVector(VECTOR)) == VECTOR
    parent = candidate(env, embedding=actual)
    db = base.RecordingSession(env, [parent])
    result = base.upsert(db, base.normalized(env))
    assert result.decision == DuplicateDecision.POSSIBLE
    copied = _stored_candidate_vector(actual)
    actual[0] = -10
    assert copied[0] == 0.5


class ndarray(array):
    """Test-only float buffer standing in for optional, unavailable numpy.ndarray."""

    __module__ = "numpy"


def test_numpy_buffer_conversion_simulation_is_explicit_not_a_numpy_install(env):
    # NumPy is absent in this venv. This checks buffer mechanics, not real ndarray.
    actual = ndarray("f", POSSIBLE_VECTOR)
    detached = _stored_candidate_vector(actual)
    assert detached == actual.tolist() and detached is not actual
    db = base.RecordingSession(env, [candidate(env, embedding=actual)])
    assert base.upsert(db, base.normalized(env)).decision == DuplicateDecision.POSSIBLE
    actual[0] = -1
    assert detached[0] == 0.5
    with pytest.raises(ValueError, match="float buffer"):
        _stored_candidate_vector(ndarray("i", [1] * 768))


@pytest.mark.parametrize("value", [SimpleNamespace(tolist=lambda: VECTOR), iter(VECTOR), [VECTOR]])
def test_vector_conversion_does_not_coerce_arbitrary_objects(value):
    with pytest.raises((ValueError, TypeError)):
        _stored_candidate_vector(value)


@pytest.mark.parametrize("stage", [3, "scorer", "decider"])
def test_query_and_scoring_failure_identity_without_owned_writes(env, monkeypatch, stage):
    error = RuntimeError("explicit test boundary failure")
    if stage != 3:
        name = "_similarity_with_config" if stage == "scorer" else "_decide_scored_pair"
        monkeypatch.setattr(service, name, Mock(side_effect=error))
    db = base.RecordingSession(env, [candidate(env)], fail_at=stage, error=error)
    with pytest.raises(RuntimeError) as caught:
        base.upsert(db, base.normalized(env))
    assert caught.value is error
    base.assert_no_write(env, db)


def test_projection_error_identity_and_no_children(env, monkeypatch):
    error = ValueError("projection programming failure")
    monkeypatch.setattr(service, "_candidate_features", Mock(side_effect=error))
    db = base.RecordingSession(env, [candidate(env)])
    with pytest.raises(ValueError) as caught:
        base.upsert(db, base.normalized(env))
    assert caught.value is error and len(db.statements) == 2
    base.assert_no_write(env, db)


def test_selected_columns_exclude_unneeded_or_private_metadata(env):
    db = base.RecordingSession(env, [candidate(env)])
    base.upsert(db, base.normalized(env))
    assert tuple(c.key for c in db.statements[1].selected_columns) == _CANDIDATE_COLUMNS
    assert not {
        "confirmed_by",
        "field_sources",
        "field_evidence",
        "eligibility",
        "source_links",
    } & set(_CANDIDATE_COLUMNS)
    assert [table.name for query in db.statements[1:] for table in query.get_final_froms()] == [
        "activities",
        "activity_sessions",
    ]
    assert "_decide_with_policy" not in inspect.getsource(service.upsert_from_extraction)


@pytest.mark.parametrize(
    "incoming_missing,candidate_missing", [(True, False), (False, True), (True, True)]
)
def test_missing_either_vector_remains_unknown_without_candidate_gateway_calls(
    env, incoming_missing, candidate_missing
):
    if incoming_missing:

        def unavailable(*args, **kwargs):
            env.trace.append("embed")
            raise base.GatewayUnavailable("test only")

        env.gateway.side_effect = unavailable
    parent = candidate(env, embedding=None if candidate_missing else VECTOR.copy())
    db = base.RecordingSession(env, [parent])
    result = base.upsert(db, base.normalized(env))
    assert result.similarity.semantic == 0
    assert result.similarity.total == pytest.approx(0.55 / 0.65)
    assert_creation(
        env,
        db,
        result,
        decision=DuplicateDecision.POSSIBLE,
        pending=True,
        best=parent.id,
        similarity=result.similarity,
    )
    assert result.activity_id != parent.id
    env.gateway.assert_called_once()


def test_bound_weights_are_used_by_real_scoring(env, monkeypatch):
    # Move semantic weight to URL. Distinct URLs therefore change .725 to .55.
    weights = replace(env.config.weights, semantic=0, url=0.45)
    custom = replace(env.config, weights=weights)
    monkeypatch.setattr(service, "_upsert_io", replace(env.bound, config=custom))
    db = base.RecordingSession(env, [candidate(env)])
    result = base.upsert(db, base.normalized(env))
    assert result.similarity.semantic == pytest.approx(0.5)
    assert result.similarity.total == pytest.approx(0.55)
    assert result.decision == DuplicateDecision.DIFFERENT


@pytest.mark.parametrize("reverse", [False, True])
def test_known_range_contains_unknown_end_start_without_guessing_duration(reverse):
    bounded = features(start=DAY, end=DAY + timedelta(days=10))
    unknown_end = features(start=DAY + timedelta(days=5))
    a, b = (bounded, unknown_end) if reverse else (unknown_end, bounded)
    assert not _baseline_dates_disjoint(a, b)
    # Half-open end equality is outside the known interval, with no guessed end.
    assert _baseline_dates_disjoint(bounded, features(start=bounded.end_at))


@pytest.mark.parametrize("incoming_unknown_end", [False, True])
def test_public_url_range_overlap_uses_known_start_even_when_other_end_unknown(
    env, incoming_unknown_end
):
    from tests.unit.catalog.test_upsert_same import gated_session

    activity = base.normalized(env, sessions=[], start_at=DAY, end_at=DAY + timedelta(days=10))
    if incoming_unknown_end:
        activity = activity.model_copy(update={"start_at": DAY + timedelta(days=5), "end_at": None})
        parent = candidate(
            env, start_at=DAY, end_at=DAY + timedelta(days=10), canonical_url=base.URL
        )
    else:
        parent = candidate(
            env, start_at=DAY + timedelta(days=5), end_at=None, canonical_url=base.URL
        )
    db = gated_session(env, [parent])
    _assert_date_refetch(env, db, activity, date_score=0.5, change_end=not incoming_unknown_end)


def _assert_date_refetch(env, db, activity, *, date_score, change_end):
    """Check successful public SAME dates, complete history and ordered staging.

    The existing scripted Session returns an owned target distinct from the
    candidate projection; source SQL is compiled, not executed in PostgreSQL.
    """
    from tests.unit.catalog.test_upsert_same import state

    row = db.target
    before = state(row)
    original = activity.model_dump(mode="python")
    expected_end = activity.end_at if change_end else before["end_at"]
    changes = [
        {
            "field": ActivityField.START.value,
            "old": {
                "start_at": before["start_at"].isoformat(),
                "start_has_time": before["start_has_time"],
            },
            "new": {
                "start_at": activity.start_at.isoformat(),
                "start_has_time": activity.start_has_time,
            },
        }
    ]
    if change_end:
        changes.append(
            {
                "field": ActivityField.END.value,
                "old": before["end_at"].isoformat() if before["end_at"] else None,
                "new": activity.end_at.isoformat(),
            }
        )
    fields = [ActivityField.START] + ([ActivityField.END] if change_end else [])
    result = base.upsert(db, activity)
    assert result == UpsertOutcome(
        decision=DuplicateDecision.SAME,
        activity_id=row.id,
        created=False,
        status=ActivityStatus.PUBLISHED,
        candidate_activity_id=None,
        similarity=result.similarity,
        changed_fields=fields,
        conflicts=[],
        cancellation_conflict=False,
        needs_user_confirmation=False,
    )
    assert result.activity_id == db.candidates[0].id
    assert row is not db.candidates[0]
    assert result.similarity.date == date_score and result.similarity.url == 1
    assert row.start_at == activity.start_at and isinstance(row.start_at, datetime)
    assert row.start_at.tzinfo is UTC and row.start_has_time is activity.start_has_time
    assert row.end_at == expected_end and isinstance(row.end_at, datetime)
    assert row.end_at.tzinfo is UTC
    assert row.field_sources == {
        **before["field_sources"],
        **{field.value: ValueSource.AI.value for field in fields},
    }
    assert row.updated_at == row.last_retrieved_at == base.NOW
    changed_columns = {
        "start_at",
        "start_has_time",
        "field_sources",
        "updated_at",
        "last_retrieved_at",
    }
    if change_end:
        changed_columns.add("end_at")
    assert {k: v for k, v in state(row).items() if k not in changed_columns} == {
        k: v for k, v in before.items() if k not in changed_columns
    }
    (revision,) = db.added
    assert isinstance(revision, env.models.ActivityRevision)
    assert revision.activity_id == row.id and isinstance(revision.id, UUID)
    assert revision.changes == changes
    assert revision.reason == RevisionReason.REFETCH and revision.value_source == ValueSource.AI
    assert revision.changed_by is None and revision.source_raw_announcement_id == base.RAW
    assert revision.created_at == base.NOW
    assert revision.is_significant is True and revision.drl_relevant is False
    assert revision.change_summary.startswith("Cập nhật:")
    env.publisher.assert_called_once_with(
        db,
        ActivityChanged(
            activity_id=row.id,
            revision_id=revision.id,
            changed_fields=fields,
            changes=changes,
            significant=True,
            drl_relevant=False,
            summary_vi=revision.change_summary,
            actor_user_id=None,
        ),
    )
    assert db.flushed
    assert env.trace == [
        "clock",
        "embed",
        "lock",
        "candidates",
        "sessions",
        "target",
        "target_sessions",
        "source",
        "revision",
        "flush",
        "queue",
    ]
    assert db.reads[0].whereclause.right.value == row.id
    assert db.reads[1].whereclause.right.value == row.id
    assert db.reads[0]._for_update_arg is not None
    assert db.reads[0].get_execution_options()["populate_existing"] is True
    (source,) = db.sources
    compiled = source.compile(dialect=postgresql.dialect())
    assert "ON CONFLICT (activity_id, raw_announcement_id) DO UPDATE SET last_seen_at" in str(
        compiled
    )
    assert compiled.params["activity_id"] == row.id
    assert compiled.params["raw_announcement_id"] == base.RAW
    assert compiled.params["url"] == base.URL
    assert isinstance(compiled.params["id"], UUID)
    assert compiled.params["first_seen_at"] == compiled.params["last_seen_at"] == base.NOW
    updates = source._post_values_clause.update_values_to_set
    assert set(updates) == {"last_seen_at"} and updates["last_seen_at"].value == base.NOW
    assert activity.model_dump(mode="python") == original


@pytest.mark.parametrize("url", [None, "", base.URL + "/", "HTTPS://public.example/activity"])
def test_same_url_is_exact_nonempty_and_stored_url_not_recanonicalized(env, url):
    parent = candidate(env, canonical_url=url)
    db = base.RecordingSession(env, [parent])
    result = base.upsert(db, base.normalized(env))
    assert result.decision == DuplicateDecision.POSSIBLE
    assert result.similarity.url == 0
    env.canonicalizer.assert_called_once_with(base.URL)


def test_corrupt_chronology_candidate_is_isolated_for_unrelated_incoming(env):
    parent = snapshot(candidate(env))
    parent.update({"start_at": DAY, "end_at": DAY - timedelta(seconds=1)})
    db = base.RecordingSession(env, [parent])
    result = base.upsert(db, base.normalized(env))
    assert result.created is True
    assert result.decision == DuplicateDecision.DIFFERENT

    env.publisher.reset_mock()
    parent_same_url = snapshot(candidate(env, canonical_url=base.URL))
    parent_same_url.update({"start_at": DAY, "end_at": DAY - timedelta(seconds=1)})
    db_same = base.RecordingSession(env, [parent_same_url])
    with pytest.raises(ValueError, match="precedes start"):
        base.upsert(db_same, base.normalized(env))
    base.assert_no_write(env, db_same)


def test_corrupt_chronology_session_is_isolated_for_unrelated_incoming(env):
    parent = candidate(env)
    child = session(env, parent)
    payload = {name: getattr(child, name) for name in _CANDIDATE_SESSION_COLUMNS}
    payload.update({"start_at": DAY, "end_at": DAY - timedelta(seconds=1)})
    db = base.RecordingSession(env, [parent], sessions=[payload])
    result = base.upsert(db, base.normalized(env))
    assert result.created is True
    assert result.decision == DuplicateDecision.DIFFERENT


@pytest.mark.parametrize("attribute", _CANDIDATE_SESSION_COLUMNS)
def test_missing_child_nullable_field_is_not_defaulted(env, attribute):
    parent = candidate(env)
    child = session(env, parent)
    payload = {name: getattr(child, name) for name in _CANDIDATE_SESSION_COLUMNS}
    del payload[attribute]
    db = base.RecordingSession(env, [parent], sessions=[SimpleNamespace(_mapping=payload)])
    with pytest.raises(AttributeError):
        base.upsert(db, base.normalized(env))
    base.assert_no_write(env, db)
