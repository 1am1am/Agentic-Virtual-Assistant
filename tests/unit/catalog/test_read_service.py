"""Read API orchestration with real ORM/PG compilation and scripted results.

The result double does not execute predicates or PostgreSQL. Predicate semantics
are tested against actual SQL ASTs in test_read_queries; live PG/auth integration
and the real M1 startup/error binding remain pending.
"""

from __future__ import annotations

import inspect
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import Select
from sqlalchemy.dialects import postgresql

from app.contracts.activity import ActivityDTO
from app.contracts.enums import ActivityStatus, OverallBasis
from app.modules.catalog import dedup, service
from tests.unit.catalog import test_read_projection as fixtures


class SimulatedNotFound(Exception):
    message_vi = "Không tìm thấy hoạt động"
    code = "NOT_FOUND"


class ScriptedRows:
    def __init__(self, rows):
        self.rows = list(rows)

    def all(self):
        return list(self.rows)

    def one_or_none(self):
        assert len(self.rows) <= 1
        return self.rows[0] if self.rows else None


class ScriptedSession:
    """Record actual compiled statements; return explicit fixtures, not SQL execution."""

    def __init__(self, steps, *, fail_at=None, error=None):
        self.steps = list(steps)
        self.calls = []
        self.fail_at = fail_at
        self.error = error

    def _next(self, method, stmt):
        assert isinstance(stmt, Select), "Read API attempted a non-SELECT statement"
        compiled = stmt.compile(dialect=postgresql.dialect())
        self.calls.append((method, stmt, str(compiled), compiled.params))
        if len(self.calls) == self.fail_at:
            raise self.error
        expected, rows = self.steps.pop(0)
        assert method == expected
        return ScriptedRows(rows)

    def scalars(self, stmt):
        return self._next("scalars", stmt)

    def execute(self, stmt):
        return self._next("execute", stmt)

    def commit(self):
        raise AssertionError("Read API committed the caller transaction")

    def flush(self):
        raise AssertionError("Read API explicitly flushed the caller transaction")


@pytest.fixture
def models(monkeypatch):
    monkeypatch.setattr(service, "_read_runtime", None)
    return fixtures.orm_bundle.__wrapped__()


def bind(models, *, view=False, error_factory=SimulatedNotFound):
    return service._bind_catalog_reads(
        models, not_found_error_factory=error_factory, use_drl_filter_view=view
    )


def test_documented_public_signatures_and_pure_identity():
    assert set(service.__all__) == {
        "decide",
        "dedup_features",
        "similarity",
        "get_activity",
        "get_activities",
        "search_activities",
        "list_recommendable_activities",
        "list_revisions",
        "link_source",
        "find_by_canonical_url",
        "apply_user_changes",
        "publish_activity",
        "set_cancelled",
        "reject_activity",
        "compare_for_merge",
        "merge_into",
        "upsert_from_extraction",
        "create_manual_activity",
        "get_activity_for_admin",
        "list_pending_review_activities",
        "list_activity_source_raw_ids",
        "moderate_activity_status",
        "admin_catalog",
    }
    assert service.decide is dedup.decide
    assert service.dedup_features is dedup.dedup_features
    assert service.similarity is dedup.similarity
    single = inspect.signature(service.get_activity)
    assert list(single.parameters) == ["db", "activity_id", "viewer_user_id"]
    assert single.parameters["viewer_user_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert single.parameters["viewer_user_id"].default is inspect.Parameter.empty
    assert list(inspect.signature(service.get_activities).parameters) == ["db", "ids"]
    assert list(inspect.signature(service.search_activities).parameters) == ["db", "query"]
    assert list(inspect.signature(service.list_revisions).parameters) == ["db", "activity_id"]
    find_sig = inspect.signature(service.find_by_canonical_url)
    assert list(find_sig.parameters) == ["db", "url", "viewer_user_id"]
    assert find_sig.parameters["viewer_user_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert find_sig.parameters["viewer_user_id"].default is inspect.Parameter.empty
    cancel_sig = inspect.signature(service.set_cancelled)
    assert list(cancel_sig.parameters) == [
        "db",
        "actor_user_id",
        "activity_id",
        "source_raw_announcement_id",
    ]
    reject_sig = inspect.signature(service.reject_activity)
    assert list(reject_sig.parameters) == [
        "db",
        "actor_user_id",
        "activity_id",
        "reason",
    ]


def test_unbound_fails_closed_and_empty_batch_needs_no_runtime(models):
    db = ScriptedSession([])
    with pytest.raises(RuntimeError, match="M1 platform binding"):
        service.get_activity(db, uuid4(), viewer_user_id=None)
    assert service.get_activities(db, []) == []
    assert db.calls == []


def test_binding_is_lazy_idempotent_and_thread_safe(models):
    def forbidden_factory():
        raise AssertionError("Error factory called at setup")

    def register(_):
        return bind(models, error_factory=forbidden_factory)

    with ThreadPoolExecutor(max_workers=4) as pool:
        runtimes = list(pool.map(register, range(12)))
    assert all(runtime is runtimes[0] for runtime in runtimes)
    with pytest.raises(RuntimeError, match="bound differently"):
        bind(models, view=True, error_factory=forbidden_factory)
    with pytest.raises(RuntimeError, match="bound differently"):
        bind(models)


@pytest.mark.parametrize("bad_view", [None, "false", 0])
def test_binding_rejects_ambiguous_view_availability(models, bad_view):
    with pytest.raises(TypeError, match="must be bool"):
        bind(models, view=bad_view)


def test_binding_requires_owned_models_and_error_factory(models):
    with pytest.raises(TypeError, match="model bundle"):
        bind(object())
    with pytest.raises(TypeError, match="must be callable"):
        bind(models, error_factory=None)


@pytest.mark.parametrize(
    "returned_kind", ["missing", "wrong_id", "other_pending", "anonymous_pending", "rejected"]
)
def test_nonvisible_or_missing_parent_never_loads_children(models, returned_kind):
    bind(models)
    aid, viewer, other = uuid4(), uuid4(), uuid4()
    if returned_kind == "missing":
        rows = []
    else:
        row = fixtures._make_valid_orm_activity(models, id=aid)
        if returned_kind == "wrong_id":
            row.id = uuid4()
        elif returned_kind == "other_pending":
            row.status, row.created_by = "pending_confirmation", other
        elif returned_kind == "anonymous_pending":
            row.status, row.created_by, viewer = "pending_confirmation", None, None
        else:
            row.status = "rejected"
        rows = [row]
    db = ScriptedSession([("scalars", rows)])
    with pytest.raises(SimulatedNotFound) as caught:
        service.get_activity(db, aid, viewer_user_id=viewer)
    assert str(caught.value) == ""
    assert caught.value.message_vi == "Không tìm thấy hoạt động"
    assert len(db.calls) == 1
    assert aid in db.calls[0][3].values()


@pytest.mark.parametrize(
    "status",
    [ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED, ActivityStatus.PENDING_CONFIRMATION],
)
def test_single_visible_activity_uses_scoped_queries_and_detached_dto(models, status):
    bind(models)
    viewer = uuid4()
    row = fixtures._make_valid_orm_activity(models, status=status.value, created_by=viewer)
    session = fixtures._make_valid_orm_session(models, row.id)
    urls = ["https://example.org/1", "https://example.org/1"]
    db = ScriptedSession([("scalars", [row]), ("scalars", [session]), ("scalars", urls)])
    dto = service.get_activity(db, row.id, viewer_user_id=viewer)
    assert isinstance(dto, ActivityDTO)
    assert dto.status == status
    assert dto.sessions[0].id == session.id
    assert dto.source_urls == urls
    assert dto.overall_basis is None
    assert "embedding" not in dto.model_dump()
    assert "activities.embedding" not in db.calls[0][2]
    assert viewer in db.calls[0][3].values()
    assert [stmt.get_final_froms()[0].name for _, stmt, _, _ in db.calls] == [
        "activities",
        "activity_sessions",
        "activity_source_links",
    ]
    for _, _, _, params in db.calls[1:]:
        assert row.id in params.values()
    dto.eligibility.faculty_codes.append("Changed output")
    assert "Changed output" not in row.eligibility["faculty_codes"]


def test_single_rejects_foreign_child_before_urls(models):
    bind(models)
    row = fixtures._make_valid_orm_activity(models)
    child = fixtures._make_valid_orm_session(models, uuid4())
    db = ScriptedSession([("scalars", [row]), ("scalars", [child])])
    with pytest.raises(ValueError, match="Session result is outside"):
        service.get_activity(db, row.id, viewer_user_id=None)
    assert len(db.calls) == 2


def test_bad_not_found_factory_is_not_silently_replaced(models):
    bind(models, error_factory=lambda: None)
    with pytest.raises(TypeError, match="return an exception"):
        service.get_activity(ScriptedSession([("scalars", [])]), uuid4(), viewer_user_id=None)


@pytest.mark.parametrize("view", [False, True])
@pytest.mark.parametrize("size", [1, 20])
def test_bulk_has_bounded_queries_preserves_request_order_and_skips_missing(models, view, size):
    bind(models, view=view)
    rows = [fixtures._make_valid_orm_activity(models) for _ in range(size)]
    children = [
        fixtures._make_valid_orm_session(models, row.id, label=f"Session {index}")
        for index, row in enumerate(rows)
    ]
    sources = [(row.id, f"https://example.org/{index}") for index, row in enumerate(rows)]
    steps = [("scalars", list(reversed(rows))), ("scalars", children), ("execute", sources)]
    if view:
        steps.append(("execute", [(row.id, "mixed") for row in rows] * 2))
    db = ScriptedSession(steps)
    missing = uuid4()
    ids = [row.id for row in rows] + [rows[0].id, missing]
    result = service.get_activities(db, ids)
    assert [dto.id for dto in result] == [row.id for row in rows]
    assert [dto.sessions[0].label for dto in result] == [f"Session {i}" for i in range(size)]
    assert all(dto.overall_basis == (OverallBasis.MIXED if view else None) for dto in result)
    assert len(db.calls) == (4 if view else 3)
    assert "activities.embedding" not in db.calls[0][2]
    for _, _, _, params in db.calls[1:]:
        assert set(next(value for value in params.values() if isinstance(value, list))) == {
            row.id for row in rows
        }
    if view:
        assert db.calls[-1][1].get_final_froms()[0].name == "activity_drl_filter"
        assert "SELECT DISTINCT" in db.calls[-1][2]


def test_bulk_filters_unflushed_private_state_and_keeps_duplicate_urls(models):
    bind(models)
    public = fixtures._make_valid_orm_activity(models)
    private = fixtures._make_valid_orm_activity(models, status="pending_confirmation")
    url = "https://example.org/shared"
    db = ScriptedSession(
        [
            ("scalars", [public, private]),
            ("scalars", []),
            ("execute", [(public.id, url), (public.id, url)]),
        ]
    )
    result = service.get_activities(db, [public.id, private.id])
    assert [dto.id for dto in result] == [public.id]
    assert result[0].source_urls == [url, url]
    assert private.id not in next(
        value for value in db.calls[1][3].values() if isinstance(value, list)
    )


def test_all_missing_or_private_bulk_stops_after_parent_query(models):
    bind(models)
    row = fixtures._make_valid_orm_activity(models, status="draft")
    db = ScriptedSession([("scalars", [row])])
    assert service.get_activities(db, [row.id]) == []
    assert len(db.calls) == 1


@pytest.mark.parametrize("kind", ["parent", "session", "source", "basis"])
def test_bulk_out_of_scope_rows_fail_closed(models, kind):
    bind(models, view=True)
    row = fixtures._make_valid_orm_activity(models)
    foreign = uuid4()
    if kind == "parent":
        steps = [("scalars", [fixtures._make_valid_orm_activity(models, id=foreign)])]
    elif kind == "session":
        steps = [
            ("scalars", [row]),
            ("scalars", [fixtures._make_valid_orm_session(models, foreign)]),
        ]
    elif kind == "source":
        steps = [
            ("scalars", [row]),
            ("scalars", []),
            ("execute", [(foreign, "https://example.org/")]),
        ]
    else:
        steps = [
            ("scalars", [row]),
            ("scalars", []),
            ("execute", []),
            ("execute", [(foreign, "explicit")]),
        ]
    with pytest.raises(ValueError, match="outside"):
        service.get_activities(ScriptedSession(steps), [row.id])


@pytest.mark.parametrize("basis_rows", [["explicit", "estimated"], ["not_a_basis"], [None]])
def test_bad_or_inconsistent_view_data_is_not_guessed(models, basis_rows):
    bind(models, view=True)
    row = fixtures._make_valid_orm_activity(models)
    db = ScriptedSession(
        [
            ("scalars", [row]),
            ("scalars", []),
            ("scalars", []),
            ("execute", [(row.id, basis) for basis in basis_rows]),
        ]
    )
    with pytest.raises(ValueError):
        service.get_activity(db, row.id, viewer_user_id=None)


def test_available_view_with_no_evaluation_returns_none(models):
    bind(models, view=True)
    row = fixtures._make_valid_orm_activity(models)
    db = ScriptedSession([("scalars", [row]), ("scalars", []), ("scalars", []), ("execute", [])])
    assert service.get_activity(db, row.id, viewer_user_id=None).overall_basis is None


@pytest.mark.parametrize("fail_at", [1, 2, 4])
def test_driver_errors_propagate_without_fallback_or_commit(models, fail_at):
    bind(models, view=True)
    row = fixtures._make_valid_orm_activity(models)
    error = RuntimeError("Scripted driver failure")
    db = ScriptedSession(
        [("scalars", [row]), ("scalars", []), ("scalars", []), ("execute", [])],
        fail_at=fail_at,
        error=error,
    )
    with pytest.raises(RuntimeError) as caught:
        service.get_activity(db, row.id, viewer_user_id=None)
    assert caught.value is error
