"""Public grouped SAME with real scorer/ORM/SQL and explicit scripted M1/DB ports.

No live PostgreSQL, rollback, concurrency or event dispatch assertions here.
"""

import ast
import inspect
from copy import deepcopy
from datetime import datetime, timedelta
from textwrap import dedent
from unittest.mock import Mock

import pytest
from pydantic import BaseModel

from app.contracts.activity import FIELD_COLUMNS
from app.contracts.enums import ActivityField as F
from app.contracts.enums import ActivityStatus, DuplicateDecision, RevisionReason, ValueSource
from app.modules.catalog import service
from tests.unit.catalog import test_read_projection as fixtures
from tests.unit.catalog import test_upsert_same as same
from tests.unit.catalog import test_upsert_service as base

env = base.env

CLAIM = {
    "category_text": "Mục công khai",
    "points_text": "Theo thông báo",
    "points_min": None,
    "points_max": None,
    "applies_to_role": "organizer",
    "combination_hint": "or",
    "excerpt": "Trích nguyên văn",
}
GROUPS = [
    (
        F.LOCATION,
        {"location_text": "  Phòng mới  ", "campus_code": "LT", "online_platform": "Zoom"},
    ),
    (F.START, {"start_at": fixtures.VALID_VN_DATE_ONLY_UTC, "start_has_time": False}),
    (F.END, {"end_at": base.NOW + timedelta(days=20)}),
    (
        F.ELIGIBILITY,
        {
            "eligibility": {
                "open_to_all_students": False,
                "faculty_codes": ["Z", "A", "Z"],
                "unmapped_faculties": ["Tên gốc"],
                "cohorts": ["K25", "K24"],
                "other_conditions": "  giữ nguyên  ",
            }
        },
    ),
    (F.ROLES, {"roles_offered": ["organizer", "participant", "organizer"]}),
    (F.TAGS, {"tags": ["academic_seminar", "academic_seminar"]}),
    (F.EXPLICIT_DRL, {"explicit_drl": [CLAIM, CLAIM]}),
    (F.ELIGIBILITY, {"eligibility": {}}),
    (F.ROLES, {"roles_offered": []}),
    (F.TAGS, {"tags": []}),
    (F.EXPLICIT_DRL, {"explicit_drl": []}),
]


def json_value(value):
    """Independent literal JSON expectation, using only DTO serialization for models."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [json_value(v) for v in value]
    return value


def audit(row, columns):
    values = {c: json_value(getattr(row, c)) for c in columns}
    return next(iter(values.values())) if len(columns) == 1 else values


@pytest.mark.parametrize("field,delta", GROUPS)
def test_refetch_all_group_columns_and_full_audit(env, field, delta):
    row = same.target(env)
    columns = FIELD_COLUMNS[field]
    before = same.state(row)
    old = deepcopy(audit(row, columns))
    activity = same.incoming(env, row, **delta)
    original = activity.model_dump(mode="python")
    db, result = same.run(env, row, activity)
    assert result.changed_fields == [field] and not result.conflicts
    assert not result.needs_user_confirmation
    for col in columns:
        expected = getattr(activity, col)
        assert getattr(row, col) == (
            expected if isinstance(expected, datetime) else json_value(expected)
        )
    (revision,) = db.added
    assert revision.changes == [{"field": field.value, "old": old, "new": audit(activity, columns)}]
    assert revision.reason == RevisionReason.REFETCH
    assert revision.value_source == ValueSource.AI and revision.changed_by is None
    assert revision.source_raw_announcement_id == base.RAW and revision.created_at == base.NOW
    assert row.field_sources == {**before["field_sources"], field.value: "ai"}
    significant = field in {F.LOCATION, F.START, F.END, F.EXPLICIT_DRL}
    drl = field in {F.ROLES, F.TAGS, F.EXPLICIT_DRL}
    assert revision.is_significant is significant and revision.drl_relevant is drl
    event = env.publisher.call_args.args[1]
    assert event.changed_fields == [field] and event.actor_user_id is None
    assert event.significant is significant and event.drl_relevant is drl
    assert event.changes[0].model_dump(mode="json") == revision.changes[0]
    assert event.revision_id == revision.id and event.summary_vi == revision.change_summary
    assert revision.change_summary.startswith("Cập nhật:")
    if field == F.LOCATION:
        assert all(v in revision.change_summary for v in ["Phòng mới", "LT", "Zoom"])
    if field == F.START:
        assert "cả ngày" in revision.change_summary
    assert env.trace[-4:] == ["source", "revision", "flush", "queue"]
    assert row.embedding == before["embedding"]
    assert row.updated_at == row.last_retrieved_at == base.NOW
    allowed = {*columns, "field_sources", "updated_at", "last_retrieved_at"}
    assert {k: v for k, v in same.state(row).items() if k not in allowed} == {
        k: v for k, v in before.items() if k not in allowed
    }
    assert activity.model_dump(mode="python") == original
    # Nested histories/events/ORM/input share no mutable containers.
    event.changes.clear()
    result.changed_fields.clear()
    if isinstance(revision.changes[0]["new"], (dict, list)):
        revision.changes[0]["new"].clear()
    assert audit(row, columns) == audit(activity, columns)
    assert activity.model_dump(mode="python") == original


@pytest.mark.parametrize("same_url", [True, False])
@pytest.mark.parametrize("timed", [True, False])
def test_start_null_date_fills_both_facts_even_if_old_precision_differs(env, same_url, timed):
    row = same.target(env, start_at=None, start_has_time=not timed)
    children = [fixtures._make_valid_orm_session(env.models, row.id)]
    start = children[0].start_at if timed else fixtures.VALID_VN_DATE_ONLY_UTC
    activity = same.incoming(env, row, children, start_at=start, start_has_time=timed)
    if not same_url:
        row.canonical_url = "https://other.example"
    db = same.SameSession(env, [row], target_row=row, children=children, sessions=children)
    result = base.upsert(db, activity)
    assert result.changed_fields == [F.START]
    assert row.start_at == start and row.start_has_time is timed
    assert db.added[0].changes[0]["old"] == {"start_at": None, "start_has_time": not timed}
    assert db.added[0].reason == (RevisionReason.REFETCH if same_url else RevisionReason.MERGE)


@pytest.mark.parametrize("same_url", [True, False])
def test_location_fill_preserves_unsupplied_parts_and_start_none_keeps_precision(env, same_url):
    row = same.target(env, online_platform=None)
    if not same_url:
        row.canonical_url = "https://other.example"
    before = same.state(row)
    activity = same.incoming(
        env,
        row,
        online_platform="Meet",
        location_text=None,
        campus_code=None if same_url else row.campus_code,
        start_at=None if same_url else row.start_at,
        start_has_time=not same_url,
    )
    db, result = same.run(env, row, activity)
    assert result.changed_fields == [F.LOCATION]
    assert row.location_text == before["location_text"] and row.campus_code == before["campus_code"]
    assert row.online_platform == "Meet"
    assert row.start_at == before["start_at"] and row.start_has_time is True
    assert row.field_sources[F.START] == ValueSource.USER
    assert db.added[0].changes[0]["new"] == {
        "location_text": before["location_text"],
        "campus_code": before["campus_code"],
        "online_platform": "Meet",
    }


def test_other_source_end_null_fill_with_scalar_conflict_and_fill(env):
    row = same.target(env, end_at=None, summary=None, canonical_url="https://other.example")
    activity = same.incoming(
        env,
        row,
        end_at=row.start_at + timedelta(hours=2),
        summary="Tóm tắt mới",
        required_evidence="Khác",
    )
    db, result = same.run(env, row, activity)
    assert result.changed_fields == [F.SUMMARY, F.END]
    assert [c.field for c in result.conflicts] == [F.EVIDENCE]
    assert result.needs_user_confirmation
    assert db.added[0].reason == RevisionReason.MERGE
    assert row.embedding is None and row.required_evidence == "Ảnh thẻ sinh viên"
    assert [c["field"] for c in db.added[0].changes] == ["summary", "end"]


@pytest.mark.parametrize("field,delta", GROUPS)
def test_identical_groups_are_source_only_and_keep_user_provenance(env, field, delta):
    row = same.target(env)
    clean = same.incoming(env, row, **delta)
    for col in FIELD_COLUMNS[field]:
        value = getattr(clean, col)
        setattr(row, col, value if isinstance(value, datetime) else json_value(value))
    before = same.state(row)
    db, result = same.run(env, row, same.incoming(env, row))
    assert not result.changed_fields and not result.conflicts and not db.added
    assert row.field_sources == before["field_sources"]
    assert row.updated_at == before["updated_at"]
    env.publisher.assert_not_called()
    assert len(db.sources) == 1 and db.flushed


def test_other_source_fills_empty_sessions_alongside_scalar_fills(env):
    """When existing has no sessions, another source fills sessions alongside scalar fills."""
    row = same.target(
        env, canonical_url="https://other.example", summary=None, online_platform=None, end_at=None
    )
    activity = same.incoming(
        env,
        row,
        summary="Fill",
        online_platform="Meet",
        end_at=row.start_at + timedelta(hours=3),
        sessions=[
            dict(
                label="Buổi bổ sung",
                start_at=row.start_at,
                start_has_time=True,
                end_at=row.start_at + timedelta(hours=2),
                location_text="Phòng B1",
                campus_code=None,
            )
        ],
    )
    db = same.SameSession(env, [row], target_row=row)
    result = base.upsert(db, activity)
    assert result.decision == DuplicateDecision.SAME
    assert result.created is False
    assert result.conflicts == []
    assert F.SESSIONS in result.changed_fields
    assert F.SUMMARY in result.changed_fields
    assert row.summary == "Fill"
    assert len(db.sources) == 1 and db.flushed


def test_cross_source_match_against_owned_pending_downgrades_to_possible(env):
    """Cross-source high-score match on submitter's own pending draft creates POSSIBLE instead of failing."""
    row = same.target(
        env,
        canonical_url="https://other.example",
        status=ActivityStatus.PENDING_CONFIRMATION,
        created_by=base.ACTOR,
        summary=None,
    )
    activity = same.incoming(env, row, summary="Fill")
    before = same.state(row)
    db = base.RecordingSession(env, [row])
    result = base.upsert(db, activity)
    assert result.decision == DuplicateDecision.POSSIBLE
    assert result.created is True
    assert result.status == ActivityStatus.PENDING_CONFIRMATION
    assert result.candidate_activity_id == row.id
    assert result.needs_user_confirmation is True
    assert same.state(row) == before
    env.publisher.assert_not_called()


@pytest.mark.parametrize("gate", ["location", "start", "eligibility", "roles", "tags", "drl"])
def test_group_conflict_preserves_old_group_and_applies_unrelated_fills(env, gate):
    row = same.target(
        env, canonical_url="https://other.example", summary=None, online_platform=None, end_at=None
    )
    delta = {
        "summary": "Fill",
        "online_platform": "Meet",
        "end_at": row.start_at + timedelta(hours=3),
    }
    delta.update(
        {
            "location": {"campus_code": "LT"},
            "start": {"start_at": row.start_at + timedelta(minutes=10)},
            "eligibility": {"eligibility": {}},
            "roles": {"roles_offered": []},
            "tags": {"tags": []},
            "drl": {"explicit_drl": []},
        }[gate]
    )
    activity = same.incoming(env, row, **delta)
    before = same.state(row)
    db = same.SameSession(env, [row], target_row=row)
    result = base.upsert(db, activity)
    assert result.decision == same.DuplicateDecision.SAME
    assert not result.created
    assert F.SUMMARY in result.changed_fields
    assert F.END in result.changed_fields
    assert len(result.conflicts) == 1
    assert result.needs_user_confirmation is True
    assert row.summary == "Fill"
    assert row.end_at == delta["end_at"]
    assert row.canonical_url == before["canonical_url"]


@pytest.mark.parametrize("change_start", [True, False])
def test_projected_chronology_validated_before_any_writes(env, change_start):
    row = same.target(env, end_at=None if not change_start else same.target(env).end_at)
    # Each incoming DTO is valid alone; keeping an omitted date makes it invalid.
    delta = (
        {"start_at": row.end_at + timedelta(minutes=1), "end_at": None}
        if change_start
        else {"start_at": None, "end_at": row.start_at - timedelta(minutes=1)}
    )
    activity = same.incoming(env, row, **delta)
    before = same.state(row)
    db = same.SameSession(env, [row], target_row=row)
    with pytest.raises(ValueError, match="end precedes start"):
        base.upsert(db, activity)
    same.assert_unwritten(env, db, row, before)


@pytest.mark.parametrize("stage", ["source", "add", "flush", "queue"])
def test_grouped_failure_identity_no_transaction_api(env, stage):
    row = same.target(env)
    activity = same.incoming(env, row, campus_code="LT", online_platform="Meet")
    error = RuntimeError("real test sentinel")
    if stage == "queue":
        env.publisher.side_effect = error
    db = same.SameSession(env, [row], target_row=row, fail_at=stage, error=error)
    before = same.state(row)
    with pytest.raises(RuntimeError) as caught:
        base.upsert(db, activity)
    assert caught.value is error
    if stage == "source":
        same.assert_unwritten(env, db, row, before)
    if stage != "queue":
        env.publisher.assert_not_called()


def test_multiple_groups_and_scalars_have_one_complete_revision(env):
    row = same.target(env)
    old = same.state(row)
    activity = same.incoming(
        env,
        row,
        location_text="Phòng 2",
        campus_code="LT",
        online_platform="Meet",
        start_at=fixtures.VALID_VN_DATE_ONLY_UTC,
        start_has_time=False,
        end_at=row.end_at + timedelta(hours=1),
        eligibility={},
        roles_offered=[],
        tags=[],
        explicit_drl=[CLAIM],
        summary="Tóm tắt mới",
        required_evidence="Mới",
    )
    original = activity.model_dump(mode="python")
    db, result = same.run(env, row, activity)
    expected = [
        F.SUMMARY,
        F.LOCATION,
        F.START,
        F.END,
        F.ELIGIBILITY,
        F.ROLES,
        F.EVIDENCE,
        F.TAGS,
        F.EXPLICIT_DRL,
    ]
    assert result.changed_fields == expected
    (revision,) = db.added
    assert [c["field"] for c in revision.changes] == expected
    assert row.start_has_time is False and row.campus_code == "LT" and row.online_platform == "Meet"
    assert revision.is_significant and revision.drl_relevant and row.embedding is None
    event = env.publisher.call_args.args[1]
    assert len(event.changes) == len(expected)
    assert row.field_sources == {
        f.value: "ai" if f in expected else old["field_sources"][f] for f in F
    }
    row.eligibility["faculty_codes"].append("OWNED")
    row.explicit_drl[0]["excerpt"] = "OWNED"
    assert activity.model_dump(mode="python") == original
    assert revision.changes[-1]["new"][0]["excerpt"] == CLAIM["excerpt"]
    event.changes[-1].new[0]["excerpt"] = "EVENT"
    assert revision.changes[-1]["new"][0]["excerpt"] == CLAIM["excerpt"]
    revision.changes[-1]["new"][0]["excerpt"] = "HISTORY"
    assert row.explicit_drl[0]["excerpt"] == "OWNED"


@pytest.mark.parametrize(
    "column,old,new",
    [
        ("roles_offered", [], ["participant"]),
        ("tags", [], ["academic_seminar"]),
        ("explicit_drl", [], [CLAIM]),
        ("eligibility", {}, {"open_to_all_students": True}),
        ("eligibility", {"faculty_codes": ["A", "B"]}, {"faculty_codes": ["B", "A"]}),
        ("eligibility", {"other_conditions": "é"}, {"other_conditions": "e\u0301"}),
    ],
)
def test_empty_unknown_and_literal_group_values_are_not_missing(env, column, old, new):
    row = same.target(env, canonical_url="https://other.example", **{column: old})
    activity = same.incoming(env, row, **{column: new})
    db = same.SameSession(env, [row], target_row=row)
    result = base.upsert(db, activity)
    assert result.decision == same.DuplicateDecision.SAME
    assert not result.created
    assert result.changed_fields == []
    assert len(result.conflicts) == 1
    assert result.needs_user_confirmation is True
    assert getattr(row, column) == old
    assert not db.added
    env.publisher.assert_not_called()


@pytest.mark.parametrize("precision_only", [True, False])
def test_different_source_start_is_one_coupled_conflict(env, precision_only):
    row = same.target(
        env, canonical_url="https://other.example", start_at=fixtures.VALID_VN_DATE_ONLY_UTC
    )
    delta = (
        {"start_has_time": False}
        if precision_only
        else {"start_at": row.start_at + timedelta(minutes=1)}
    )
    before = same.state(row)
    db = same.SameSession(env, [row], target_row=row)
    result = base.upsert(db, same.incoming(env, row, **delta))
    assert result.decision == same.DuplicateDecision.SAME
    assert not result.created
    assert result.changed_fields == []
    assert len(result.conflicts) == 1
    assert result.conflicts[0].field == F.START
    assert result.conflicts[0].existing_source == ValueSource.USER
    assert result.needs_user_confirmation is True
    assert row.start_at == before["start_at"]
    assert row.start_has_time == before["start_has_time"]
    assert not db.added
    env.publisher.assert_not_called()


@pytest.mark.parametrize("bad", ["dateonly", "naive", "chronology"])
def test_invalid_incoming_start_group_is_prewrite_validation(env, bad):
    row = same.target(env)
    delta = {"start_has_time": False}
    if bad == "naive":
        delta = {"start_at": row.start_at.replace(tzinfo=None)}
    elif bad == "chronology":
        delta = {"start_at": row.end_at + timedelta(hours=1)}
    db = same.SameSession(env, [row], target_row=row)
    before = same.state(row)
    with pytest.raises(same.write.SimulatedValidation):
        base.upsert(db, same.incoming(env, row, **delta))
    same.assert_unwritten(env, db, row, before)
    assert not db.reads


@pytest.mark.parametrize(
    "stage", ["read1", "read2", "projection", "revision", "event", "source_statement"]
)
def test_grouped_planning_error_identity_precedes_writes(env, monkeypatch, stage):
    row = same.target(env)
    activity = same.incoming(env, row, location_text="Phòng mới", campus_code="LT")
    error = RuntimeError("test-only grouped planning failure")
    names = {
        "projection": "_activity_dto_from_row",
        "revision": "_build_revision",
        "event": "_build_activity_changed",
        "source_statement": "pg_insert",
    }
    if stage in names:
        monkeypatch.setattr(service, names[stage], Mock(side_effect=error))
    db = same.SameSession(env, [row], target_row=row, fail_at=stage, error=error)
    before = same.state(row)
    with pytest.raises(RuntimeError) as caught:
        base.upsert(db, activity)
    assert caught.value is error
    same.assert_unwritten(env, db, row, before)


@pytest.mark.parametrize("mutation", ["only_first_column", "block_user_refetch"])
def test_public_group_oracle_kills_production_mutants(env, monkeypatch, mutation):
    """Execute mutated production functions in memory, never mutate source files."""
    # Demonstrate the exact same independent public oracle passes unmutated code.
    test_refetch_all_group_columns_and_full_audit(env, *GROUPS[0])
    if mutation == "only_first_column":
        real = service._upsert_published_scalar_same
        tree = ast.parse(dedent(inspect.getsource(real)))
        loops = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.For) and isinstance(n.target, ast.Name) and n.target.id == "column"
        ]
        assert len(loops) == 1
        loops[0].iter = ast.List(
            elts=[ast.Subscript(value=loops[0].iter, slice=ast.Constant(0), ctx=ast.Load())],
            ctx=ast.Load(),
        )
        expected = AssertionError
    else:
        real = service._plan_scalar_same
        tree = ast.parse(dedent(inspect.getsource(real)))
        gates = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.If) and ast.unparse(n.test) == "not same_url and conflicting"
        ]
        assert len(gates) == 1
        gates[0].test = ast.Name(id="conflicting", ctx=ast.Load())
        expected = AssertionError
    ast.fix_missing_locations(tree)
    namespace = dict(real.__globals__)
    exec(compile(tree, "<test-only production mutant>", "exec"), namespace)
    monkeypatch.setattr(service, real.__name__, namespace[real.__name__])
    with pytest.raises(expected):
        test_refetch_all_group_columns_and_full_audit(env, *GROUPS[0])
