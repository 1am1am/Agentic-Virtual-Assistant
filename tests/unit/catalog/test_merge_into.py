"""Explicit merge with real ORM/PG statements, scripted sessions and M1 spies.

No live PG uniqueness/concurrency, M8 migration or after-commit delivery proof.
"""

from datetime import timedelta
from inspect import signature
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.contracts.enums import ActivityField, RevisionReason
from app.contracts.events import ActivityChanged, ActivityMerged
from app.modules.catalog import service
from tests.unit.catalog import test_apply_user_changes as write
from tests.unit.catalog import test_publish_activity as publish
from tests.unit.catalog import test_read_projection as fixtures
from tests.unit.catalog.test_read_queries import _eval_sql_ast


@pytest.fixture
def env(monkeypatch):
    return publish.env.__wrapped__(monkeypatch)


class MergeSession(write.WriteSession):
    def __init__(self, parents, sessions=(), links=(), error_at=None):
        super().__init__(None, error_at=error_at)
        self.results = [list(parents), list(sessions), list(links)]


def pair(env, **source_changes):
    source = fixtures._make_valid_orm_activity(
        env[0], status="pending_confirmation", created_by=write.ACTOR, **source_changes
    )
    target = fixtures._make_valid_orm_activity(env[0], status="published", created_by=uuid4())
    return source, target


def link(env, owner, raw=None, url="https://source.test", first=3, last=1):
    return env[0].ActivitySourceLink(
        id=uuid4(),
        activity_id=owner.id,
        raw_announcement_id=raw or uuid4(),
        url=url,
        first_seen_at=write.NOW - timedelta(days=first),
        last_seen_at=write.NOW - timedelta(days=last),
    )


def merge(db, source, target, choices=None, actor=write.ACTOR):
    return service.merge_into(db, actor, source.id, target.id, choices or {})


def test_exact_signature_and_complete_id_only_merge_without_revision(env):
    assert list(signature(service.merge_into).parameters) == [
        "db",
        "actor_user_id",
        "from_activity_id",
        "into_activity_id",
        "field_choices",
    ]
    source, target = pair(env)
    db = MergeSession([source, target])
    old_target_time = target.updated_at
    assert merge(db, source, target) is None
    assert source.status == "rejected" and source.reject_reason == "merged"
    assert source.merged_into_id == target.id and source.updated_at == write.NOW
    assert target.status == "published" and target.updated_at == old_target_time
    assert db.added == db.deleted == []
    env[1].assert_called_once_with()
    env[2].assert_called_once()
    event = env[2].call_args.args[1]
    assert isinstance(event, ActivityMerged)
    assert (event.from_activity_id, event.into_activity_id, event.actor_user_id) == (
        source.id,
        target.id,
        write.ACTOR,
    )
    assert event.occurred_at is None


def test_sorted_locks_owner_and_target_visibility_in_actual_sql_ast(env):
    source, target = pair(env)
    db = MergeSession([target, source])
    merge(db, source, target)
    stmt = db.calls[0]
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "ORDER BY activities.id" in sql and sql.endswith("FOR UPDATE")
    assert source.id in compiled.params.values() and target.id in compiled.params.values()
    assert write.ACTOR in compiled.params.values()
    assert "activities.embedding" not in sql
    assert all(s.get_execution_options()["populate_existing"] is True for s in db.calls)
    assert (
        _eval_sql_ast(
            stmt.whereclause,
            {"id": source.id, "created_by": write.ACTOR, "status": "pending_confirmation"},
        )
        is True
    )
    assert (
        _eval_sql_ast(
            stmt.whereclause,
            {"id": source.id, "created_by": uuid4(), "status": "pending_confirmation"},
        )
        is not True
    )
    assert (
        _eval_sql_ast(
            stmt.whereclause, {"id": target.id, "created_by": None, "status": "published"}
        )
        is True
    )
    assert (
        _eval_sql_ast(
            stmt.whereclause,
            {"id": target.id, "created_by": uuid4(), "status": "pending_confirmation"},
        )
        is not True
    )


@pytest.mark.parametrize(
    "bad", [None, {"status": "new"}, {"title": "bad"}, {"location_text": "new"}, []]
)
def test_invalid_choice_has_no_sql(env, bad):
    source, target = pair(env)
    db = MergeSession([source, target])
    with pytest.raises(write.SimulatedValidation):
        service.merge_into(db, write.ACTOR, source.id, target.id, bad)
    assert db.calls == [] and db.added == []
    env[1].assert_not_called()


def test_actor_required_distinct_ids_and_unknown_ids_are_not_merged(env):
    source, target = pair(env)
    db = MergeSession([source, target])
    with pytest.raises(write.SimulatedValidation):
        service.merge_into(db, None, source.id, target.id, {})
    with pytest.raises(write.SimulatedValidation):
        service.merge_into(db, write.ACTOR, source.id, source.id, {})
    assert db.calls == []
    db = MergeSession([target])
    with pytest.raises(write.SimulatedNotFound):
        merge(db, source, target)
    assert len(db.calls) == 1


def test_wrong_source_owner_fails_before_children(env):
    source, target = pair(env)
    source.created_by = uuid4()
    db = MergeSession([source, target])
    with pytest.raises(write.SimulatedNotFound):
        merge(db, source, target)
    assert len(db.calls) == 1 and source.status == "pending_confirmation"
    env[1].assert_not_called()


@pytest.mark.parametrize("status", ["published", "cancelled", "rejected", "draft"])
def test_own_nonpending_source_has_state_error_before_children(env, status):
    source, target = pair(env)
    source.status = status
    db = MergeSession([source, target])
    with pytest.raises(publish.SimulatedInvalidState):
        merge(db, source, target)
    assert len(db.calls) == 1
    env[1].assert_not_called()


@pytest.mark.parametrize("status", ["pending_confirmation", "rejected", "draft"])
def test_private_target_is_not_found(env, status):
    source, target = pair(env)
    target.status = status
    db = MergeSession([source, target])
    with pytest.raises(write.SimulatedNotFound):
        merge(db, source, target)
    assert len(db.calls) == 1
    env[1].assert_not_called()


@pytest.mark.parametrize("status", ["cancelled", "pending_confirmation"])
def test_target_keeps_state_without_implicit_publish_or_uncancel(env, status):
    source, target = pair(env, title="New")
    target.status = status
    target.created_by = write.ACTOR
    old_confirmation = (target.confirmed_by, target.confirmed_at)
    db = MergeSession([source, target])
    result = merge(db, source, target, {ActivityField.TITLE: "new"})
    assert target.status == status
    assert (target.confirmed_by, target.confirmed_at) == old_confirmation
    assert result.reason == RevisionReason.MERGE
    assert [type(c.args[1]) for c in env[2].call_args_list] == [ActivityMerged, ActivityChanged]


def test_content_group_null_keep_start_pair_and_user_provenance(env):
    source, target = pair(
        env,
        title=" New  title ",
        location_text=None,
        campus_code="LT",
        online_platform=None,
        start_at=None,
        start_has_time=False,
    )
    old_location = target.location_text
    old_start = (target.start_at, target.start_has_time)
    db = MergeSession([source, target])
    result = merge(
        db,
        source,
        target,
        {ActivityField.TITLE: "new", ActivityField.LOCATION: "new", ActivityField.START: "new"},
    )
    assert target.title == " New  title "  # no whitespace normalization
    assert target.location_text == old_location and target.campus_code == "LT"
    assert (target.start_at, target.start_has_time) == old_start
    assert {c.field for c in result.changes} == {ActivityField.TITLE, ActivityField.LOCATION}
    loc = next(c for c in result.changes if c.field == ActivityField.LOCATION)
    assert loc.new["location_text"] == old_location
    assert target.field_sources["location"] == "user"
    assert db.added[0].changed_by == write.ACTOR and db.added[0].reason == "merge"
    assert str(write.ACTOR) not in result.change_summary
    assert "campus_code" not in result.change_summary
    assert target.embedding is None


def test_existing_and_unmentioned_fields_never_overwrite_target(env):
    source, target = pair(env, title="Different", summary="Different summary")
    old = (target.title, target.summary)
    db = MergeSession([source, target])
    assert merge(db, source, target, {ActivityField.TITLE: "existing"}) is None
    assert (target.title, target.summary) == old
    assert db.added == []


def test_matching_sessions_keep_target_ids_and_campus_without_replacing_rows(env):
    source, target = pair(env)
    old = fixtures._make_valid_orm_session(env[0], target.id, label="Same", campus_code="LT")
    incoming = fixtures._make_valid_orm_session(env[0], source.id, label="Same", campus_code="LT")
    db = MergeSession([source, target], [incoming, old])
    assert merge(db, source, target, {ActivityField.SESSIONS: "new"}) is None
    assert db.added == db.deleted == []
    assert old.id != incoming.id and incoming.activity_id == source.id
    assert target.field_sources["sessions"] == "user"


def test_session_replacement_retains_matches_new_campus_and_deleted_history(env):
    source, target = pair(env)
    keep = fixtures._make_valid_orm_session(env[0], target.id, label="Keep", campus_code="LT")
    deleted = fixtures._make_valid_orm_session(env[0], target.id, label="Delete", campus_code="NVC")
    first = fixtures._make_valid_orm_session(env[0], source.id, label="New", campus_code="NVC")
    matched = fixtures._make_valid_orm_session(env[0], source.id, label="Keep", campus_code="LT")
    db = MergeSession([source, target], [first, matched, keep, deleted])
    result = merge(db, source, target, {ActivityField.SESSIONS: "new"})
    created = next(row for row in db.added if isinstance(row, env[0].ActivitySession))
    assert created.id not in {first.id, matched.id, keep.id, deleted.id}
    assert isinstance(created.id, UUID)
    assert created.campus_code == "NVC" and created.position == 0
    assert keep.position == 1 and deleted in db.deleted
    assert first.activity_id == source.id and matched.activity_id == source.id
    change = result.changes[0]
    assert [s["id"] for s in change.old] == [str(keep.id), str(deleted.id)]
    assert [s["id"] for s in change.new] == [str(created.id), str(keep.id)]
    assert str(deleted.id) not in result.change_summary


def test_empty_sessions_is_explicit_chosen_value(env):
    source, target = pair(env)
    old = fixtures._make_valid_orm_session(env[0], target.id)
    db = MergeSession([source, target], [old])
    result = merge(db, source, target, {ActivityField.SESSIONS: "new"})
    assert result.changes[0].new == [] and db.deleted == [old]


def test_source_links_move_preserving_identity_and_timestamps(env):
    source, target = pair(env)
    row = link(env, source)
    before = (row.id, row.raw_announcement_id, row.url, row.first_seen_at, row.last_seen_at)
    db = MergeSession([source, target], links=[row])
    assert merge(db, source, target) is None
    assert row.activity_id == target.id
    assert (row.id, row.raw_announcement_id, row.url, row.first_seen_at, row.last_seen_at) == before
    assert db.added == db.deleted == []


@pytest.mark.parametrize("target_url", [None, "https://source.test"])
def test_colliding_source_pair_retains_target_id_earliest_latest_and_known_url(env, target_url):
    source, target = pair(env)
    raw = uuid4()
    incoming = link(env, source, raw, first=5, last=0)
    existing = link(env, target, raw, url=target_url, first=2, last=1)
    oldid = existing.id
    db = MergeSession([source, target], links=[incoming, existing])
    merge(db, source, target)
    assert existing.id == oldid and existing.url == "https://source.test"
    assert (
        existing.first_seen_at == incoming.first_seen_at
        and existing.last_seen_at == incoming.last_seen_at
    )
    assert db.deleted == [incoming]


def test_conflicting_source_urls_fail_before_any_mutation(env):
    source, target = pair(env, title="New")
    raw = uuid4()
    incoming = link(env, source, raw, url="https://one.test")
    existing = link(env, target, raw, url="https://two.test")
    db = MergeSession([source, target], links=[incoming, existing])
    title = target.title
    with pytest.raises(write.SimulatedValidation):
        merge(db, source, target, {ActivityField.TITLE: "new"})
    assert target.title == title and source.status == "pending_confirmation"
    assert incoming.activity_id == source.id
    assert db.added == db.deleted == []
    env[1].assert_not_called()
    env[2].assert_not_called()


@pytest.mark.parametrize("kind", ["sessions", "sources"])
def test_foreign_child_scope_cannot_change_data(env, kind):
    source, target = pair(env)
    child = (
        fixtures._make_valid_orm_session(env[0], uuid4())
        if kind == "sessions"
        else link(env, source)
    )
    if kind == "sources":
        child.activity_id = uuid4()
    db = MergeSession(
        [source, target],
        sessions=[child] if kind == "sessions" else [],
        links=[child] if kind == "sources" else [],
    )
    with pytest.raises(ValueError, match="scope"):
        merge(db, source, target)
    assert source.status == "pending_confirmation" and db.added == []


@pytest.mark.parametrize("stage", [1, 2, 3])
def test_driver_failure_is_unchanged_and_no_staged_mutations(env, stage):
    source, target = pair(env)
    db = MergeSession([source, target], error_at=stage)
    with pytest.raises(RuntimeError) as caught:
        merge(db, source, target)
    assert caught.value is write.DRIVER_ERROR
    assert source.status == "pending_confirmation" and db.added == db.deleted == []


def test_bad_clock_and_summary_fail_before_merge_changes(env, monkeypatch):
    source, target = pair(env, title="New")
    db = MergeSession([source, target])
    env[1].return_value = "invalid clock"
    with pytest.raises(TypeError):
        merge(db, source, target, {ActivityField.TITLE: "new"})
    assert source.status == "pending_confirmation" and db.added == []


def test_queue_error_is_for_caller_to_rollback(env):
    source, target = pair(env)
    db = MergeSession([source, target])
    env[2].side_effect = write.DRIVER_ERROR
    with pytest.raises(RuntimeError) as caught:
        merge(db, source, target)
    assert caught.value is write.DRIVER_ERROR
    assert source.status == "rejected"  # staged only; no internal commit


def test_duplicate_session_content_preserves_multiplicity_and_target_ids(env):
    source, target = pair(env)
    a = fixtures._make_valid_orm_session(env[0], target.id, position=0, label="Same")
    b = fixtures._make_valid_orm_session(env[0], target.id, position=1, label="Same")
    x = fixtures._make_valid_orm_session(env[0], source.id, position=0, label="Same")
    y = fixtures._make_valid_orm_session(env[0], source.id, position=1, label="Same")
    db = MergeSession([source, target], [x, y, a, b])
    assert merge(db, source, target, {ActivityField.SESSIONS: "new"}) is None
    assert a.id != b.id and db.added == db.deleted == []


def test_source_nonnull_start_applies_both_columns_as_utc_datetimes(env):
    source, target = pair(env)
    source.start_at = write.NOW + timedelta(days=2)
    db = MergeSession([source, target])
    result = merge(db, source, target, {ActivityField.START: "new"})
    assert target.start_at == source.start_at and target.start_has_time == source.start_has_time
    assert set(result.changes[0].new) == {"start_at", "start_has_time"}


def test_summary_failure_leaves_both_parents_links_and_sessions_unchanged(env, monkeypatch):
    source, target = pair(env, title="New")
    old = target.title
    original_io = env[3]

    def bad(changes):
        raise write.DRIVER_ERROR

    monkeypatch.setattr(service, "_mutation_io", None)
    service._bind_catalog_mutations(
        now_fn=env[1],
        publish=env[2],
        validation_error_factory=write.SimulatedValidation,
        field_labels=original_io.field_labels,
        invalid_state_error_factory=publish.SimulatedInvalidState,
        change_summary_fn=bad,
    )
    row = link(env, source)
    db = MergeSession([source, target], links=[row])
    with pytest.raises(RuntimeError) as caught:
        merge(db, source, target, {ActivityField.TITLE: "new"})
    assert caught.value is write.DRIVER_ERROR
    assert source.status == "pending_confirmation" and target.title == old
    assert row.activity_id == source.id and db.added == db.deleted == []
    env[2].assert_not_called()


@pytest.mark.parametrize("problem", ["duplicate", "naive_time"])
def test_invalid_source_link_metadata_has_no_partial_merge(env, problem):
    source, target = pair(env)
    row = link(env, source)
    rows = [row, row] if problem == "duplicate" else [row]
    if problem == "naive_time":
        row.first_seen_at = row.first_seen_at.replace(tzinfo=None)
    db = MergeSession([source, target], links=rows)
    with pytest.raises(ValueError):
        merge(db, source, target)
    assert source.status == "pending_confirmation" and row.activity_id == source.id
    assert db.added == db.deleted == []
    env[1].assert_not_called()
    env[2].assert_not_called()
