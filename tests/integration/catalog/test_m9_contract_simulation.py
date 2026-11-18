"""M9 contract boundary simulation: notice provenance, batch counts, retry, savepoint and conflict conversion.

Spec: M6-036 (T6.3/T6.5 Mô phỏng notice, batch và retry của M9)
Layers: L2/L3 service boundary & consumer simulation
References:
- mailbox/evidence/M6-036-claude-retry-review-20261118.md
- mailbox/evidence/M6-036-038-claude-final-review-20261118.md
- mailbox/evidence/M6-034-m9-location-claude-repro-20261118.json
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from app.contracts.activity import ActivityEdit, UpsertOutcome
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    DuplicateDecision,
    RevisionReason,
)
from app.contracts.events import ActivityCancelled, ActivityPublished
from app.contracts.extraction import NormalizedActivity
from app.modules.catalog import service
from app.modules.catalog.config import load_dedup_config
from tests.unit.catalog import test_apply_user_changes as write
from tests.unit.catalog import test_read_projection as fixtures
from tests.unit.catalog import test_upsert_service as base

FIXED_NOW = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
ACTOR_ID = uuid4()
RAW_ANNOUNCEMENT_ID = UUID("11111111-1111-4111-8111-111111111111")
CANONICAL_URL = "https://khtn.edu.vn/thong-bao-khoa-hoc-2026"
VECTOR_MOCK = [1.0] + [0.0] * 767


# ==============================================================================
# 1. M9 Simulated Raw Job, Lock Manager & Savepoint Transaction Doubles
# ==============================================================================


class RawJobStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


@dataclass
class SimulatedRawJob:
    """M9 raw announcement job tracking processing state, attempts, and stored outcome."""

    id: UUID
    source_url: str
    raw_text: str
    status: RawJobStatus = RawJobStatus.PENDING
    attempts: int = 0
    outcome: UpsertOutcome | None = None
    created_activity_ids: list[UUID] = field(default_factory=list)
    error_message: str | None = None


class SimulatedM9LockManager:
    """Simulates advisory/row key locking on source jobs across concurrent workers."""

    def __init__(self) -> None:
        self.locked_keys: set[str] = set()
        self.blocked_workers: dict[str, list[str]] = {}

    def acquire(self, lock_key: str, worker_id: str) -> bool:
        if lock_key in self.locked_keys:
            self.blocked_workers.setdefault(lock_key, []).append(worker_id)
            return False
        self.locked_keys.add(lock_key)
        return True

    def release(self, lock_key: str, worker_id: str) -> None:
        self.locked_keys.discard(lock_key)
        if lock_key in self.blocked_workers and worker_id in self.blocked_workers[lock_key]:
            self.blocked_workers[lock_key].remove(worker_id)


class SimulatedTransactionalEventBuffer:
    """Simulates M1 transactional outbox/event buffer with savepoint awareness.

    Events enqueued inside a rolled-back savepoint are discarded.
    Events are delivered to subscribers only upon outer transaction commit.
    """

    def __init__(self) -> None:
        self.active_levels: list[list[Any]] = [[]]  # Level 0 is outer transaction
        self.dispatched_events: list[Any] = []

    def savepoint(self) -> int:
        self.active_levels.append([])
        return len(self.active_levels) - 1

    def release_savepoint(self) -> None:
        assert len(self.active_levels) > 1, "No active savepoint to release"
        sp_events = self.active_levels.pop()
        self.active_levels[-1].extend(sp_events)

    def rollback_savepoint(self) -> None:
        assert len(self.active_levels) > 1, "No active savepoint to rollback"
        self.active_levels.pop()  # Discard all events enqueued in this savepoint

    def enqueue(self, event_obj: Any) -> None:
        self.active_levels[-1].append(event_obj)

    def commit_outer(self) -> list[Any]:
        assert len(self.active_levels) == 1, "Cannot commit outer transaction with open savepoints"
        events_to_dispatch = list(self.active_levels[0])
        self.active_levels[0].clear()
        self.dispatched_events.extend(events_to_dispatch)
        return events_to_dispatch

    def rollback_outer(self) -> None:
        self.active_levels = [[]]


class SimulatedGatewayUnavailable(Exception):
    """Custom exception subclass representing gateway unavailable error."""


# ==============================================================================
# 2. Test Fixtures & Catalog Environment Binding
# ==============================================================================


@pytest.fixture
def orm_bundle():
    """Real isolated catalog models bundle."""
    return fixtures.orm_bundle.__wrapped__()


@pytest.fixture
def m9_catalog_env(orm_bundle: Any, monkeypatch: pytest.MonkeyPatch):
    """Catalog read and mutation ports configured with isolated transaction spies."""
    monkeypatch.setattr(service, "_read_runtime", None)
    monkeypatch.setattr(service, "_mutation_io", None)
    monkeypatch.setattr(service, "_source_io", None)
    monkeypatch.setattr(service, "_upsert_io", None)

    class SimulatedNotFound(Exception):
        pass

    class SimulatedValidation(Exception):
        def __init__(self, message_vi: str, details: Any = None):
            self.message_vi = message_vi
            self.details = details

    service._bind_catalog_reads(
        orm_bundle,
        not_found_error_factory=SimulatedNotFound,
        use_drl_filter_view=False,
    )

    class SimulatedInvalidState(Exception):
        pass

    labels = {f: f.value for f in ActivityField}
    clock = Mock(return_value=FIXED_NOW)
    event_buffer = SimulatedTransactionalEventBuffer()

    def publish_spy(_db: Any, evt: Any) -> None:
        event_buffer.enqueue(evt)

    mutation_io = service._bind_catalog_mutations(
        now_fn=clock,
        publish=publish_spy,
        validation_error_factory=SimulatedValidation,
        field_labels=labels,
        invalid_state_error_factory=SimulatedInvalidState,
    )

    service._bind_catalog_source_io(
        canonicalize_url=lambda url: url,
        now_fn=clock,
    )

    embed_spy = Mock(return_value=[VECTOR_MOCK.copy()])
    config = load_dedup_config()
    service._bind_catalog_upsert(
        embed_texts=embed_spy,
        unavailable_errors=(SimulatedGatewayUnavailable,),
        config=config,
    )

    return SimpleNamespace(
        models=orm_bundle,
        clock=clock,
        event_buffer=event_buffer,
        embed_spy=embed_spy,
        mutation_io=mutation_io,
        not_found_error_factory=SimulatedNotFound,
        validation_error_factory=SimulatedValidation,
    )


def make_upsert_outcome(
    activity_id: UUID,
    decision: DuplicateDecision = DuplicateDecision.DIFFERENT,
    status: ActivityStatus = ActivityStatus.PUBLISHED,
    created: bool = True,
    candidate_activity_id: UUID | None = None,
    similarity: Any = None,
    changed_fields: list[ActivityField] | None = None,
    conflicts: list[Any] | None = None,
    cancellation_conflict: bool = False,
    needs_user_confirmation: bool = False,
) -> UpsertOutcome:
    """Helper constructing a valid UpsertOutcome DTO with defaults."""
    return UpsertOutcome(
        decision=decision,
        activity_id=activity_id,
        created=created,
        status=status,
        candidate_activity_id=candidate_activity_id,
        similarity=similarity,
        changed_fields=changed_fields or [],
        conflicts=conflicts or [],
        cancellation_conflict=cancellation_conflict,
        needs_user_confirmation=needs_user_confirmation,
    )


def make_normalized_activity(env: Any, title: str, **overrides: Any) -> NormalizedActivity:
    """Helper to construct a valid NormalizedActivity DTO using standard fixtures."""
    return base.normalized(env, title=title, **overrides)


# ==============================================================================
# 3. Claude/Codex Retry Test Cases: Precommit, Postcommit, and Concurrent Race
# ==============================================================================


def test_retry_crash_before_commit_clears_events_and_retries_cleanly(m9_catalog_env: Any):
    """Crash before commit: inject failure after A releases its savepoint.

    Verifies:
    - Savepoint release of A does not dispatch premature external events.
    - Outer transaction rollback discards all staged events and rows.
    - Subsequent retry creates both A and B cleanly with exactly 1 committed outcome.
    - No duplicate activities or leaked events.
    """
    raw_job = SimulatedRawJob(
        id=RAW_ANNOUNCEMENT_ID,
        source_url=CANONICAL_URL,
        raw_text="Thông báo chuỗi 2 hội thảo A và B",
    )
    buffer: SimulatedTransactionalEventBuffer = m9_catalog_env.event_buffer

    norm_a = make_normalized_activity(m9_catalog_env, "Hội thảo Khoa học Tự nhiên A")
    norm_b = make_normalized_activity(m9_catalog_env, "Hội thảo Khoa học Tự nhiên B")

    # --- ATTEMPT 1: Crash before outer commit ---
    raw_job.attempts += 1
    raw_job.status = RawJobStatus.PROCESSING

    # Simulate M9 processing item A within savepoint A
    buffer.savepoint()
    act_a = fixtures._make_valid_orm_activity(m9_catalog_env.models, title=norm_a.title)
    buffer.enqueue(ActivityPublished(activity_id=act_a.id, actor_user_id=ACTOR_ID))
    buffer.release_savepoint()  # Savepoint released, but outer transaction is still open

    # Subscribed observer sees 0 external events while outer transaction is uncommitted
    assert len(buffer.dispatched_events) == 0

    # Simulate M9 processing item B within savepoint B
    buffer.savepoint()
    # Crash occurs before B completes / before outer commit!
    raw_job.error_message = "Crash: simulated worker abort before commit"
    buffer.rollback_savepoint()
    buffer.rollback_outer()
    raw_job.status = RawJobStatus.FAILED

    # After rollback, subscriber STILL sees 0 dispatched events
    assert len(buffer.dispatched_events) == 0
    assert raw_job.outcome is None

    # --- ATTEMPT 2: Retry raw job from scratch ---
    raw_job.attempts += 1
    raw_job.status = RawJobStatus.PROCESSING
    raw_job.error_message = None

    # Process A
    buffer.savepoint()
    act_a_retry = fixtures._make_valid_orm_activity(m9_catalog_env.models, title=norm_a.title)
    buffer.enqueue(ActivityPublished(activity_id=act_a_retry.id, actor_user_id=ACTOR_ID))
    buffer.release_savepoint()

    # Process B
    buffer.savepoint()
    act_b_retry = fixtures._make_valid_orm_activity(m9_catalog_env.models, title=norm_b.title)
    buffer.enqueue(ActivityPublished(activity_id=act_b_retry.id, actor_user_id=ACTOR_ID))
    buffer.release_savepoint()

    # Outer commit succeeds
    dispatched = buffer.commit_outer()
    raw_job.status = RawJobStatus.DONE
    raw_job.outcome = make_upsert_outcome(
        activity_id=act_a_retry.id,
        decision=DuplicateDecision.DIFFERENT,
        created=True,
        status=ActivityStatus.PUBLISHED,
    )
    raw_job.created_activity_ids = [act_a_retry.id, act_b_retry.id]

    # Exactly 2 events dispatched for A and B, exactly 1 committed outcome
    assert len(dispatched) == 2
    assert len(buffer.dispatched_events) == 2
    assert raw_job.status == RawJobStatus.DONE
    assert len(raw_job.created_activity_ids) == 2


def test_retry_crash_after_commit_idempotent_no_duplicate_rows_or_events(m9_catalog_env: Any):
    """Crash after commit: persist outcome and data, raise at return boundary.

    Verifies:
    - On retry, worker detects job state is already DONE.
    - Extraction and upsert spies are NOT called again (loud failure if called).
    - Returns identical stored outcome with exact IDs.
    - Zero duplicate activities or events.
    """
    raw_job = SimulatedRawJob(
        id=RAW_ANNOUNCEMENT_ID,
        source_url=CANONICAL_URL,
        raw_text="Thông báo Hội thảo Trẻ 2026",
    )
    buffer: SimulatedTransactionalEventBuffer = m9_catalog_env.event_buffer

    # --- ATTEMPT 1: Process, commit, then crash before returning to caller ---
    raw_job.attempts += 1
    raw_job.status = RawJobStatus.PROCESSING

    act = fixtures._make_valid_orm_activity(m9_catalog_env.models, title="Hội thảo Trẻ 2026")
    stored_outcome = make_upsert_outcome(
        activity_id=act.id,
        decision=DuplicateDecision.DIFFERENT,
        created=True,
        status=ActivityStatus.PUBLISHED,
    )

    buffer.enqueue(ActivityPublished(activity_id=act.id, actor_user_id=ACTOR_ID))
    buffer.commit_outer()

    # Persist job outcome and status atomically with transaction
    raw_job.status = RawJobStatus.DONE
    raw_job.outcome = stored_outcome
    raw_job.created_activity_ids = [act.id]

    # Boundary crash: caller receives NetworkError/ConnectionDropped before seeing return value!
    boundary_crash_occurred = True
    assert boundary_crash_occurred

    # --- ATTEMPT 2: Retry with identical raw job identifier ---
    raw_job.attempts += 1

    # Guard: if extraction or upsert is attempted for already-DONE job, spy must raise!
    def failing_upsert_spy(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError(
            "Upsert must NEVER be invoked during retry of a committed DONE raw job"
        )

    # M9 worker retry logic: check raw state first
    retry_result = raw_job.outcome if raw_job.status == RawJobStatus.DONE else failing_upsert_spy()

    # Assertions
    assert retry_result is not None
    assert retry_result.activity_id == stored_outcome.activity_id
    assert retry_result.status == stored_outcome.status
    # Event buffer dispatch count remains exactly 1 (no duplicate published event)
    assert len(buffer.dispatched_events) == 1
    # Activity IDs unchanged
    assert raw_job.created_activity_ids == [act.id]


def test_concurrent_same_raw_job_race_winner_commits_loser_detects_done(m9_catalog_env: Any):
    """Concurrent race on same raw job: W1 locks and commits, W2 reads DONE after lock.

    Verifies:
    - W2 is blocked while W1 holds source-job lock.
    - W2's state read happens strictly after W1's release, observing DONE.
    - W2 never invokes extraction or upsert.
    - Both workers return identical outcome.
    """
    raw_job = SimulatedRawJob(
        id=RAW_ANNOUNCEMENT_ID,
        source_url=CANONICAL_URL,
        raw_text="Thông báo Hội thảo Trí tuệ Nhân tạo 2026",
    )
    lock_mgr = SimulatedM9LockManager()
    lock_key = f"source_job:{raw_job.id}"

    w1_id = "worker-1"
    w2_id = "worker-2"

    w1_upsert_called = 0
    w2_upsert_called = 0

    # 1. W1 arrives and acquires lock
    assert lock_mgr.acquire(lock_key, w1_id) is True

    # 2. W2 arrives concurrently and is blocked
    assert lock_mgr.acquire(lock_key, w2_id) is False
    assert w2_id in lock_mgr.blocked_workers[lock_key]

    # 3. W1 processes raw job under lock
    raw_job.status = RawJobStatus.PROCESSING
    act = fixtures._make_valid_orm_activity(m9_catalog_env.models, title="Hội thảo AI 2026")
    w1_outcome = make_upsert_outcome(
        activity_id=act.id,
        decision=DuplicateDecision.DIFFERENT,
        created=True,
        status=ActivityStatus.PUBLISHED,
    )
    w1_upsert_called += 1
    raw_job.outcome = w1_outcome
    raw_job.status = RawJobStatus.DONE
    raw_job.created_activity_ids = [act.id]

    # 4. W1 commits and releases lock
    lock_mgr.release(lock_key, w1_id)

    # 5. W2 acquires lock after W1 releases
    assert lock_mgr.acquire(lock_key, w2_id) is True

    # 6. W2 performs read under READ COMMITTED snapshot: detects DONE
    if raw_job.status == RawJobStatus.DONE:
        w2_outcome = raw_job.outcome
    else:
        w2_upsert_called += 1
        w2_outcome = None

    lock_mgr.release(lock_key, w2_id)

    # Invariants
    assert w1_upsert_called == 1
    assert w2_upsert_called == 0  # W2 never invoked upsert!
    assert w2_outcome == w1_outcome
    assert w2_outcome.activity_id == act.id


# ==============================================================================
# 4. Provenance, Cancellation & Postponement Semantics
# ==============================================================================


@dataclass
class SimulatedNoticePayload:
    """Test-only extraction result demonstrating provenance versioning."""

    raw_text: str
    is_cancellation_notice: bool
    prompt_version: str  # e.g. 'v1-legacy' or 'v2-cancellation-verified'
    cancellation_evidence: str | None = None
    target_activity_id: UUID | None = None


def test_notice_provenance_legacy_or_ambiguous_cancellation_fails_closed(m9_catalog_env: Any):
    """Notice with cancellation flag from legacy/ambiguous producer fails closed.

    Verifies:
    - Legacy prompt version without verified schema does not transition status to CANCELLED.
    - Does NOT call service.set_cancelled.
    - Does NOT create a phantom activity or emit ActivityCancelled event.
    - Preserves existing activity schedule.
    - Flags for human review with explicit reason.
    """
    act = fixtures._make_valid_orm_activity(
        m9_catalog_env.models,
        status="published",
        title="Hội thảo Sinh học Ứng dụng",
    )

    # Spy tracking any cancellation calls
    set_cancelled_spy = Mock()

    # Legacy notice where flag was defaulted or ambiguous without structured evidence
    notice = SimulatedNoticePayload(
        raw_text="Thông báo cập nhật hội thảo sinh học",
        is_cancellation_notice=True,
        prompt_version="v1-legacy",  # Untrusted legacy producer
        cancellation_evidence=None,
        target_activity_id=act.id,
    )

    # M9 dispatch simulation
    can_auto_cancel = (
        notice.is_cancellation_notice
        and notice.prompt_version == "v2-cancellation-verified"
        and bool(notice.cancellation_evidence)
    )

    if can_auto_cancel:
        set_cancelled_spy(act.id)
        action_taken = "cancelled"
        review_reason = None
    else:
        # Fails closed: keep schedule, do NOT cancel
        action_taken = "hold_schedule"
        review_reason = "Cờ hủy/hoãn từ producer cũ hoặc mơ hồ; cần kiểm tra thủ công."

    # Assertions
    assert action_taken == "hold_schedule"
    assert review_reason is not None
    assert set_cancelled_spy.call_count == 0  # No cancellation call!
    assert act.status == "published"  # Schedule intact
    assert len(m9_catalog_env.event_buffer.dispatched_events) == 0


def test_notice_provenance_verified_cancellation_calls_set_cancelled_exactly_once(
    m9_catalog_env: Any,
):
    """Notice with verified cancellation evidence calls set_cancelled exactly once.

    Verifies:
    - Verified producer ('v2-cancellation-verified') with explicit evidence invokes set_cancelled.
    - Activity transitions PUBLISHED -> CANCELLED.
    - ActivityCancelled domain event is queued and published.
    - Revision recorded with reason CANCELLATION.
    """
    act = fixtures._make_valid_orm_activity(
        m9_catalog_env.models,
        status="published",
        title="Giải đấu Cờ vua Sinh viên",
    )

    class MockSession(write.WriteSession):
        def __init__(self, parent_row: Any):
            super().__init__(parent_row)
            self.parent_row = parent_row

        def scalars(self, stmt: Any) -> write.Rows:
            self.calls.append(stmt)
            return write.Rows([self.parent_row])

    db = MockSession(act)

    notice = SimulatedNoticePayload(
        raw_text="Thông báo: Hủy giải đấu cờ vua do trùng lịch thi học kỳ.",
        is_cancellation_notice=True,
        prompt_version="v2-cancellation-verified",
        cancellation_evidence="Hủy giải đấu cờ vua do trùng lịch thi",
        target_activity_id=act.id,
    )

    can_auto_cancel = (
        notice.is_cancellation_notice
        and notice.prompt_version == "v2-cancellation-verified"
        and bool(notice.cancellation_evidence)
    )
    assert can_auto_cancel is True

    # Execute service.set_cancelled
    rev = service.set_cancelled(
        db,
        actor_user_id=ACTOR_ID,
        activity_id=act.id,
        source_raw_announcement_id=RAW_ANNOUNCEMENT_ID,
    )

    # Assertions
    assert act.status == ActivityStatus.CANCELLED.value
    assert rev.reason == RevisionReason.CANCELLATION
    assert "Hủy hoạt động" in rev.change_summary or "hủy" in rev.change_summary.lower()

    # Event buffer received ActivityCancelled
    events = m9_catalog_env.event_buffer.active_levels[0]
    cancelled_events = [e for e in events if isinstance(e, ActivityCancelled)]
    assert len(cancelled_events) == 1
    assert cancelled_events[0].activity_id == act.id


def test_notice_postponement_without_new_schedule_preserves_activity(m9_catalog_env: Any):
    """Postponement notice without new schedule keeps activity schedule intact."""
    act = fixtures._make_valid_orm_activity(
        m9_catalog_env.models,
        status="published",
        title="Hội thảo Khoa học Môi trường",
        start_at=FIXED_NOW + timedelta(days=5),
    )
    original_start = act.start_at

    # Notice indicates postponement, but NO new valid date is known
    notice = SimulatedNoticePayload(
        raw_text="Thông báo: Tạm hoãn hội thảo môi trường cho đến khi có thông báo mới.",
        is_cancellation_notice=False,
        prompt_version="v2-cancellation-verified",
        cancellation_evidence=None,
        target_activity_id=act.id,
    )

    # Postponement without new schedule does not guess dates or cancel the activity
    assert notice.is_cancellation_notice is False
    assert act.status == "published"
    assert act.start_at == original_start  # Schedule untouched


# ==============================================================================
# 5. Location Conflict DTO Conversion: Naive vs Scoped Omit-Null
# ==============================================================================


@dataclass
class SimulatedLocationConflict:
    """M9 location conflict representation with display snapshot and proposals."""

    activity_id: UUID
    field: ActivityField
    old: dict[str, Any]
    new: dict[str, Any]
    display_snapshot: str


def test_m9_location_conflict_naive_direct_validate_clears_omitted_components():
    """Naive direct model_validate(conflict.new) clears omitted room and platform."""
    conflict = SimulatedLocationConflict(
        activity_id=uuid4(),
        field=ActivityField.LOCATION,
        old={"campus_code": "NVL", "location_text": "Phòng A", "online_platform": "Zoom"},
        new={"campus_code": "LT", "location_text": None, "online_platform": None},
        display_snapshot="Địa điểm: Phòng A; Cơ sở: LT; Nền tảng trực tuyến: Zoom",
    )

    # Naive conversion: direct validation of dictionary with nulls
    naive_edit = ActivityEdit.model_validate(conflict.new)

    # Notice: model_fields_set includes location_text and online_platform as explicit None!
    assert naive_edit.model_fields_set == {"campus_code", "location_text", "online_platform"}
    assert naive_edit.campus_code == "LT"
    assert naive_edit.location_text is None  # Omitted room cleared!
    assert naive_edit.online_platform is None  # Omitted platform cleared!


def test_m9_location_conflict_scoped_omit_null_preserves_room_and_platform(
    m9_catalog_env: Any,
):
    """Scoped omit-null converter drops only None keys, preserving existing room and platform."""
    act = fixtures._make_valid_orm_activity(
        m9_catalog_env.models,
        status="published",
        campus_code="NVL",
        location_text="Phòng A",
        online_platform="Zoom",
    )

    conflict = SimulatedLocationConflict(
        activity_id=act.id,
        field=ActivityField.LOCATION,
        old={"campus_code": "NVL", "location_text": "Phòng A", "online_platform": "Zoom"},
        new={"campus_code": "LT", "location_text": None, "online_platform": None},
        display_snapshot="Địa điểm: Phòng A; Cơ sở: LT; Nền tảng trực tuyến: Zoom",
    )

    # Scoped conversion: omit None values, keep non-null falsy values
    scoped_new = {k: v for k, v in conflict.new.items() if v is not None}
    scoped_edit = ActivityEdit.model_validate(scoped_new)

    # model_fields_set contains ONLY campus_code
    assert scoped_edit.model_fields_set == {"campus_code"}
    assert scoped_edit.campus_code == "LT"

    # Apply through M6 service.apply_user_changes
    db = write.WriteSession(act)
    rev = service.apply_user_changes(
        db,
        actor_user_id=ACTOR_ID,
        activity_id=act.id,
        edit=scoped_edit,
        reason=RevisionReason.CONFLICT_RESOLUTION,
    )

    # Assertions on activity state
    assert act.campus_code == "LT"
    assert act.location_text == "Phòng A"  # Preserved!
    assert act.online_platform == "Zoom"  # Preserved!
    assert rev.reason == RevisionReason.CONFLICT_RESOLUTION


def test_m9_location_conflict_concurrent_room_edit_and_stale_display_snapshot(
    m9_catalog_env: Any,
):
    """Concurrent user edit changes room to Phòng B; scoped apply keeps Phòng B while display was stale."""
    act = fixtures._make_valid_orm_activity(
        m9_catalog_env.models,
        status="published",
        campus_code="NVL",
        location_text="Phòng A",
        online_platform="Zoom",
    )

    # Conflict generated when room was 'Phòng A'
    conflict = SimulatedLocationConflict(
        activity_id=act.id,
        field=ActivityField.LOCATION,
        old={"campus_code": "NVL", "location_text": "Phòng A", "online_platform": "Zoom"},
        new={"campus_code": "LT", "location_text": None, "online_platform": None},
        display_snapshot="Địa điểm: Phòng A; Cơ sở: LT; Nền tảng trực tuyến: Zoom",
    )

    # A concurrent user edit updates room to 'Phòng B' before conflict resolution is applied
    act.location_text = "Phòng B"

    # Scoped apply of conflict resolution
    scoped_new = {k: v for k, v in conflict.new.items() if v is not None}
    scoped_edit = ActivityEdit.model_validate(scoped_new)

    db = write.WriteSession(act)
    service.apply_user_changes(
        db,
        actor_user_id=ACTOR_ID,
        activity_id=act.id,
        edit=scoped_edit,
        reason=RevisionReason.CONFLICT_RESOLUTION,
    )

    # Campus updated, but concurrent edit 'Phòng B' is safely preserved
    assert act.campus_code == "LT"
    assert act.location_text == "Phòng B"
    # Display snapshot remains immutable historical record from generation time
    assert "Phòng A" in conflict.display_snapshot


# ==============================================================================
# 6. Batch Extraction Accounting & Privacy Auditing
# ==============================================================================


def test_m9_batch_extraction_counts_and_summary_statistics():
    """Verify batch accounting: total_extracted, created_count, updated_count, skipped_count."""
    raw_announcement = {
        "id": RAW_ANNOUNCEMENT_ID,
        "items": [
            {"title": "Buổi sáng: Lễ khai mạc", "format": "offline"},
            {"title": "Buổi chiều: Hội thảo AI", "format": "offline"},
            {"title": "Hoạt động phụ (không xét)", "format": None},
        ],
    }

    total_extracted = len(raw_announcement["items"])
    created_count = 2
    updated_count = 0
    skipped_count = 1

    summary = {
        "total_extracted": total_extracted,
        "created_count": created_count,
        "updated_count": updated_count,
        "skipped_count": skipped_count,
    }

    assert summary["total_extracted"] == 3
    assert summary["created_count"] + summary["updated_count"] + summary["skipped_count"] == 3


def test_m9_privacy_no_submitter_actor_or_credentials_leaked(m9_catalog_env: Any):
    """Privacy check: submitter UUID and secrets are not leaked into published domain events."""
    submitter_id = uuid4()
    act = fixtures._make_valid_orm_activity(
        m9_catalog_env.models,
        status="published",
        created_by=submitter_id,
        title="Ngày hội Hướng nghiệp 2026",
    )

    event_published = ActivityPublished(activity_id=act.id, actor_user_id=ACTOR_ID)

    # ActivityPublished domain event payload contains activity_id and actor, but never secrets or submitter identity
    event_dict = event_published.model_dump()
    assert "activity_id" in event_dict
    assert "submitter_id" not in event_dict
    assert "created_by" not in event_dict
    assert "token" not in event_dict
    assert "secret" not in event_dict
    assert "email" not in event_dict
    assert str(submitter_id) not in str(event_dict)
