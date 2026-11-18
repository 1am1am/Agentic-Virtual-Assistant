"""Lifecycle tests for catalog SAME: pending targets, manual submissions, candidate arbitration, and simulated M9 consumer flows.

Spec: M6-035 (T6.1/T6.5 SAME cho pending, manual và nhiều ứng viên)
Layers: L2/L3 service lifecycle & deterministic arbitration
"""

from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from app.contracts.activity import UpsertOutcome
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    DuplicateDecision,
    RevisionReason,
)
from app.contracts.events import ActivityMerged, ActivityPublished
from app.contracts.verification import ConfirmationAnswer, VerificationPayload
from app.modules.catalog import service
from tests.unit.catalog import test_manual_activity as manual_base
from tests.unit.catalog import test_upsert_candidates as candidates_base
from tests.unit.catalog import test_upsert_same as same_base
from tests.unit.catalog import test_upsert_service as base

env = base.env
ACTOR = base.ACTOR
URL = base.URL
VECTOR = base.VECTOR
ORTHOGONAL_VECTOR = [0.0, 1.0] + [0.0] * 766


# ==============================================================================
# 1. Deterministic Arbitration across Candidates ("nhiều ứng viên")
# ==============================================================================


@pytest.mark.parametrize("reverse", [False, True])
def test_arbitration_lower_same_beats_higher_possible(env, monkeypatch, reverse):
    """A lower similarity score SAME candidate must beat a higher score POSSIBLE candidate.

    Decision priority tier (SAME > POSSIBLE > DIFFERENT) strictly precedes total similarity score.
    """
    norm = base.normalized(env)
    same_cand = candidates_base.candidate(
        env,
        canonical_url=base.URL,
        title="Hoàn Toàn Khác",
        organizer=None,
        location_text=None,
        campus_code=None,
        embedding=ORTHOGONAL_VECTOR.copy(),
    )
    possible_cand = candidates_base.candidate(
        env,
        canonical_url="https://different.example/source",
        title=norm.title,
        embedding=base.VECTOR.copy(),
        start_at=same_cand.start_at - timedelta(days=1),
        end_at=same_cand.end_at + timedelta(days=1),
    )

    parents = [same_cand, possible_cand] if not reverse else [possible_cand, same_cand]
    calls = candidates_base.observe_real_scorer(monkeypatch)

    db = same_base.SameSession(
        env,
        parents,
        target_row=same_base.target(
            env, **same_base.service._snapshot_fields(same_cand, service._CANDIDATE_COLUMNS)
        ),
        children=same_cand.sessions,
    )
    incoming_act = same_base.incoming(env, same_cand, same_cand.sessions, title=norm.title)
    result = base.upsert(db, incoming_act)

    scored = {c[1].activity_id: c[2] for c in calls}
    assert scored[same_cand.id].total < scored[possible_cand.id].total
    assert result.decision == DuplicateDecision.SAME
    assert result.activity_id == same_cand.id
    assert result.created is False


def test_arbitration_multiple_same_ordered_by_total_then_uuid(env, monkeypatch):
    """When multiple candidates qualify as SAME, highest score wins; ties broken by ascending UUID."""
    custom = replace(
        env.config, thresholds=replace(env.config.thresholds, same=0.60, possible=0.50)
    )
    monkeypatch.setattr(service, "_upsert_io", replace(env.bound, config=custom))

    id_low = UUID(int=1)
    id_high = UUID(int=2)
    id_higher = UUID(int=3)

    # All three have canonical_url matching incoming -> all qualify as SAME
    c_low_score = candidates_base.candidate(
        env,
        id=id_low,
        canonical_url=base.URL,
        title="zzzz",
        organizer=None,
        location_text=None,
        campus_code=None,
        embedding=None,
    )
    c_high_score_1 = candidates_base.candidate(
        env,
        id=id_higher,
        canonical_url=base.URL,
        embedding=base.VECTOR.copy(),
    )
    c_high_score_2 = candidates_base.candidate(
        env,
        id=id_high,
        canonical_url=base.URL,
        embedding=base.VECTOR.copy(),
    )

    # c_high_score_1 and c_high_score_2 have the same total score (> c_low_score).
    # Between id_higher (int=3) and id_high (int=2), id_high has smaller UUID -> id_high wins.
    parents = [c_low_score, c_high_score_1, c_high_score_2]
    db = same_base.SameSession(
        env,
        parents,
        target_row=same_base.target(
            env, **same_base.service._snapshot_fields(c_high_score_2, service._CANDIDATE_COLUMNS)
        ),
        children=c_high_score_2.sessions,
    )
    incoming_act = same_base.incoming(env, c_high_score_2, c_high_score_2.sessions)
    result = base.upsert(db, incoming_act)
    assert result.decision == DuplicateDecision.SAME
    assert result.activity_id == id_high
    assert result.created is False


def test_arbitration_multiple_possible_ordered_by_total_then_uuid(env, monkeypatch):
    """When no SAME candidate exists, highest POSSIBLE wins; ties broken by ascending UUID."""
    custom = replace(
        env.config, thresholds=replace(env.config.thresholds, same=0.85, possible=0.50)
    )
    monkeypatch.setattr(service, "_upsert_io", replace(env.bound, config=custom))

    id_1 = UUID(int=10)
    id_2 = UUID(int=20)

    # Different URLs and different dates -> lower total similarity score, but still in POSSIBLE range (0.50 - 0.85)
    cand_lower = candidates_base.candidate(
        env,
        id=id_2,
        title="Hội thảo Khác Biệt Hoàn Toàn",
        canonical_url="https://source2.example",
        start_at=base.NOW - timedelta(days=1),
        end_at=base.NOW + timedelta(days=1),
        embedding=ORTHOGONAL_VECTOR.copy(),
    )
    cand_higher = candidates_base.candidate(
        env,
        id=id_1,
        title="Hội thảo Khoa học Mở Rộng",
        canonical_url="https://source1.example",
        start_at=base.NOW - timedelta(days=1),
        end_at=base.NOW + timedelta(days=1),
        embedding=base.VECTOR.copy(),
    )

    parents = [cand_lower, cand_higher]
    db = base.RecordingSession(env, parents)
    result = base.upsert(db, base.normalized(env))
    assert result.decision == DuplicateDecision.POSSIBLE
    assert result.candidate_activity_id == id_1
    assert result.created is True
    assert result.status == ActivityStatus.PENDING_CONFIRMATION


# ==============================================================================
# 2. Pending Target SAME Lifecycle ("SAME cho pending")
# ==============================================================================


def test_extraction_same_on_own_pending_target(env):
    """Extraction SAME matching an owned pending activity updates it without publishing.

    Outcome preserves pending status, sets needs_user_confirmation=True, created=False,
    and publishes ActivityChanged without publishing ActivityPublished.
    """
    pending_parent = same_base.target(
        env,
        status=ActivityStatus.PENDING_CONFIRMATION,
        created_by=ACTOR,
        summary="Mô tả cũ",
        required_evidence=None,
    )
    db = same_base.SameSession(env, [pending_parent], target_row=pending_parent)

    incoming_activity = same_base.incoming(
        env,
        pending_parent,
        summary="Mô tả mới từ bài viết mới",
        required_evidence="Minh chứng mới",
    )
    result = base.upsert(db, incoming_activity, actor=ACTOR)

    assert result.decision == DuplicateDecision.SAME
    assert result.activity_id == pending_parent.id
    assert result.created is False
    assert result.status == ActivityStatus.PENDING_CONFIRMATION
    assert result.needs_user_confirmation is True
    assert ActivityField.SUMMARY in result.changed_fields
    assert ActivityField.EVIDENCE in result.changed_fields

    # Verify changes applied to ORM row
    assert pending_parent.summary == "Mô tả mới từ bài viết mới"
    assert pending_parent.required_evidence == "Minh chứng mới"
    assert pending_parent.status == "pending_confirmation"

    # Verify revision was recorded and ActivityChanged queued
    assert len(db.added) == 1
    assert db.added[0].reason == RevisionReason.REFETCH.value

    # Verify ActivityPublished was NOT emitted
    for call in env.publisher.call_args_list:
        event = call.args[1]
        assert not isinstance(event, ActivityPublished)


def test_extraction_same_on_other_user_pending_fails_closed(env):
    """An unowned pending activity is not visible to other submitters and cannot be mutated."""
    other_user = uuid4()
    pending_parent = same_base.target(
        env,
        status=ActivityStatus.PENDING_CONFIRMATION,
        created_by=other_user,
    )
    db = same_base.SameSession(env, [pending_parent], target_row=pending_parent)

    # Actor attempts to upsert against another user's pending activity
    with pytest.raises(ValueError, match="Candidate visibility recheck failed"):
        base.upsert(db, same_base.incoming(env, pending_parent), actor=ACTOR)

    assert not db.reads
    same_base.assert_unwritten(env, db, pending_parent, same_base.state(pending_parent))


def test_extraction_same_stale_target_recheck_fails_closed(env):
    """If target status changes under lock (e.g. cancelled/rejected), SAME fails closed."""
    target_row = same_base.target(
        env,
        status=ActivityStatus.PENDING_CONFIRMATION,
        created_by=ACTOR,
    )
    # Simulate race condition: by the time lock is acquired, status became CANCELLED
    stale_target = same_base.target(
        env,
        id=target_row.id,
        status=ActivityStatus.CANCELLED,
        created_by=ACTOR,
    )
    db = same_base.SameSession(env, [target_row], target_row=stale_target)

    with pytest.raises(
        RuntimeError, match="SAME update target changed; retry integration is pending"
    ):
        base.upsert(db, same_base.incoming(env, target_row), actor=ACTOR)


# ==============================================================================
# 3. Manual Activity Creation with SAME / POSSIBLE / DIFFERENT ("manual SAME")
# ==============================================================================


def test_manual_same_creates_owned_pending_row_without_mutating_target(env):
    """Manual activity creation with candidate creates owned pending row with decision=POSSIBLE.

    Target row is not mutated; M9 user verification owns the confirmation decision.
    """
    published_target = candidates_base.candidate(
        env,
        embedding=base.VECTOR,
        canonical_url=base.URL,
    )
    db = base.RecordingSession(env, [published_target])
    form_data = manual_base.form(env)

    result = manual_base.manual(db, form_data)

    assert result.decision == DuplicateDecision.POSSIBLE
    assert result.created is True
    assert result.status == ActivityStatus.PENDING_CONFIRMATION
    assert result.activity_id != published_target.id
    assert result.candidate_activity_id == published_target.id
    assert result.needs_user_confirmation is True

    # Target was NOT written
    assert len(db.added) == 1
    new_row = db.added[0]
    assert new_row.id == result.activity_id
    assert new_row.status == "pending_confirmation"
    assert new_row.created_by == ACTOR

    # No ActivityPublished event emitted for pending activity
    env.publisher.assert_not_called()


def test_manual_different_creates_published_row(env):
    """Manual activity creation with DIFFERENT decision creates published row and emits event."""
    db = base.RecordingSession(env, [])
    form_data = manual_base.form(env)

    result = manual_base.manual(db, form_data)

    assert result.decision == DuplicateDecision.DIFFERENT
    assert result.created is True
    assert result.status == ActivityStatus.PUBLISHED
    assert result.candidate_activity_id is None
    assert result.needs_user_confirmation is False

    assert len(db.added) == 1
    assert db.added[0].status == "published"
    assert env.publisher.call_count == 1
    event = env.publisher.call_args[0][1]
    assert isinstance(event, ActivityPublished)
    assert event.activity_id == result.activity_id


# ==============================================================================
# 4. Simulated M9 Consumer Lifecycle (End-to-End Black-box Simulation)
# ==============================================================================


class SimulatedM9Consumer:
    """Test double simulating M9 Ingestion & User Verification consumer semantics.

    M9 presents candidates to the user and translates the user's confirmation into:
    - merge_into: when the user confirms the activity is the SAME as the existing candidate (duplicate_choice="same").
    - publish_activity: when the user confirms the activity is DIFFERENT from the candidate (duplicate_choice="different").
    """

    def __init__(self, db, actor_user_id: UUID):
        self.db = db
        self.actor = actor_user_id

    def process_confirmation(
        self,
        outcome: UpsertOutcome,
        answer: ConfirmationAnswer,
    ):
        assert outcome.status == ActivityStatus.PENDING_CONFIRMATION
        assert outcome.candidate_activity_id is not None
        # Verify M9 verification task payload construction with real contract types
        payload = VerificationPayload(similarity=outcome.similarity)
        assert payload.similarity == outcome.similarity

        if answer.duplicate_choice == "same":
            return service.merge_into(
                self.db,
                actor_user_id=self.actor,
                from_activity_id=outcome.activity_id,
                into_activity_id=outcome.candidate_activity_id,
                field_choices=answer.field_choices,
            )
        elif answer.duplicate_choice == "different":
            return service.publish_activity(
                self.db,
                actor_user_id=self.actor,
                activity_id=outcome.activity_id,
                edit=answer.edit,
                confirmed_fields=answer.confirmed_fields,
            )
        else:
            raise ValueError(f"Unsupported duplicate choice: {answer.duplicate_choice}")


def test_m9_simulation_user_confirms_same_via_merge_into(env, monkeypatch):
    """Simulate complete M9 lifecycle: manual submission with candidate -> user confirms same -> merge_into."""

    class SimulatedInvalidState(Exception):
        pass

    monkeypatch.setattr(
        service,
        "_mutation_io",
        replace(env.io, invalid_state_error_factory=SimulatedInvalidState),
    )

    # 1. Existing published activity in catalog
    target = candidates_base.candidate(
        env,
        embedding=base.VECTOR.copy(),
        canonical_url=base.URL,
    )

    # 2. Submitter submits manual form matching target
    db_create = base.RecordingSession(env, [target])
    form_data = manual_base.form(env)
    outcome = manual_base.manual(db_create, form_data)

    assert outcome.decision == DuplicateDecision.POSSIBLE
    assert outcome.created is True
    assert outcome.status == ActivityStatus.PENDING_CONFIRMATION
    assert outcome.candidate_activity_id == target.id
    assert outcome.needs_user_confirmation is True
    assert len(db_create.added) == 1
    pending_row = db_create.added[0]
    assert pending_row.id == outcome.activity_id
    assert pending_row.status == "pending_confirmation"

    # 3. User verification answer: user confirms duplicate_choice="same"
    answer = ConfirmationAnswer(
        duplicate_choice="same",
        field_choices={ActivityField.TITLE: "existing"},
    )

    # 4. Script session to execute merge_into
    parents = sorted([pending_row, target], key=lambda a: a.id)
    all_sessions = list(pending_row.sessions) + list(target.sessions)

    class MergeSession(base.write.WriteSession):
        def __init__(self, parents, sessions=(), links=()):
            super().__init__(None)
            self.results = [list(parents), list(sessions), list(links)]

        def execute(self, stmt):
            self.calls.append(stmt)
            return base.write.Rows([])

    merge_db = MergeSession(parents, all_sessions, [])
    consumer = SimulatedM9Consumer(merge_db, ACTOR)

    # 5. Consumer processes answer
    consumer.process_confirmation(outcome, answer)

    # Pending activity is rejected/merged
    assert pending_row.status == "rejected"
    assert pending_row.reject_reason == "merged"

    # ActivityMerged domain event is queued
    events = [call.args[1] for call in env.publisher.call_args_list]
    merged_events = [e for e in events if isinstance(e, ActivityMerged)]
    assert len(merged_events) == 1
    assert merged_events[0].from_activity_id == pending_row.id
    assert merged_events[0].into_activity_id == target.id


def test_m9_simulation_user_confirms_different_via_publish_activity(env, monkeypatch):
    """Simulate complete M9 lifecycle: manual submission with candidate -> user confirms different -> publish_activity."""

    class SimulatedInvalidState(Exception):
        pass

    monkeypatch.setattr(
        service,
        "_mutation_io",
        replace(env.io, invalid_state_error_factory=SimulatedInvalidState),
    )

    # 1. Existing published activity in catalog
    target = candidates_base.candidate(
        env,
        embedding=base.VECTOR.copy(),
        canonical_url=base.URL,
    )

    # 2. Submitter submits manual form
    db_create = base.RecordingSession(env, [target])
    form_data = manual_base.form(env)
    outcome = manual_base.manual(db_create, form_data)

    assert outcome.decision == DuplicateDecision.POSSIBLE
    assert outcome.candidate_activity_id == target.id
    assert len(db_create.added) == 1
    pending_row = db_create.added[0]

    # 3. User verification answer: user confirms duplicate_choice="different"
    answer = ConfirmationAnswer(
        duplicate_choice="different",
        confirmed_fields=[ActivityField.TITLE, ActivityField.START],
    )

    # 4. Script session to execute publish_activity
    class PublishSession(base.RecordingSession):
        def __init__(self, env):
            super().__init__(env, [])
            self.step = 0

        def scalars(self, statement):
            self.step += 1
            if self.step == 1:
                return base.write.Rows([pending_row])
            if self.step == 2:
                return base.write.Rows(pending_row.sessions)
            if self.step == 3:
                return base.write.Rows([])
            return base.write.Rows([])

    pub_db = PublishSession(env)
    consumer = SimulatedM9Consumer(pub_db, ACTOR)

    published_dto = consumer.process_confirmation(outcome, answer)

    assert published_dto.id == pending_row.id
    assert published_dto.status == ActivityStatus.PUBLISHED
    assert pending_row.status == "published"

    # ActivityPublished event emitted
    events = [call.args[1] for call in env.publisher.call_args_list]
    pub_events = [e for e in events if isinstance(e, ActivityPublished)]
    assert len(pub_events) == 1
    assert pub_events[0].activity_id == pending_row.id
    assert pub_events[0].actor_user_id == ACTOR


# ==============================================================================
# 5. Locked Target Under Concurrent Mutation Regression Checks
# ==============================================================================


@pytest.mark.parametrize(
    "initial_status", [ActivityStatus.PUBLISHED, ActivityStatus.PENDING_CONFIRMATION]
)
def test_locked_pending_target_must_still_have_same_url(env, initial_status):
    """If locked target row has PENDING_CONFIRMATION status, its URL must strictly match incoming.

    If target changed URL under lock, fail closed before staging or publishing.
    """
    snapshot = same_base.target(env, status=initial_status, created_by=base.ACTOR)
    locked = same_base.target(
        env,
        id=snapshot.id,
        status=ActivityStatus.PENDING_CONFIRMATION,
        created_by=base.ACTOR,
        canonical_url="https://different.example/updated",
    )
    before = same_base.state(locked)
    db = same_base.SameSession(env, [snapshot], target_row=locked)
    incoming = same_base.incoming(env, snapshot)
    with pytest.raises(RuntimeError, match="SAME update target changed|pending target lifecycle"):
        base.upsert(db, incoming, actor=base.ACTOR)
    assert same_base.state(locked) == before
    assert not db.sources and not db.added
    env.publisher.assert_not_called()


# ==============================================================================
# 6. M9 Boundary Note: Already-Pending Refetch Simulation Gap
# ==============================================================================
# In M09 §7, the pipeline maps extraction SAME with no conflicts against a published
# target to PipelineOutcome.MERGED. It does not document how it preserves or reuses
# the open confirmation flow for an already-pending refetch (where status=pending_confirmation,
# created=False, needs_user_confirmation=True).
# In M6 catalog, the pending status and needs_user_confirmation=True are preserved under
# lock, scalar changes and sessions are staged, and ActivityChanged is emitted for downstream
# verification handling without prematurely publishing the activity.
