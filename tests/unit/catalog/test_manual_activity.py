"""Manual creation: actual owned ORM/PG SQL and scorer with scripted execution.

Injected test M1 ports are simulations, not live gateway, PostgreSQL FK/rollback,
concurrency, consumer lifecycle or after-commit delivery proof.
"""

from __future__ import annotations

import inspect
import itertools
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta, timezone
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import BigInteger, event, or_
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, make_transient_to_detached

from app.config import Settings
from app.contracts.activity import ActivityEdit, SessionEdit, UpsertOutcome
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    DuplicateDecision,
    ValueSource,
)
from app.contracts.events import ActivityPublished
from app.contracts.extraction import EligibilityConstraints
from app.modules.catalog import dedup, service
from app.modules.catalog.upsert import (
    _CANDIDATE_COLUMNS,
    _CANDIDATE_SESSION_COLUMNS,
    _creation_lock_key,
)
from tests.unit.catalog import test_upsert_candidates as candidates
from tests.unit.catalog import test_upsert_service as base

# Actual owned models, explicit test-only M1 ports, no engine and no network.
env = base.env
NOW, ACTOR, RAW = base.NOW, base.ACTOR, base.RAW


def form(env, **changes):
    normalized = base.normalized(env)
    payload = {
        name: deepcopy(getattr(normalized, name))
        for name in ActivityEdit.model_fields
        if name != "sessions"
    }
    payload["sessions"] = [
        SessionEdit(**s.model_dump(exclude={"campus_code"})) for s in normalized.sessions
    ]
    payload.update(changes)
    return ActivityEdit(**payload)


def minimal(**changes):
    return ActivityEdit(title="Hoạt động", start_at=NOW, start_has_time=True, **changes)


def manual(db, edit, *, actor=ACTOR, raw=RAW):
    return service.create_manual_activity(db, actor, raw, edit)


def project(row):
    return service._activity_dto_from_row(
        row,
        sessions=[service._session_dto_from_row(s) for s in row.sessions],
        source_urls=[],
        overall_basis=None,
    )


def assert_new(env, db, result, *, pending=False, raw=RAW):
    (row,) = db.added
    assert isinstance(row, env.models.Activity) and isinstance(row.id, UUID)
    assert result.activity_id == row.id and result.created
    assert result.status == (
        ActivityStatus.PENDING_CONFIRMATION if pending else ActivityStatus.PUBLISHED
    )
    assert result.needs_user_confirmation is pending
    assert result.changed_fields == result.conflicts == []
    assert result.cancellation_conflict is False
    assert row.status == result.status.value and row.created_by == ACTOR
    assert row.created_at == row.updated_at == NOW
    assert row.confirmed_by is row.confirmed_at is row.last_retrieved_at is None
    assert row.reject_reason is row.merged_into_id is row.canonical_url is None
    assert row.field_sources == {f.value: ValueSource.USER.value for f in ActivityField}
    assert row.confidence_level == ConfidenceLevel.HIGH
    assert row.field_evidence == {} and row.year_inferred is False
    assert row.missing_fields == row.warnings == row.uncertain_fields == row.revisions == []
    assert len(row.source_links) == (0 if raw is None else 1)
    if raw is not None:
        (link,) = row.source_links
        assert isinstance(link.id, UUID) and link.activity is row
        assert link.activity_id == row.id and link.raw_announcement_id == raw
        assert link.url is None and link.first_seen_at == link.last_seen_at == NOW
    assert db.flushed
    assert env.trace[-2:] == (["stage", "flush"] if pending else ["flush", "queue"])
    if pending:
        env.publisher.assert_not_called()
    else:
        env.publisher.assert_called_once_with(
            db, ActivityPublished(activity_id=row.id, actor_user_id=ACTOR)
        )
    env.clock.assert_called_once()
    env.canonicalizer.assert_not_called()
    env.source_clock.assert_not_called()
    return row


def test_exact_frozen_signature_and_export():
    fn = service.create_manual_activity
    sig = inspect.signature(fn)
    assert list(sig.parameters) == ["db", "submitter_user_id", "raw_announcement_id", "edit"]
    assert all(
        p.kind == inspect.Parameter.POSITIONAL_OR_KEYWORD and p.default is inspect.Parameter.empty
        for p in sig.parameters.values()
    )
    assert inspect.get_annotations(fn, eval_str=True) == {
        "db": Session,
        "submitter_user_id": UUID,
        "raw_announcement_id": UUID | None,
        "edit": ActivityEdit,
        "return": UpsertOutcome,
    }
    assert "create_manual_activity" in service.__all__


def test_lexical_manual_submission_asks_before_merging(env, monkeypatch: pytest.MonkeyPatch):
    config = Settings(_env_file=None, text_embeddings_provider="lexical")
    monkeypatch.setattr(service, "get_settings", lambda: config)
    target = candidates.candidate(env)
    db = base.RecordingSession(env, [target])
    result = manual(db, form(env))
    assert result.decision == DuplicateDecision.POSSIBLE
    assert result.candidate_activity_id == target.id
    assert result.needs_user_confirmation
    assert db.added[0].embedding is None
    env.gateway.assert_not_called()
    env.publisher.assert_not_called()


@pytest.mark.parametrize("raw", [None, RAW])
def test_minimal_defaults_nullable_fields_and_optional_real_raw(env, raw):
    db = base.RecordingSession(env)
    result = manual(db, minimal(), raw=raw)
    row = assert_new(env, db, result, raw=raw)
    assert result.decision == DuplicateDecision.DIFFERENT
    assert result.candidate_activity_id is result.similarity is None
    dto = project(row)
    assert dto.title == "Hoạt động" and dto.start_at == NOW and dto.start_has_time is True
    assert dto.attendance_requirement == AttendanceRequirement.UNKNOWN
    assert dto.eligibility == EligibilityConstraints()
    assert dto.sessions == dto.tags == dto.roles_offered == dto.explicit_drl == []
    assert dto.summary is dto.organizer is dto.format is dto.end_at is None
    assert dto.location_text is dto.campus_code is dto.online_platform is None
    assert dto.registration_url is dto.registration_deadline is dto.required_evidence is None
    assert dto.overall_basis is None and dto.source_urls == []
    assert env.trace == ["clock", "embed", "lock", "candidates", "stage", "flush", "queue"]


@pytest.mark.parametrize("raw", [None, RAW])
def test_literal_complete_form_roundtrip_user_provenance_and_new_session_identity(env, raw):
    edit = form(env, title="  Hội thảo e\u0301  ", summary="  ", campus_code="LT")
    before = edit.model_dump(mode="python")
    fields = set(edit.model_fields_set)
    db = base.RecordingSession(env)
    result = manual(db, edit, raw=raw)
    row = assert_new(env, db, result, raw=raw)
    dto = project(row)
    for name in ActivityEdit.model_fields.keys() - {"sessions"}:
        assert getattr(dto, name) == getattr(edit, name), name
    assert [s.position for s in row.sessions] == [0, 1]
    assert len({row.id, *(s.id for s in row.sessions), *(s.id for s in row.source_links)}) == (
        1 + len(row.sessions) + len(row.source_links)
    )
    for child, original in zip(row.sessions, edit.sessions, strict=True):
        assert child.activity is row and child.activity_id == row.id
        assert child.campus_code is None and original.id is None
        for name in SessionEdit.model_fields.keys() - {"id"}:
            assert getattr(child, name) == getattr(original, name)
    env.gateway.assert_called_once_with([f"{edit.title} — {edit.summary}"], task="similarity")
    assert row.canonical_url is None and row.registration_url == edit.registration_url
    row.eligibility["cohorts"].append("owned")
    row.roles_offered.append("owned")
    row.sessions[0].label = "owned"
    assert edit.model_dump(mode="python") == before and edit.model_fields_set == fields
    assert dto.eligibility.cohorts == before["eligibility"]["cohorts"]


@pytest.mark.parametrize(
    "field",
    [
        "summary",
        "organizer",
        "format",
        "location_text",
        "campus_code",
        "online_platform",
        "end_at",
        "registration_url",
        "registration_deadline",
        "required_evidence",
    ],
)
def test_explicit_nullable_scalar_stays_null(env, field):
    edit = form(env, **{field: None})
    db = base.RecordingSession(env)
    manual(db, edit)
    assert getattr(project(db.added[0]), field) is None


@pytest.mark.parametrize(
    "field,expected",
    [
        ("sessions", []),
        ("tags", []),
        ("roles_offered", []),
        ("explicit_drl", []),
        ("eligibility", EligibilityConstraints()),
        ("attendance_requirement", AttendanceRequirement.UNKNOWN),
    ],
)
def test_explicit_null_collection_and_attendance_use_accepted_clear_values(env, field, expected):
    db = base.RecordingSession(env)
    manual(db, form(env, **{field: None}))
    assert getattr(project(db.added[0]), field) == expected


def test_only_supplied_fields_applied_even_with_valid_unsupplied_model_attribute(env):
    edit = minimal()
    edit.__dict__["summary"] = "not supplied"
    db = base.RecordingSession(env)
    manual(db, edit)
    assert db.added[0].summary is None


def test_date_only_default_uses_explicit_local_midnight_no_time_inference(env):
    start = base.fixtures.VALID_VN_DATE_ONLY_UTC
    edit = ActivityEdit(title="Theo ngày", start_at=start, sessions=[SessionEdit(start_at=start)])
    db = base.RecordingSession(env)
    manual(db, edit)
    row = db.added[0]
    assert row.start_at == row.sessions[0].start_at == start
    assert row.start_has_time is row.sessions[0].start_has_time is False
    assert row.end_at is row.sessions[0].end_at is None


@pytest.mark.parametrize(
    "payload,field",
    [
        ({}, "title"),
        ({"title": None}, "title"),
        ({"title": " \t"}, "title"),
        ({"title": "A"}, "start"),
        ({"title": "A", "start_at": None}, "start"),
        ({"title": "A", "sessions": [SessionEdit(start_at=NOW, start_has_time=True)]}, "start"),
    ],
)
def test_required_title_and_parent_start_before_all_io(env, payload, field):
    db = base.RecordingSession(env)
    with pytest.raises(base.write.SimulatedValidation) as caught:
        manual(db, ActivityEdit(**payload))
    assert set(caught.value.details) == {field} and caught.value.message_vi
    assert env.trace == db.statements == []
    base.assert_no_write(env, db)


@pytest.mark.parametrize(
    "changes,field",
    [
        ({"title": 42}, "title"),
        ({"summary": []}, "summary"),
        ({"start_at": NOW.replace(tzinfo=None)}, "start"),
        ({"start_at": NOW.astimezone(timezone(timedelta(hours=7)))}, "start"),
        ({"start_at": "tomorrow"}, "start"),
        ({"start_has_time": None}, "start"),
        ({"start_has_time": "true"}, "start"),
        ({"start_has_time": False}, "start"),
        ({"end_at": NOW - timedelta(seconds=1)}, "end"),
        ({"registration_deadline": NOW.replace(tzinfo=None)}, "registration_deadline"),
        ({"sessions": ["bad"]}, "sessions"),
        ({"tags": ["invented"]}, "tags"),
        ({"attendance_requirement": "unknown"}, "attendance_requirement"),
        ({"roles_offered": ["participant"]}, "roles_offered"),
    ],
)
def test_corrupted_whole_edit_strict_validation_no_io(env, changes, field):
    edit = minimal().model_copy(update=changes)
    db = base.RecordingSession(env)
    with pytest.raises(base.write.SimulatedValidation) as caught:
        manual(db, edit)
    assert set(caught.value.details) == {field}
    assert env.trace == db.statements == []
    base.assert_no_write(env, db)


@pytest.mark.parametrize(
    "corruption,field",
    [
        ("id", "sessions"),
        ("time", "sessions"),
        ("date_only", "sessions"),
        ("end", "sessions"),
        ("flag", "sessions"),
        ("eligibility", "eligibility"),
        ("points", "explicit_drl"),
        ("missing_claim", "explicit_drl"),
    ],
)
def test_nested_corruption_and_supplied_session_id_rejected_before_io(env, corruption, field):
    edit = form(env)
    if corruption in {"id", "time", "date_only", "end", "flag"}:
        changes = {
            "id": {"id": uuid4()},
            "time": {"start_at": NOW.replace(tzinfo=None)},
            "date_only": {"start_has_time": False},
            "end": {"end_at": NOW - timedelta(days=100)},
            "flag": {"start_has_time": "true"},
        }[corruption]
        edit.sessions[0] = edit.sessions[0].model_copy(update=changes)
    elif corruption == "eligibility":
        edit.eligibility.faculty_codes.append(42)
    elif corruption == "points":
        edit.explicit_drl[0] = edit.explicit_drl[0].model_copy(update={"points_min": float("nan")})
    else:
        del edit.explicit_drl[0].__dict__["excerpt"]
    db = base.RecordingSession(env)
    with pytest.raises(base.write.SimulatedValidation) as caught:
        manual(db, edit)
    assert set(caught.value.details) == {field}
    assert env.trace == db.statements == []
    base.assert_no_write(env, db)


@pytest.mark.parametrize("name,field", [("title", "title"), ("start_at", "start")])
def test_missing_constructed_required_attribute_is_validation_error(env, name, field):
    edit = minimal()
    del edit.__dict__[name]
    with pytest.raises(base.write.SimulatedValidation) as caught:
        manual(base.RecordingSession(env), edit)
    assert set(caught.value.details) == {field} and env.trace == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"actor": None},
        {"actor": str(ACTOR)},
        {"actor": False},
        {"raw": str(RAW)},
        {"raw": False},
    ],
)
def test_uuid_boundary_types_before_io(env, kwargs):
    db = base.RecordingSession(env)
    with pytest.raises(TypeError):
        manual(db, minimal(), **kwargs)
    assert env.trace == db.statements == []


@pytest.mark.parametrize("edit", [None, {}, "activity"])
def test_wrong_dto_type_before_io(env, edit):
    with pytest.raises(TypeError, match="ActivityEdit"):
        manual(base.RecordingSession(env), edit)
    assert env.trace == []


@pytest.mark.parametrize("binding", ["_read_runtime", "_source_io", "_mutation_io", "_upsert_io"])
def test_missing_actual_platform_bindings_fail_before_io(env, monkeypatch, binding):
    monkeypatch.setattr(service, binding, None)
    with pytest.raises(RuntimeError, match="M1 platform binding"):
        manual(base.RecordingSession(env), minimal())
    assert env.trace == []


@pytest.mark.parametrize("reverse", [False, True])
def test_real_possible_ranks_all_and_returns_exact_best_breakdown(env, monkeypatch, reverse):
    best = candidates.candidate(env)
    weak = candidates.candidate(env, title="zzzz", embedding=candidates.ORTHOGONAL_VECTOR)
    calls = candidates.observe_real_scorer(monkeypatch)
    db = base.RecordingSession(env, [best, weak] if reverse else [weak, best])
    result = manual(db, form(env))
    row = assert_new(env, db, result, pending=True)
    assert result.decision == DuplicateDecision.POSSIBLE and result.candidate_activity_id == best.id
    assert len(calls) == 2
    expected = next(c[2] for c in calls if c[1].activity_id == best.id)
    assert expected.total == pytest.approx(0.725) and result.similarity == expected
    assert all(c[0].canonical_url is None and c[0].activity_id is None for c in calls)
    assert row.field_sources[ActivityField.STATUS] == ValueSource.USER


@pytest.mark.parametrize("reverse", [False, True])
def test_real_score_tie_uses_uuid_ascending(env, reverse):
    small = candidates.candidate(env, id=candidates.LOW_ID)
    big = candidates.candidate(env, id=candidates.HIGH_ID)
    db = base.RecordingSession(env, [big, small] if reverse else [small, big])
    result = manual(db, form(env))
    assert (
        result.candidate_activity_id == small.id and result.decision == DuplicateDecision.POSSIBLE
    )


@pytest.mark.parametrize("missing", [True, False])
def test_different_baseline_missing_semantic_not_renormalized(env, monkeypatch, missing):
    if missing:
        env.gateway.side_effect = base.GatewayUnavailable("test only")
    forbidden = Mock(side_effect=AssertionError("No sandbox policy"))
    monkeypatch.setattr(dedup, "_decide_with_policy", forbidden)
    parent = candidates.candidate(env, embedding=None if missing else candidates.ORTHOGONAL_VECTOR)
    db = base.RecordingSession(env, [parent])
    result = manual(db, form(env))
    row = assert_new(env, db, result)
    assert result.decision == DuplicateDecision.DIFFERENT and result.candidate_activity_id is None
    assert result.similarity.total == pytest.approx(0.55) and result.similarity.semantic == 0
    assert row.embedding == (None if missing else base.VECTOR)
    forbidden.assert_not_called()


@pytest.mark.parametrize("pending", [False, True])
def test_actual_same_is_prewrite_gate_for_published_or_owned_pending(env, pending):
    parent = candidates.candidate(
        env,
        embedding=base.VECTOR,
        created_by=ACTOR,
        status=ActivityStatus.PENDING_CONFIRMATION if pending else ActivityStatus.PUBLISHED,
    )
    db = base.RecordingSession(env, [parent])
    result = manual(db, form(env))
    assert result.decision == DuplicateDecision.POSSIBLE
    assert result.candidate_activity_id == parent.id
    assert result.created is True
    assert result.status == ActivityStatus.PENDING_CONFIRMATION
    assert result.needs_user_confirmation is True
    assert len(db.added) == 1
    assert db.added[0].status == "pending_confirmation"
    assert db.added[0].created_by == ACTOR
    assert len(db.statements) == 3
    env.publisher.assert_not_called()


@pytest.mark.parametrize("reverse", [False, True])
def test_lower_same_still_gates_before_creation_using_real_config_scores(env, monkeypatch, reverse):
    custom = replace(env.config, thresholds=replace(env.config.thresholds, same=0.7, possible=0.65))
    monkeypatch.setattr(service, "_upsert_io", replace(env.bound, config=custom))
    edit = form(env, sessions=[])
    same = candidates.candidate(env)
    possible = candidates.candidate(
        env,
        embedding=base.VECTOR,
        start_at=edit.start_at - timedelta(days=1),
        end_at=edit.end_at + timedelta(days=1),
    )
    calls = candidates.observe_real_scorer(monkeypatch)
    db = base.RecordingSession(env, [same, possible] if reverse else [possible, same])
    result = manual(db, edit)
    scored = {c[1].activity_id: c[2] for c in calls}
    assert scored[same.id].total == pytest.approx(0.725)
    assert scored[possible.id].total > scored[same.id].total
    assert scored[same.id].date == 1 and scored[possible.id].date == 0.5
    assert result.decision == DuplicateDecision.POSSIBLE
    assert result.candidate_activity_id == same.id
    assert result.created is True
    assert result.status == ActivityStatus.PENDING_CONFIRMATION
    assert result.needs_user_confirmation is True
    assert len(db.added) == 1
    assert db.added[0].status == "pending_confirmation"
    env.publisher.assert_not_called()


@pytest.mark.parametrize("days", [1, 2, 7])
def test_date_guard_with_real_scorer_never_same_on_disjoint_days(env, days):
    edit = form(env, sessions=[])
    parent = candidates.candidate(
        env,
        embedding=base.VECTOR,
        start_at=edit.start_at + timedelta(days=days),
        end_at=edit.end_at + timedelta(days=days),
    )
    db = base.RecordingSession(env, [parent])
    result = manual(db, edit)
    assert result.decision != DuplicateDecision.SAME and result.similarity.date == 0


@pytest.mark.parametrize(
    "owner,status,visible",
    [
        (None, "published", True),
        (ACTOR, "pending_confirmation", True),
        (uuid4(), "pending_confirmation", False),
        (None, "pending_confirmation", False),
        (ACTOR, "cancelled", False),
        (ACTOR, "draft", False),
        (ACTOR, "rejected", False),
    ],
)
def test_parent_visibility_recheck_precedes_children(env, owner, status, visible):
    db = base.RecordingSession(env, [candidates.candidate(env, created_by=owner, status=status)])
    if visible:
        assert manual(db, form(env)).decision == DuplicateDecision.POSSIBLE
    else:
        with pytest.raises(ValueError, match="visibility"):
            manual(db, form(env))
        assert len(db.statements) == 2
        base.assert_no_write(env, db)


def test_matched_key_bigint_lock_and_actual_candidate_privacy_predicate(env):
    edit = form(env, sessions=[])
    db = base.RecordingSession(env)
    manual(db, edit)
    lock, query = db.statements
    param = list(lock.selected_columns)[0].clauses.clauses[0]
    assert isinstance(param.type, BigInteger)
    assert lock.compile(dialect=postgresql.dialect()).params == {
        "catalog_lock_key": _creation_lock_key(None, edit.title, edit.start_at)
    }
    assert query._limit_clause.value == env.config.blocking.max_candidates
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert "<=>" in sql and "ASC NULLS LAST" in sql
    assert tuple(c.key for c in query.selected_columns) == _CANDIDATE_COLUMNS
    cutoff = NOW - timedelta(days=env.config.blocking.unknown_date_created_within_days)
    window = timedelta(days=env.config.blocking.date_window_days)
    mutant = or_(*query.whereclause.clauses)
    witnesses = 0
    for status, creator, start, created in itertools.product(
        ActivityStatus,
        [ACTOR, uuid4(), None],
        [
            None,
            edit.start_at,
            edit.start_at - window,
            edit.start_at + window,
            edit.start_at + window + timedelta(microseconds=1),
        ],
        [cutoff, cutoff + timedelta(microseconds=1)],
    ):
        visible = status in (ActivityStatus.PUBLISHED, ActivityStatus.PENDING_REVIEW) or (
            status == ActivityStatus.PENDING_CONFIRMATION and creator == ACTOR
        )
        blocked = (start is not None and abs(start - edit.start_at) <= window) or (
            start is None and created > cutoff
        )
        values = dict(status=status.value, created_by=creator, start_at=start, created_at=created)
        expected = bool(visible and blocked)
        assert (base.eval_ast(query.whereclause, values) is True) == expected
        witnesses += (base.eval_ast(mutant, values) is True) != expected
    assert witnesses > 0


def test_single_scoped_child_query_preserves_explicit_starts_and_order(env, monkeypatch):
    parents = [
        candidates.candidate(env, id=candidates.LOW_ID),
        candidates.candidate(env, id=candidates.HIGH_ID),
    ]
    start = form(env).start_at
    children = [
        candidates.session(env, parents[0], position=2, start_at=start, end_at=None),
        candidates.session(
            env, parents[0], position=0, start_at=start + timedelta(days=4), end_at=None
        ),
        candidates.session(env, parents[1], position=0, start_at=None, end_at=None),
    ]
    calls = candidates.observe_real_scorer(monkeypatch)
    db = base.RecordingSession(env, parents, sessions=children)
    manual(db, form(env))
    query = db.statements[2]
    assert set(query.whereclause.right.value) == {p.id for p in parents}
    assert tuple(c.key for c in query.selected_columns) == _CANDIDATE_SESSION_COLUMNS
    assert (
        "ORDER BY activity_sessions.activity_id, activity_sessions.position, activity_sessions.id"
        in str(query.compile(dialect=postgresql.dialect()))
    )
    observed = {c[1].activity_id: c[1] for c in calls}
    assert observed[parents[0].id].session_starts == [start + timedelta(days=4), start]
    assert observed[parents[1].id].session_starts == []


@pytest.mark.parametrize("attribute", _CANDIDATE_COLUMNS)
def test_real_expired_candidate_never_lazy_loads(env, attribute):
    parent = candidates.candidate(env)
    make_transient_to_detached(parent)
    with Session() as real:
        real.add(parent)
        real.expire(parent, [attribute])
        event.listen(real, "do_orm_execute", lambda *args: pytest.fail("Hidden SQL"))
        assert attribute in sa_inspect(parent).unloaded
        db = base.RecordingSession(env, [parent])
        with pytest.raises(ValueError, match="loaded attributes"):
            manual(db, form(env))
        base.assert_no_write(env, db)


@pytest.mark.parametrize("attribute", _CANDIDATE_SESSION_COLUMNS)
def test_real_expired_session_never_lazy_loads(env, attribute):
    parent = candidates.candidate(env)
    child = candidates.session(env, parent)
    make_transient_to_detached(child)
    with Session() as real:
        real.add(child)
        real.expire(child, [attribute])
        event.listen(real, "do_orm_execute", lambda *args: pytest.fail("Hidden child SQL"))
        db = base.RecordingSession(env, [parent], sessions=[child])
        with pytest.raises(ValueError, match="loaded attributes"):
            manual(db, form(env))
        base.assert_no_write(env, db)


def test_actual_session_cascades_only_new_owned_rows_without_engine(env):
    db = base.RecordingSession(env)
    manual(db, form(env))
    row = db.added[0]
    with Session() as real:
        real.add(row)
        assert set(real.new) == {row, *row.sessions, *row.source_links}
        assert {sa_inspect(r).mapper.local_table.name for r in real.new} == {
            "activities",
            "activity_sessions",
            "activity_source_links",
        }


def test_no_extraction_canonicalizer_or_sandbox_and_gateway_public_only(env, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("Forbidden manual dependency"))
    monkeypatch.setattr(service, "upsert_from_extraction", forbidden)
    monkeypatch.setattr(service, "publish_activity", forbidden)
    monkeypatch.setattr(service, "_new_extraction_row", forbidden)
    env.canonicalizer.side_effect = AssertionError("Absent URL cannot be canonicalized")
    edit = form(env)
    db = base.RecordingSession(env)
    manual(db, edit)
    env.gateway.assert_called_once_with([f"{edit.title} — {edit.summary}"], task="similarity")
    assert [table.name for stmt in db.statements[1:] for table in stmt.get_final_froms()] == [
        "activities"
    ]
    forbidden.assert_not_called()


def test_gateway_mutation_cannot_change_detached_form_plan(env):
    edit = form(env)
    before = edit.model_dump(mode="python")

    def embed(*args, **kwargs):
        edit.title = "changed by port"
        edit.eligibility.cohorts.append("changed by port")
        edit.sessions.clear()
        return [base.VECTOR.copy()]

    env.gateway.side_effect = embed
    db = base.RecordingSession(env)
    manual(db, edit)
    dto = project(db.added[0])
    assert dto.title == before["title"] and len(dto.sessions) == len(before["sessions"])
    assert dto.eligibility.cohorts == before["eligibility"]["cohorts"]


@pytest.mark.parametrize(
    "stage",
    [
        1,
        2,
        3,
        "clock",
        "gateway",
        "projection",
        "planner",
        "scorer",
        "decider",
        "add",
        "flush",
        "publisher",
    ],
)
def test_failure_identity_and_caller_transaction_ownership(env, monkeypatch, stage):
    error = RuntimeError("explicit simulated boundary failure")
    db = base.RecordingSession(env, [candidates.candidate(env)], fail_at=stage, error=error)
    names = {
        "projection": "_activity_dto_from_row",
        "planner": "_new_manual_row",
        "scorer": "_similarity_with_config",
        "decider": "_decide_with_thresholds",
    }
    if stage in names:
        monkeypatch.setattr(service, names[stage], Mock(side_effect=error))
    elif stage in {"clock", "gateway", "publisher"}:
        getattr(env, stage).side_effect = error
    elif stage == "add":
        db.add = Mock(side_effect=error)
    # POSSIBLE has no publisher; use genuinely DIFFERENT here to exercise queue failure.
    if stage == "publisher":
        db.candidates = []
    with pytest.raises(RuntimeError) as caught:
        manual(db, form(env))
    assert caught.value is error
    if stage not in {"flush", "publisher"}:
        base.assert_no_write(env, db)
    else:
        assert len(db.added) == 1  # Caller must roll back; this is not rollback proof.


@pytest.mark.parametrize(
    "clock", [None, NOW.replace(tzinfo=None), NOW.astimezone(timezone(timedelta(hours=7)))]
)
def test_bad_clock_before_gateway_and_db(env, clock):
    env.clock.side_effect = None
    env.clock.return_value = clock
    db = base.RecordingSession(env)
    with pytest.raises((ValueError, TypeError)):
        manual(db, minimal())
    env.gateway.assert_not_called()
    assert db.statements == []


@pytest.mark.parametrize(
    "value", [None, [], [[0.0] * 768], [[float("nan")] * 768], [base.VECTOR, base.VECTOR]]
)
def test_invalid_gateway_output_does_not_fallback_or_write(env, value):
    env.gateway.side_effect = None
    env.gateway.return_value = value
    db = base.RecordingSession(env)
    with pytest.raises((TypeError, ValueError)):
        manual(db, minimal())
    assert db.statements == []
    base.assert_no_write(env, db)


def test_validation_factory_failure_retains_identity(env, monkeypatch):
    error = RuntimeError("test factory error")
    monkeypatch.setattr(
        service, "_mutation_io", replace(env.io, validation_error_factory=Mock(side_effect=error))
    )
    with pytest.raises(RuntimeError) as caught:
        manual(base.RecordingSession(env), ActivityEdit())
    assert caught.value is error and env.trace == []


def test_publisher_has_no_alias_to_detached_outcome_or_owned_identity(env):
    seen = []

    def publish(db, emitted):
        assert db.flushed
        seen.append(emitted.activity_id)
        emitted.__dict__["activity_id"] = uuid4()

    env.publisher.side_effect = publish
    db = base.RecordingSession(env)
    result = manual(db, form(env))
    assert result.activity_id == db.added[0].id == seen[0]
    assert result.changed_fields == result.conflicts == []


def test_full_collections_preserve_literal_order_duplicates_and_fresh_ownership(env):
    edit = form(env)
    edit.roles_offered *= 2
    edit.tags *= 2
    edit.explicit_drl *= 2
    edit.eligibility.cohorts[:] = ["K23", "K22", "K23"]
    edit.sessions.reverse()
    before = edit.model_dump(mode="python")
    db = base.RecordingSession(env)
    manual(db, edit)
    row = db.added[0]
    dto = project(row)
    assert dto.roles_offered == edit.roles_offered and dto.tags == edit.tags
    assert dto.explicit_drl == edit.explicit_drl
    assert dto.eligibility.cohorts == ["K23", "K22", "K23"]
    assert [s.label for s in row.sessions] == [s.label for s in edit.sessions]
    row.explicit_drl[0]["points_text"] = "owned"
    assert edit.model_dump(mode="python") == before
    assert row.explicit_drl[1]["points_text"] == before["explicit_drl"][1]["points_text"]


@pytest.mark.parametrize(
    "stage", ["outcome", "event", "candidate_projection", "session_projection"]
)
def test_remaining_prewrite_planning_error_identity(env, monkeypatch, stage):
    error = RuntimeError("test planning exception")
    names = {
        "outcome": "UpsertOutcome",
        "event": "ActivityPublished",
        "candidate_projection": "_candidate_features",
        "session_projection": "_session_dto_from_row",
    }
    monkeypatch.setattr(service, names[stage], Mock(side_effect=error))
    # DIFFERENT ensures event construction runs before staging.
    parents = (
        [candidates.candidate(env, embedding=candidates.ORTHOGONAL_VECTOR)]
        if stage == "candidate_projection"
        else []
    )
    db = base.RecordingSession(env, parents)
    with pytest.raises(RuntimeError) as caught:
        manual(db, form(env))
    assert caught.value is error
    base.assert_no_write(env, db)


@pytest.mark.parametrize(
    "bad",
    [
        "duplicate_parent",
        "missing_column",
        "bad_vector",
        "misowned_child",
        "duplicate_child",
        "malformed_child",
    ],
)
def test_malformed_candidate_or_child_never_stages_manual_row(env, bad):
    parent = candidates.candidate(env)
    parents, children = [parent], []
    if bad == "duplicate_parent":
        parents.append(parent)
    elif bad == "missing_column":
        payload = candidates.snapshot(parent)
        del payload["summary"]
        parents = [payload]
    elif bad == "bad_vector":
        parent.embedding = [float("inf")] * 768
    elif bad == "misowned_child":
        child = candidates.session(env, parent)
        child.activity_id = uuid4()
        children = [child]
    elif bad == "duplicate_child":
        child = candidates.session(env, parent)
        children = [child, child]
    else:
        children = [candidates.session(env, parent, position=True)]
    db = base.RecordingSession(env, parents, sessions=children)
    with pytest.raises((ValueError, AttributeError)):
        manual(db, form(env))
    base.assert_no_write(env, db)


def test_manual_scoring_honors_bound_weights_and_thresholds(env, monkeypatch):
    custom = replace(env.config, weights=replace(env.config.weights, semantic=0, url=0.45))
    monkeypatch.setattr(service, "_upsert_io", replace(env.bound, config=custom))
    db = base.RecordingSession(env, [candidates.candidate(env)])
    result = manual(db, form(env))
    assert result.similarity.semantic == pytest.approx(0.5)
    assert result.similarity.total == pytest.approx(0.55)
    assert result.decision == DuplicateDecision.DIFFERENT


def test_without_embedding_executed_sql_uses_accepted_fallback_order(env):
    env.gateway.side_effect = base.GatewayUnavailable("test only")
    db = base.RecordingSession(env)
    manual(db, minimal())
    sql = str(db.statements[1].compile(dialect=postgresql.dialect()))
    assert "<=>" not in sql
    assert "ORDER BY activities.created_at DESC, activities.id" in sql


def test_separate_creations_have_independent_mutable_defaults_and_ids(env):
    first = base.RecordingSession(env)
    second = base.RecordingSession(env)
    a = manual(first, minimal(), raw=None)
    b = manual(second, minimal(), raw=None)
    assert a.activity_id != b.activity_id
    first.added[0].tags.append("owned")
    first.added[0].field_sources[ActivityField.TITLE] = "owned"
    a.changed_fields.append(ActivityField.TITLE)
    assert second.added[0].tags == []
    assert second.added[0].field_sources[ActivityField.TITLE] == ValueSource.USER
    assert b.changed_fields == []
