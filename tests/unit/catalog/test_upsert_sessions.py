"""Unit tests for published SAME same-URL session replacement (M6-033).

Covers:
- [] clear, [] -> nonempty, additions, removals, reordering
- Exact content match, multiplicity preservation, deterministic first-unused occurrence identity
  with position/id tie and unsorted scripted children
- All common session columns including campus_code
- Date-only, timed, unknown starts, precision, chronology
- Provenance transition (USER -> AI only on actual changes)
- Noncontiguous position preservation on stable identical list (nochange)
- Metadata preservation
- Mixed scalar and session changes in a single revision
- Outbox event flush-before-queue and full audit inspection
- Different-source prewrite gate proving no writes after earlier staged scalar fill
- Invalid incoming and existing child data prewrite validation
- Driver/source/add/delete/flush/publisher error identity propagation
- Exact session audit payloads and detachment between the revision, event, and ORM rows
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import Insert
from sqlalchemy.orm import Session, make_transient_to_detached

from app.contracts.activity import FieldChange
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    DuplicateDecision,
    RevisionReason,
    ValueSource,
)
from app.contracts.events import ActivityChanged
from app.contracts.extraction import NormalizedActivity
from app.modules.catalog import service
from app.modules.catalog.fields import initial_field_sources
from tests.unit.catalog import test_apply_user_changes as write
from tests.unit.catalog import test_read_projection as fixtures
from tests.unit.catalog import test_upsert_same as same_helpers
from tests.unit.catalog import test_upsert_service as base

env = base.env


class SessionScriptedDB(base.RecordingSession):
    """Test-only session adapter supporting delete, session adds, and AST verification."""

    def __init__(
        self,
        env,
        candidates=(),
        *,
        target_row=None,
        children=(),
        fail_at=None,
        error=None,
        **kwargs,
    ):
        super().__init__(env, candidates, fail_at=fail_at, error=error, **kwargs)
        self.target = target_row
        self.children = list(children)
        self.reads = []
        self.sources = []
        self.deleted = []
        self.added_sessions = []
        self.added_revisions = []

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
        if self.fail_at == "delete":
            raise self.error
        self.deleted.append(row)

    def add(self, row):
        if self.fail_at == "add":
            raise self.error
        if isinstance(row, self.env.models.ActivitySession):
            self.added_sessions.append(row)
        elif isinstance(row, self.env.models.ActivityRevision):
            self.added_revisions.append(row)
            self.added.append(row)
            self.env.trace.append("revision")
        else:
            self.added.append(row)

    def flush(self):
        if self.fail_at == "flush":
            raise self.error
        super().flush()


def _make_target(env, **changes):
    values = dict(
        canonical_url=base.URL,
        embedding=base.VECTOR.copy(),
        field_sources=service._to_json_value(initial_field_sources(ValueSource.USER)),
        last_retrieved_at=base.NOW - timedelta(days=2),
    )
    values.update(changes)
    return fixtures._make_valid_orm_activity(env.models, **values)


def _make_incoming(env, row, session_data_list, **changes):
    activity = base.normalized(env, sessions=[])
    data = activity.model_dump(mode="python")
    data.update(
        {
            name: deepcopy(getattr(row, name))
            for name in data
            if name in row.__dict__ and name not in ("sessions",)
        }
    )
    data["sessions"] = deepcopy(session_data_list)
    data.update(changes)
    return NormalizedActivity.model_validate(data)


def test_clear_sessions_deletes_all_old_rows_and_creates_revision(env):
    """Refetching with [] clears all sessions, removes DB rows, and records revision."""
    row = _make_target(env)
    children = [
        fixtures._make_valid_orm_session(env.models, row.id, position=i, label=f"Buổi {i}")
        for i in range(2)
    ]
    activity = _make_incoming(env, row, [])
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert result.created is False
    assert result.activity_id == row.id
    assert result.changed_fields == [ActivityField.SESSIONS]
    assert len(db.deleted) == 2
    assert set(db.deleted) == set(children)
    assert len(db.added_sessions) == 0
    assert len(db.added_revisions) == 1
    revision = db.added_revisions[0]
    assert revision.reason == RevisionReason.REFETCH.value
    assert revision.value_source == ValueSource.AI.value
    assert revision.is_significant is True
    assert revision.drl_relevant is False
    assert row.field_sources[ActivityField.SESSIONS.value] == ValueSource.AI.value
    env.publisher.assert_called_once()


def test_empty_to_nonempty_adds_all_sessions_with_zero_based_positions(env):
    """Refetching from [] to nonempty adds all sessions with fresh UUIDs and contiguous positions."""
    row = _make_target(env)
    children = []
    t0 = base.NOW + timedelta(days=2)
    t1 = fixtures.VALID_VN_DATE_ONLY_UTC
    new_sessions = [
        dict(
            label="Khai mạc",
            start_at=t0,
            start_has_time=True,
            end_at=t0 + timedelta(hours=3),
            location_text="Hội trường B",
            campus_code="NVL",
        ),
        dict(
            label="Bế mạc",
            start_at=t1,
            start_has_time=False,
            end_at=None,
            location_text="Sân trường",
            campus_code="LT",
        ),
    ]
    activity = _make_incoming(env, row, new_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert result.changed_fields == [ActivityField.SESSIONS]
    assert len(db.deleted) == 0
    assert len(db.added_sessions) == 2
    s0, s1 = db.added_sessions[0], db.added_sessions[1]
    assert s0.position == 0 and s0.label == "Khai mạc" and s0.campus_code == "NVL"
    assert s1.position == 1 and s1.label == "Bế mạc" and s1.campus_code == "LT"
    assert isinstance(s0.id, UUID) and isinstance(s1.id, UUID) and s0.id != s1.id


def test_additions_and_removals_retains_matched_id_and_deletes_unmatched(env):
    """Matched sessions retain their IDs while unmatched old are deleted and new are added."""
    row = _make_target(env)
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=0, label="Giữ lại")
    s1 = fixtures._make_valid_orm_session(env.models, row.id, position=1, label="Bị xóa")
    children = [s0, s1]
    pre_s0_id = s0.id
    pre_s1_id = s1.id

    incoming_sessions = [
        dict(
            label="Mới thêm",
            start_at=base.NOW + timedelta(days=5),
            start_has_time=True,
            end_at=base.NOW + timedelta(days=5, hours=2),
            location_text="Phòng C",
            campus_code="LT",
        ),
        dict(
            label="Giữ lại",
            start_at=s0.start_at,
            start_has_time=s0.start_has_time,
            end_at=s0.end_at,
            location_text=s0.location_text,
            campus_code=s0.campus_code,
        ),
    ]
    activity = _make_incoming(env, row, incoming_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert result.changed_fields == [ActivityField.SESSIONS]
    assert db.deleted == [s1]
    assert len(db.added_sessions) == 1
    new_s = db.added_sessions[0]
    assert new_s.position == 0
    assert new_s.label == "Mới thêm"
    assert new_s.id not in (pre_s0_id, pre_s1_id)
    assert s0.position == 1
    assert s0.id == pre_s0_id  # Retained old session ID verified against pre-call identity


def test_reorder_sessions_retains_all_ids_swaps_positions_no_adds_or_deletes(env):
    """Reordering exact matches swaps their positions, retaining all IDs with 0 adds/deletes."""
    row = _make_target(env)
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=0, label="Buổi 1")
    s1 = fixtures._make_valid_orm_session(env.models, row.id, position=1, label="Buổi 2")
    children = [s0, s1]
    pre_s0_id = s0.id
    pre_s1_id = s1.id

    incoming_sessions = [
        dict(
            label="Buổi 2",
            start_at=s1.start_at,
            start_has_time=s1.start_has_time,
            end_at=s1.end_at,
            location_text=s1.location_text,
            campus_code=s1.campus_code,
        ),
        dict(
            label="Buổi 1",
            start_at=s0.start_at,
            start_has_time=s0.start_has_time,
            end_at=s0.end_at,
            location_text=s0.location_text,
            campus_code=s0.campus_code,
        ),
    ]
    activity = _make_incoming(env, row, incoming_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert result.changed_fields == [ActivityField.SESSIONS]
    assert db.deleted == []
    assert db.added_sessions == []
    assert s1.position == 0
    assert s1.id == pre_s1_id
    assert s0.position == 1
    assert s0.id == pre_s0_id


def test_deterministic_first_unused_with_position_tie_and_unsorted_children(env):
    """Unsorted scripted children with equal position/content deterministically match the lower ID first."""
    row = _make_target(env)
    t = base.NOW + timedelta(days=2)
    t_end = t + timedelta(hours=3)
    id_a = UUID("00000000-0000-0000-0000-000000000001")
    id_b = UUID("00000000-0000-0000-0000-000000000002")

    # Both sessions have identical position 0 and identical content
    s_a = fixtures._make_valid_orm_session(
        env.models, row.id, id=id_a, position=0, label="Hội nghị", start_at=t, end_at=t_end
    )
    s_b = fixtures._make_valid_orm_session(
        env.models, row.id, id=id_b, position=0, label="Hội nghị", start_at=t, end_at=t_end
    )
    # Provide children in reverse/unsorted order [s_b, s_a]
    children = [s_b, s_a]

    # Incoming has only 1 occurrence of "Hội nghị"
    incoming_sessions = [
        dict(
            label="Hội nghị",
            start_at=t,
            start_has_time=True,
            end_at=t_end,
            location_text=s_a.location_text,
            campus_code=s_a.campus_code,
        )
    ]
    activity = _make_incoming(env, row, incoming_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert result.changed_fields == [ActivityField.SESSIONS]
    # In loaded (position, id) order, s_a (id_a) is sorted first and matched; s_b is deleted.
    assert db.deleted == [s_b]
    assert db.added_sessions == []
    assert s_a.position == 0
    assert s_a.id == id_a


def test_duplicate_equal_content_deterministic_first_unused_identity(env):
    """Identical duplicate content deterministically matches the first unused old occurrence."""
    row = _make_target(env)
    t = base.NOW + timedelta(days=2)
    t_end = t + timedelta(hours=3)
    s0 = fixtures._make_valid_orm_session(
        env.models,
        row.id,
        position=0,
        label="Trùng",
        start_at=t,
        end_at=t_end,
        campus_code="NVL",
    )
    s1 = fixtures._make_valid_orm_session(
        env.models,
        row.id,
        position=1,
        label="Trùng",
        start_at=t,
        end_at=t_end,
        campus_code="NVL",
    )
    children = [s0, s1]
    pre_s0_id = s0.id
    pre_s1_id = s1.id

    # Incoming has three duplicates: first matches s0, second matches s1, third is fresh UUID
    incoming_sessions = [
        dict(
            label="Trùng",
            start_at=t,
            start_has_time=True,
            end_at=t_end,
            location_text=s0.location_text,
            campus_code="NVL",
        )
        for _ in range(3)
    ]
    activity = _make_incoming(env, row, incoming_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert result.changed_fields == [ActivityField.SESSIONS]
    assert db.deleted == []
    assert len(db.added_sessions) == 1
    third = db.added_sessions[0]
    assert third.position == 2
    assert third.id not in (pre_s0_id, pre_s1_id)
    assert s0.position == 0
    assert s0.id == pre_s0_id
    assert s1.position == 1
    assert s1.id == pre_s1_id


def test_all_common_session_columns_preserved_including_campus_code(env):
    """All 6 common session columns are preserved without loss, guessing, or trimming."""
    row = _make_target(env)
    t_start = base.NOW + timedelta(days=3)
    t_end = base.NOW + timedelta(days=3, hours=4)
    incoming_sessions = [
        dict(
            label="Tập huấn PCCC",
            start_at=t_start,
            start_has_time=True,
            end_at=t_end,
            location_text="Khuôn viên F",
            campus_code="NVL",
        )
    ]
    activity = _make_incoming(env, row, incoming_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=[], sessions=[])

    result = base.upsert(db, activity)

    assert result.changed_fields == [ActivityField.SESSIONS]
    assert len(db.added_sessions) == 1
    session = db.added_sessions[0]
    assert session.label == "Tập huấn PCCC"
    assert session.start_at == t_start
    assert session.start_has_time is True
    assert session.end_at == t_end
    assert session.location_text == "Khuôn viên F"
    assert session.campus_code == "NVL"


def test_date_only_timed_and_unknown_starts_precision_and_chronology(env):
    """Sessions with date-only, timed, and unknown starts validate precision and chronology."""
    row = _make_target(env)
    incoming_sessions = [
        dict(
            label="Buổi cả ngày",
            start_at=fixtures.VALID_VN_DATE_ONLY_UTC,
            start_has_time=False,
            end_at=None,
            location_text="Trường",
            campus_code=None,
        ),
        dict(
            label="Buổi chưa rõ giờ",
            start_at=None,
            start_has_time=False,
            end_at=None,
            location_text=None,
            campus_code=None,
        ),
    ]
    activity = _make_incoming(env, row, incoming_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=[], sessions=[])

    result = base.upsert(db, activity)
    assert result.decision == DuplicateDecision.SAME
    assert len(db.added_sessions) == 2


def test_user_provenance_becomes_ai_when_sessions_change_even_if_old_source_user(env):
    """When sessions change on same-URL refetch, SESSIONS provenance becomes AI even if USER."""
    row = _make_target(
        env, field_sources=service._to_json_value(initial_field_sources(ValueSource.USER))
    )
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=0, label="Cũ")
    children = [s0]
    incoming_sessions = [
        dict(
            label="Mới",
            start_at=s0.start_at,
            start_has_time=s0.start_has_time,
            end_at=s0.end_at,
            location_text=s0.location_text,
            campus_code=s0.campus_code,
        )
    ]
    activity = _make_incoming(env, row, incoming_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.changed_fields == [ActivityField.SESSIONS]
    assert row.field_sources[ActivityField.SESSIONS.value] == ValueSource.AI.value


def test_stable_identical_sessions_preserves_noncontiguous_positions_and_user_provenance(env):
    """A completely identical list is nochange: retains noncontiguous positions, no DB mutations."""
    row = _make_target(
        env, field_sources=service._to_json_value(initial_field_sources(ValueSource.USER))
    )
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=5, label="B1")
    s1 = fixtures._make_valid_orm_session(env.models, row.id, position=12, label="B2")
    children = [s0, s1]

    incoming_sessions = [
        dict(
            label="B1",
            start_at=s0.start_at,
            start_has_time=s0.start_has_time,
            end_at=s0.end_at,
            location_text=s0.location_text,
            campus_code=s0.campus_code,
        ),
        dict(
            label="B2",
            start_at=s1.start_at,
            start_has_time=s1.start_has_time,
            end_at=s1.end_at,
            location_text=s1.location_text,
            campus_code=s1.campus_code,
        ),
    ]
    activity = _make_incoming(env, row, incoming_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert result.changed_fields == []
    assert db.deleted == []
    assert db.added_sessions == []
    assert db.added_revisions == []
    assert s0.position == 5
    assert s1.position == 12
    assert row.field_sources[ActivityField.SESSIONS.value] == ValueSource.USER.value
    env.publisher.assert_not_called()


def test_source_only_nochange_leaves_sessions_untouched(env):
    """Identical refetch preserves all sessions and only updates source last_seen_at."""
    row = _make_target(env)
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=0)
    children = [s0]
    incoming_sessions = [
        dict(
            label=s0.label,
            start_at=s0.start_at,
            start_has_time=s0.start_has_time,
            end_at=s0.end_at,
            location_text=s0.location_text,
            campus_code=s0.campus_code,
        )
    ]
    activity = _make_incoming(env, row, incoming_sessions)
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.changed_fields == []
    assert db.deleted == []
    assert db.added_sessions == []
    assert len(db.sources) == 1
    assert "last_seen_at" in str(db.sources[0].compile(dialect=postgresql.dialect()))


def test_metadata_untouched_after_session_replacement(env):
    """Creator, confirmed_by, confirmed_at, status, and reject_reason remain completely untouched."""
    creator = uuid4()
    row = _make_target(
        env,
        created_by=creator,
        confirmed_by=creator,
        confirmed_at=base.NOW - timedelta(days=1),
        reject_reason=None,
        merged_into_id=None,
    )
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=0, label="Cũ")
    activity = _make_incoming(env, row, [])
    db = SessionScriptedDB(env, [row], target_row=row, children=[s0], sessions=[s0])

    base.upsert(db, activity)

    assert row.created_by == creator
    assert row.confirmed_by == creator
    assert row.confirmed_at == base.NOW - timedelta(days=1)
    assert row.status == ActivityStatus.PUBLISHED.value
    assert row.reject_reason is None
    assert row.merged_into_id is None


def test_mixed_scalar_and_sessions_change_single_revision_with_correct_classification(env):
    """Mixed scalar and session changes yield exactly one revision with significant=True, drl=True."""
    row = _make_target(env)
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=0, label="Buổi 1")
    children = [s0]

    incoming_sessions = [
        dict(
            label="Buổi 1 Đổi Tên",
            start_at=s0.start_at,
            start_has_time=s0.start_has_time,
            end_at=s0.end_at,
            location_text=s0.location_text,
            campus_code=s0.campus_code,
        )
    ]
    activity = _make_incoming(
        env, row, incoming_sessions, title="Tiêu đề mới cập nhật", summary="Tóm tắt mới"
    )
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert set(result.changed_fields) == {
        ActivityField.TITLE,
        ActivityField.SUMMARY,
        ActivityField.SESSIONS,
    }
    assert len(db.added_revisions) == 1
    revision = db.added_revisions[0]
    assert revision.is_significant is True  # SESSIONS is significant
    assert revision.drl_relevant is True  # TITLE is DRL-relevant
    assert row.embedding is None  # Title changed, embedding invalidated
    env.publisher.assert_called_once()


def test_public_upsert_exact_ordered_before_after_session_json_in_revision_and_event(env):
    """Record complete ordered UTC snapshots and detach each audit payload from the other."""
    row = _make_target(env)
    retained = fixtures._make_valid_orm_session(
        env.models, row.id, position=3, label="Phiên giữ lại", campus_code="NVL"
    )
    removed = fixtures._make_valid_orm_session(
        env.models,
        row.id,
        position=7,
        label="Phiên đã bỏ",
        start_at=fixtures.VALID_VN_DATE_ONLY_UTC,
        start_has_time=False,
        end_at=None,
        location_text=None,
        campus_code="LT",
    )
    retained_before = same_helpers.state(retained)
    removed_before = same_helpers.state(removed)
    new_session = dict(
        label="Phiên mới",
        start_at=datetime(2026, 11, 25, 5, 0, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 11, 25, 7, 0, tzinfo=UTC),
        location_text="Phòng Hội Thảo",
        campus_code="Q1",
    )
    activity = _make_incoming(
        env,
        row,
        [
            new_session,
            dict(
                label=retained.label,
                start_at=retained.start_at,
                start_has_time=retained.start_has_time,
                end_at=retained.end_at,
                location_text=retained.location_text,
                campus_code=retained.campus_code,
            ),
        ],
    )
    children = [removed, retained]
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert result.changed_fields == [ActivityField.SESSIONS]
    assert db.deleted == [removed]
    (added,) = db.added_sessions
    assert isinstance(added.id, UUID)
    assert added.id not in (retained_before["id"], removed_before["id"])
    added_expected = {**new_session, "id": added.id, "activity_id": row.id, "position": 0}
    retained_expected = {**retained_before, "position": 1}
    assert same_helpers.state(added) == added_expected
    assert same_helpers.state(retained) == retained_expected

    retained_json = {
        "id": str(retained_before["id"]),
        "label": "Phiên giữ lại",
        "start_at": "2026-11-25T01:30:00Z",
        "start_has_time": True,
        "end_at": "2026-11-25T04:30:00Z",
        "location_text": "Phòng F.102",
        "campus_code": "NVL",
    }
    removed_json = {
        "id": str(removed_before["id"]),
        "label": "Phiên đã bỏ",
        "start_at": "2026-11-24T17:00:00Z",
        "start_has_time": False,
        "end_at": None,
        "location_text": None,
        "campus_code": "LT",
    }
    added_json = {
        "id": str(added.id),
        "label": "Phiên mới",
        "start_at": "2026-11-25T05:00:00Z",
        "start_has_time": True,
        "end_at": "2026-11-25T07:00:00Z",
        "location_text": "Phòng Hội Thảo",
        "campus_code": "Q1",
    }
    expected_changes = [
        {
            "field": "sessions",
            "old": [retained_json, removed_json],
            "new": [added_json, retained_json],
        }
    ]

    (revision,) = db.added_revisions
    assert revision.activity_id == row.id
    assert revision.source_raw_announcement_id == base.RAW
    assert revision.changed_by is None
    assert revision.value_source == ValueSource.AI.value
    assert revision.reason == RevisionReason.REFETCH.value
    assert revision.is_significant is True
    assert revision.drl_relevant is False
    assert revision.changes == expected_changes

    env.publisher.assert_called_once()
    called_db, event = env.publisher.call_args.args
    assert called_db is db
    assert isinstance(event, ActivityChanged)
    assert event.activity_id == row.id
    assert event.revision_id == revision.id
    assert event.actor_user_id is None
    assert event.changed_fields == [ActivityField.SESSIONS]
    assert event.significant is True
    assert event.drl_relevant is False
    assert event.summary_vi == revision.change_summary
    (event_change,) = event.changes
    assert isinstance(event_change, FieldChange)
    assert event_change.model_dump(mode="json") == expected_changes[0]

    revision.changes[0]["old"][0]["campus_code"] = "REVISION"
    revision.changes[0]["new"][0]["location_text"] = "REVISION"
    assert event_change.model_dump(mode="json") == expected_changes[0]
    assert same_helpers.state(added) == added_expected
    assert same_helpers.state(retained) == retained_expected
    assert same_helpers.state(removed) == removed_before

    edited_revision = deepcopy(revision.changes)
    event_change.old[1]["campus_code"] = "EVENT"
    event_change.new[1]["label"] = "EVENT"
    assert revision.changes == edited_revision
    assert same_helpers.state(added) == added_expected
    assert same_helpers.state(retained) == retained_expected
    assert same_helpers.state(removed) == removed_before


def test_flush_happens_before_event_publishing(env):
    """The database session must be flushed before any event is published to the outbox."""
    row = _make_target(env)
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=0, label="B1")
    children = [s0]
    activity = _make_incoming(env, row, [])
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    flush_checked = False

    def publish_guard(session, event):
        nonlocal flush_checked
        assert session.flushed is True, "Flush must happen before outbox event publish"
        flush_checked = True

    env.publisher.side_effect = publish_guard

    base.upsert(db, activity)

    assert flush_checked is True
    env.publisher.side_effect = None


def test_different_source_changed_sessions_gate_fails_prewrite_after_staged_fill(env):
    """Different canonical URL with changed sessions fails prewrite even if earlier scalar fill was staged."""
    row = _make_target(env, summary=None, canonical_url="https://source-a.example")
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=0, label="B1")
    children = [s0]
    incoming_sessions = [
        dict(
            label="B1 Đổi Khác",
            start_at=s0.start_at,
            start_has_time=s0.start_has_time,
            end_at=s0.end_at,
            location_text=s0.location_text,
            campus_code=s0.campus_code,
        )
    ]
    # Incoming provides a new summary (scalar fill candidate) plus differing sessions from a different source
    activity = _make_incoming(
        env, row, incoming_sessions, summary="Tóm tắt mới có thể điền được nếu hợp lệ"
    )
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)
    before_state = same_helpers.state(row)

    with pytest.raises(
        RuntimeError, match="SAME update composite integration is pending: sessions"
    ):
        service.upsert_from_extraction(
            db, base.RAW, activity, base.ACTOR, "https://source-b.example"
        )

    # Prove no writes were staged or committed to parent row or DB
    assert row.summary is None  # Staged scalar fill was NOT written to parent row
    assert db.deleted == []
    assert db.added_sessions == []
    assert db.added_revisions == []
    assert db.sources == []
    assert db.flushed is False
    assert same_helpers.state(row) == before_state
    env.publisher.assert_not_called()


def test_invalid_incoming_session_end_precedes_start_fails_prewrite(env):
    """Incoming session with end_at < start_at fails validation prewrite."""
    row = _make_target(env)
    t = base.NOW + timedelta(days=2)
    invalid_sessions = [
        dict(
            label="Lỗi thứ tự",
            start_at=t,
            start_has_time=True,
            end_at=t - timedelta(hours=1),
            location_text="Phòng",
            campus_code="NVL",
        )
    ]
    db = SessionScriptedDB(env, [row], target_row=row, children=[], sessions=[])
    activity = _make_incoming(env, row, invalid_sessions)

    with pytest.raises(Exception) as exc:
        base.upsert(db, activity)
    assert "Thời gian kết thúc không được trước thời gian bắt đầu" in str(exc.value)


def test_invalid_existing_session_misowned_fails_closed_prewrite(env):
    """Database session with mismatched activity_id fails closed before any write."""
    row = _make_target(env)
    alien_id = uuid4()
    bad_session = fixtures._make_valid_orm_session(env.models, alien_id, position=0)
    children = [bad_session]
    activity = _make_incoming(env, row, [])
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    with pytest.raises(ValueError, match="Malformed or misowned.*session"):
        base.upsert(db, activity)

    assert db.deleted == []
    assert db.added_sessions == []


def test_invalid_existing_session_duplicate_ids_fails_prewrite(env):
    """Database returning duplicate session IDs fails closed before planning mutations."""
    row = _make_target(env)
    shared_id = uuid4()
    s0 = fixtures._make_valid_orm_session(env.models, row.id, position=0, id=shared_id)
    s1 = fixtures._make_valid_orm_session(env.models, row.id, position=1, id=shared_id)
    children = [s0, s1]
    activity = _make_incoming(env, row, [])
    db = SessionScriptedDB(env, [row], target_row=row, children=children, sessions=children)

    with pytest.raises(ValueError, match="Malformed or misowned.*session"):
        base.upsert(db, activity)

    assert db.deleted == []
    assert db.added_sessions == []


def test_unloaded_or_expired_session_attributes_fail_prewrite(env):
    """Session row with unloaded attributes fails closed without initiating SQL lazy load."""
    row = _make_target(env)
    child = fixtures._make_valid_orm_session(env.models, row.id)
    make_transient_to_detached(child)
    with Session() as s:
        s.add(child)
        s.expire(child, ["campus_code"])
        db = SessionScriptedDB(env, [row], target_row=row, children=[child], sessions=[child])
        with pytest.raises(ValueError, match="Projection requires loaded attributes: campus_code"):
            base.upsert(db, _make_incoming(env, row, []))


def test_driver_or_delete_or_add_or_flush_error_identity_propagation(env):
    """Database driver errors on source, add, delete, flush, or publisher propagate by exact identity."""
    row = _make_target(env)
    child = fixtures._make_valid_orm_session(env.models, row.id, position=0, label="B1")
    activity = _make_incoming(env, row, [])

    class CustomDBError(Exception):
        pass

    # Source statement execution error
    err_source = CustomDBError("source statement failed")
    db_source = SessionScriptedDB(
        env,
        [row],
        target_row=row,
        children=[child],
        sessions=[child],
        fail_at="source",
        error=err_source,
    )
    with pytest.raises(CustomDBError) as exc_info:
        base.upsert(db_source, activity)
    assert exc_info.value is err_source

    # Delete error
    err_del = CustomDBError("delete failed")
    db_del = SessionScriptedDB(
        env,
        [row],
        target_row=row,
        children=[child],
        sessions=[child],
        fail_at="delete",
        error=err_del,
    )
    with pytest.raises(CustomDBError) as exc_info:
        base.upsert(db_del, activity)
    assert exc_info.value is err_del

    # Add error
    err_add = CustomDBError("add failed")
    new_sessions = [
        dict(
            label="Mới",
            start_at=base.NOW + timedelta(days=3),
            start_has_time=True,
            end_at=base.NOW + timedelta(days=3, hours=2),
            location_text="Phòng B",
            campus_code="NVL",
        )
    ]
    db_add = SessionScriptedDB(
        env,
        [row],
        target_row=row,
        children=[],
        sessions=[],
        fail_at="add",
        error=err_add,
    )
    with pytest.raises(CustomDBError) as exc_info:
        base.upsert(db_add, _make_incoming(env, row, new_sessions))
    assert exc_info.value is err_add

    # Flush error
    err_flush = CustomDBError("flush failed")
    db_flush = SessionScriptedDB(
        env,
        [row],
        target_row=row,
        children=[child],
        sessions=[child],
        fail_at="flush",
        error=err_flush,
    )
    with pytest.raises(CustomDBError) as exc_info:
        base.upsert(db_flush, activity)
    assert exc_info.value is err_flush

    # Publisher error
    err_pub = CustomDBError("publisher error")
    db_pub = SessionScriptedDB(
        env,
        [row],
        target_row=row,
        children=[child],
        sessions=[child],
    )
    env.publisher.side_effect = err_pub
    try:
        with pytest.raises(CustomDBError) as exc_info:
            base.upsert(db_pub, activity)
        assert exc_info.value is err_pub
    finally:
        env.publisher.side_effect = None
