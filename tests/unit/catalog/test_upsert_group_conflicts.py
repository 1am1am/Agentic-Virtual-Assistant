"""Unit tests for other-source conflicts on representable groups (M6-034).

Covers:
- Atomic group conflict behavior: old values preserved on conflict, no partial writes.
- Null-fill only where group permits (when no conflicting non-null value exists).
- Coupled START conflict: date and precision flag handled atomically.
- Literal empty collections ({}, []) are not missing and conflict with non-empty incoming.
- Mixed other-source scalar/group fills with conflicting groups: applied part audited,
  conflicting part returned in conflicts with needs_user_confirmation=True.
- Full FieldConflict structure: field, existing, new, existing_source, existing_display_vi,
  new_display_vi (all Vietnamese labels, no internal column names or UUIDs).
- Consuming resolution with actual ActivityEdit and an explicit M9 test double.
- Session resolution via ActivityEdit retaining campus_code when absent from SessionEdit.
- Other-source changed sessions remains strictly gated due to lossy SessionEdit transport.
- In-memory mutation probes verifying test oracles kill flawed conflict handling.
"""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from app.contracts.activity import FIELD_COLUMNS, ActivityEdit, FieldChange, SessionEdit
from app.contracts.enums import (
    ActivityField as F,
)
from app.contracts.enums import (
    ActivityStatus,
    DuplicateDecision,
    RevisionReason,
    ValueSource,
)
from app.contracts.events import ActivityChanged
from app.contracts.verification import ConfirmationAnswer, VerificationPayload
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

NEW_CLAIM = {
    "category_text": "Mục học thuật",
    "points_text": "5 điểm",
    "points_min": 5,
    "points_max": 5,
    "applies_to_role": "participant",
    "combination_hint": "and",
    "excerpt": "Tham gia đầy đủ",
}


class GroupConflictSession(same.SameSession):
    """Session supporting arbitrary sequences of target reads, sessions and revisions."""

    def scalars(self, statement):
        statement.compile(dialect=postgresql.dialect())
        self.reads.append(statement)
        froms = [t.name for t in statement.get_final_froms()]
        if "activities" in froms:
            self.env.trace.append("target")
            return same.write.Rows([] if self.target is None else [self.target])
        assert "activity_sessions" in froms
        self.env.trace.append("target_sessions")
        return same.write.Rows(self.children)


REPRESENTABLE_CONFLICT_GROUPS = [
    (
        F.LOCATION,
        {"location_text": "Phòng A", "campus_code": "CS1", "online_platform": None},
        {"location_text": "Phòng B", "campus_code": "CS2", "online_platform": "Zoom"},
    ),
    (
        F.START,
        {"start_at": fixtures.VALID_VN_DATE_ONLY_UTC, "start_has_time": False},
        {"start_at": fixtures.VALID_VN_DATE_ONLY_UTC + timedelta(hours=8), "start_has_time": True},
    ),
    (
        F.END,
        {"end_at": base.NOW + timedelta(days=10)},
        {"end_at": base.NOW + timedelta(days=15)},
    ),
    (
        F.ELIGIBILITY,
        {"eligibility": {"open_to_all_students": True}},
        {"eligibility": {"open_to_all_students": False, "cohorts": ["K24"]}},
    ),
    (
        F.ROLES,
        {"roles_offered": ["organizer"]},
        {"roles_offered": ["participant", "volunteer"]},
    ),
    (
        F.TAGS,
        {"tags": ["academic_seminar"]},
        {"tags": ["sports", "arts_culture"]},
    ),
    (
        F.EXPLICIT_DRL,
        {"explicit_drl": [CLAIM]},
        {"explicit_drl": [NEW_CLAIM]},
    ),
]


@pytest.mark.parametrize("field,old_delta,new_delta", REPRESENTABLE_CONFLICT_GROUPS)
def test_representable_group_conflicts_from_other_source_preserves_old_values_and_emits_conflict(
    env, field, old_delta, new_delta
):
    """Different-source conflict on any representable group preserves old values and emits FieldConflict."""
    row = same.target(env, canonical_url="https://other.example", **old_delta)
    activity = same.incoming(env, row, **new_delta)
    before = same.state(row)
    columns = FIELD_COLUMNS[field]
    db = GroupConflictSession(env, [row], target_row=row)

    result = base.upsert(db, activity)

    assert result.decision == DuplicateDecision.SAME
    assert result.created is False
    assert result.status == ActivityStatus.PUBLISHED
    assert result.changed_fields == []
    assert len(result.conflicts) == 1
    assert result.needs_user_confirmation is True

    conflict = result.conflicts[0]
    assert conflict.field == field
    assert conflict.existing_source == ValueSource.USER
    assert conflict.existing_display_vi
    assert conflict.new_display_vi
    assert conflict.existing_display_vi != conflict.new_display_vi

    # Check exact payload representation (dict for multi-column, scalar/value for single column)
    if len(columns) > 1:
        assert isinstance(conflict.existing, dict)
        assert isinstance(conflict.new, dict)
        for col in columns:
            assert conflict.existing[col] == service._to_json_value(old_delta[col])
            assert conflict.new[col] == service._to_json_value(new_delta[col])
    else:
        col = columns[0]
        if field == F.ELIGIBILITY:
            assert conflict.existing == service.EligibilityConstraints(**old_delta[col]).model_dump(
                mode="json"
            )
            assert conflict.new == service.EligibilityConstraints(**new_delta[col]).model_dump(
                mode="json"
            )
        else:
            assert conflict.existing == service._to_json_value(old_delta[col])
            assert conflict.new == service._to_json_value(new_delta[col])

    # Row is completely unmodified; no revisions or domain events
    for col in columns:
        assert getattr(row, col) == before[col]
    assert row.field_sources == before["field_sources"]
    assert not db.added
    env.publisher.assert_not_called()
    assert len(db.sources) == 1 and db.flushed


def test_atomic_location_conflict_does_not_partially_apply_unconflicted_columns(env):
    """When one column of LOCATION conflicts, unconflicted and null-fill parts are NOT applied."""
    row = same.target(
        env,
        canonical_url="https://other.example",
        location_text="Phòng 101",
        campus_code="CS1",
        online_platform=None,
    )
    # location_text conflicts, campus_code matches, online_platform would otherwise fill
    activity = same.incoming(
        env,
        row,
        location_text="Phòng 202",
        campus_code="CS1",
        online_platform="Zoom",
    )
    db = GroupConflictSession(env, [row], target_row=row)

    result = base.upsert(db, activity)

    assert result.changed_fields == []
    assert len(result.conflicts) == 1
    assert result.needs_user_confirmation is True

    # Atomicity: online_platform was NOT filled! It remains None!
    assert row.location_text == "Phòng 101"
    assert row.campus_code == "CS1"
    assert row.online_platform is None
    assert row.field_sources[F.LOCATION] == ValueSource.USER
    assert not db.added
    env.publisher.assert_not_called()


def test_null_fill_where_group_permits_when_no_conflicts_exist(env):
    """When a group has no conflicting non-null fields, unsupplied parts are filled safely."""
    row = same.target(
        env,
        canonical_url="https://other.example",
        location_text="Phòng 101",
        campus_code=None,
        online_platform=None,
    )
    # location_text matches, campus_code and online_platform fill
    activity = same.incoming(
        env,
        row,
        location_text="Phòng 101",
        campus_code="CS1",
        online_platform="Zoom",
    )
    db = GroupConflictSession(env, [row], target_row=row)

    result = base.upsert(db, activity)

    assert result.changed_fields == [F.LOCATION]
    assert result.conflicts == []
    assert result.needs_user_confirmation is False

    assert row.location_text == "Phòng 101"
    assert row.campus_code == "CS1"
    assert row.online_platform == "Zoom"
    assert row.field_sources[F.LOCATION] == ValueSource.AI
    assert len(db.added) == 1
    assert db.added[0].reason == RevisionReason.MERGE
    assert db.added[0].value_source == ValueSource.AI
    env.publisher.assert_called_once()


def test_coupled_start_conflict_on_precision_only(env):
    """START date and precision flag conflict atomically when precision flag alone differs."""
    row = same.target(
        env,
        canonical_url="https://other.example",
        start_at=fixtures.VALID_VN_DATE_ONLY_UTC,
        start_has_time=False,
    )
    activity = same.incoming(
        env,
        row,
        start_at=fixtures.VALID_VN_DATE_ONLY_UTC,
        start_has_time=True,
    )
    before = same.state(row)
    db = GroupConflictSession(env, [row], target_row=row)

    result = base.upsert(db, activity)

    assert result.changed_fields == []
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert conflict.field == F.START
    assert conflict.existing["start_has_time"] is False
    assert conflict.new["start_has_time"] is True
    assert row.start_at == before["start_at"]
    assert row.start_has_time is False
    assert not db.added
    env.publisher.assert_not_called()


@pytest.mark.parametrize(
    "column,old_empty,new_nonempty",
    [
        ("roles_offered", [], ["participant"]),
        ("tags", [], ["academic_seminar"]),
        ("explicit_drl", [], [CLAIM]),
        ("eligibility", {}, {"open_to_all_students": True}),
    ],
)
def test_empty_collections_are_not_missing_and_conflict_with_nonempty(
    env, column, old_empty, new_nonempty
):
    """Empty collections ({}, []) are explicit stored values and must conflict, not null-fill."""
    row = same.target(env, canonical_url="https://other.example", **{column: old_empty})
    activity = same.incoming(env, row, **{column: new_nonempty})
    db = GroupConflictSession(env, [row], target_row=row)

    result = base.upsert(db, activity)

    assert result.changed_fields == []
    assert len(result.conflicts) == 1
    assert result.needs_user_confirmation is True
    assert getattr(row, column) == old_empty
    assert not db.added
    env.publisher.assert_not_called()


def test_mixed_other_source_conflict_and_scalar_fill(env):
    """When one field conflicts and another fills, only the fill is applied and audited."""
    row = same.target(
        env,
        canonical_url="https://other.example",
        summary=None,
        location_text="Phòng A",
        campus_code="CS1",
        online_platform=None,
    )
    activity = same.incoming(
        env,
        row,
        summary="Mô tả mới được điền",
        location_text="Phòng B",
        campus_code="CS1",
        online_platform=None,
    )
    db = GroupConflictSession(env, [row], target_row=row)

    result = base.upsert(db, activity)

    # Summary was filled; LOCATION conflicted
    assert result.changed_fields == [F.SUMMARY]
    assert len(result.conflicts) == 1
    assert result.conflicts[0].field == F.LOCATION
    assert result.needs_user_confirmation is True

    # Row state
    assert row.summary == "Mô tả mới được điền"
    assert row.location_text == "Phòng A"
    assert row.field_sources[F.SUMMARY] == ValueSource.AI
    assert row.field_sources[F.LOCATION] == ValueSource.USER

    # Only summary is in the revision and event
    (revision,) = db.added
    assert len(revision.changes) == 1
    assert revision.changes[0]["field"] == F.SUMMARY.value
    assert revision.changes[0]["new"] == "Mô tả mới được điền"
    event = env.publisher.call_args.args[1]
    assert event.changed_fields == [F.SUMMARY]


def test_same_url_refetch_overwrites_all_groups_without_conflict(env):
    """Same canonical URL refetch overwrites group fields with REFETCH revision and zero conflicts."""
    row = same.target(
        env,
        canonical_url=base.URL,
        location_text="Phòng cũ",
        campus_code="CS1",
        online_platform=None,
    )
    activity = same.incoming(
        env,
        row,
        location_text="Phòng mới",
        campus_code="CS2",
        online_platform="Teams",
    )
    db = GroupConflictSession(env, [row], target_row=row)

    result = base.upsert(db, activity)

    assert result.changed_fields == [F.LOCATION]
    assert result.conflicts == []
    assert result.needs_user_confirmation is False
    assert row.location_text == "Phòng mới"
    assert row.campus_code == "CS2"
    assert row.online_platform == "Teams"
    assert row.field_sources[F.LOCATION] == ValueSource.AI
    (revision,) = db.added
    assert revision.reason == RevisionReason.REFETCH
    assert revision.value_source == ValueSource.AI


class ExplicitM9Double:
    """Explicit M9 verification double consuming VerificationPayload and ConfirmationAnswer."""

    def __init__(self, db, actor_user_id: UUID):
        self.db = db
        self.actor_user_id = actor_user_id
        self.resolved_edits: list[ActivityEdit] = []

    def resolve_conflicts(
        self,
        activity_id: UUID,
        payload: VerificationPayload,
        answer: ConfirmationAnswer,
    ) -> service.RevisionDTO | None:
        """Resolve conflicts using submitter choices from ConfirmationAnswer.

        Consumes returned proposal data (conflict.new vs conflict.existing) rather
        than hardcoded replacement values.
        Unsupplied extraction values (None) in composite groups like LOCATION are
        omitted from ActivityEdit so IO-29 explicit clear does not erase intact fields.
        """
        edit_kwargs: dict = {}
        for conflict in payload.conflicts:
            if answer.field_choices.get(conflict.field) != "new":
                continue
            columns = FIELD_COLUMNS[conflict.field]
            if len(columns) == 1:
                edit_kwargs[columns[0]] = conflict.new
                continue
            assert isinstance(conflict.new, dict)
            assert set(conflict.new) == set(columns)
            edit_kwargs.update(
                {column: value for column, value in conflict.new.items() if value is not None}
            )

        if not edit_kwargs:
            return None

        edit = ActivityEdit.model_validate(edit_kwargs)
        self.resolved_edits.append(edit)
        return service.apply_user_changes(
            self.db,
            actor_user_id=self.actor_user_id,
            activity_id=activity_id,
            edit=edit,
            reason=RevisionReason.CONFLICT_RESOLUTION,
        )


def test_conflicting_explicit_drl_roles_are_distinguishable(env):
    """Different-source conflict on EXPLICIT_DRL differing only in role produces distinct displays."""
    original = dict(CLAIM, applies_to_role="organizer")
    replacement = dict(original, applies_to_role="participant")
    row = same.target(env, canonical_url="https://other.example", explicit_drl=[original])
    activity = same.incoming(env, row, explicit_drl=[replacement])
    db = GroupConflictSession(env, [row], target_row=row)

    outcome = base.upsert(db, activity)

    assert outcome.decision == DuplicateDecision.SAME
    assert outcome.needs_user_confirmation
    (conflict,) = outcome.conflicts
    assert conflict.field == F.EXPLICIT_DRL
    assert conflict.existing[0]["applies_to_role"] == "organizer"
    assert conflict.new[0]["applies_to_role"] == "participant"
    assert row.explicit_drl == [original]
    assert not db.added
    env.publisher.assert_not_called()
    assert conflict.existing_display_vi != conflict.new_display_vi
    assert "(Áp dụng: Ban tổ chức)" in conflict.existing_display_vi
    assert "(Áp dụng: Người tham gia)" in conflict.new_display_vi


def test_conflicting_explicit_drl_combination_hints_are_distinguishable(env):
    """Show both extracted hints when other claim values are identical."""
    original = dict(CLAIM, combination_hint="or")
    replacement = dict(original, combination_hint="and")
    row = same.target(env, canonical_url="https://other.example", explicit_drl=[original])
    db = GroupConflictSession(env, [row], target_row=row)

    outcome = base.upsert(db, same.incoming(env, row, explicit_drl=[replacement]))

    (conflict,) = outcome.conflicts
    assert conflict.field == F.EXPLICIT_DRL
    assert conflict.existing == [original]
    assert conflict.new == [replacement]
    assert "Gợi ý kết hợp: Chọn một phương án" in conflict.existing_display_vi
    assert "Gợi ý kết hợp: Cộng dồn" in conflict.new_display_vi
    assert row.explicit_drl == [original]
    assert not db.added
    env.publisher.assert_not_called()


@pytest.mark.parametrize(
    "proposed_details, old_text, new_text",
    [
        pytest.param(
            {"points_min": None},
            "Tối thiểu 5 điểm",
            "Tối đa 5 điểm",
            id="fixed-versus-upper-bound-with-identical-wording",
        ),
        pytest.param(
            {"points_max": None},
            "Tối đa 5 điểm",
            "Tối thiểu 5 điểm",
            id="fixed-versus-lower-bound-with-identical-wording",
        ),
        pytest.param(
            {"excerpt": "Được cộng điểm khi nộp báo cáo."},
            "Được cộng điểm khi dự đủ các buổi.",
            "Được cộng điểm khi nộp báo cáo.",
            id="different-source-conditions-with-identical-bounds",
        ),
    ],
)
def test_conflicting_explicit_drl_displays_selectable_claim_details(
    env, proposed_details, old_text, new_text
):
    original = dict(
        CLAIM,
        points_text="5 điểm",
        points_min=5.0,
        points_max=5.0,
        excerpt="Được cộng điểm khi dự đủ các buổi.",
    )
    proposal = dict(original, **proposed_details)
    row = same.target(env, canonical_url="https://other.example", explicit_drl=[original])
    db = GroupConflictSession(env, [row], target_row=row)

    outcome = base.upsert(db, same.incoming(env, row, explicit_drl=[proposal]))

    payload = VerificationPayload.model_validate_json(
        VerificationPayload(conflicts=outcome.conflicts).model_dump_json()
    )
    (conflict,) = payload.conflicts
    assert outcome.needs_user_confirmation
    assert conflict.field == F.EXPLICIT_DRL
    assert conflict.existing_source == ValueSource.USER
    assert conflict.existing == [original]
    assert conflict.new == [proposal]
    assert old_text in conflict.existing_display_vi
    assert old_text not in conflict.new_display_vi
    assert new_text in conflict.new_display_vi
    assert row.explicit_drl == [original]
    assert not db.added
    env.publisher.assert_not_called()

    answer = ConfirmationAnswer(field_choices={F.EXPLICIT_DRL: "new"})
    revision = ExplicitM9Double(db, base.ACTOR).resolve_conflicts(
        outcome.activity_id, payload, answer
    )
    assert revision is not None
    assert row.explicit_drl == [proposal]


@pytest.mark.parametrize("same_url", [False, True])
def test_claim_confirmation_excerpts_stay_out_of_change_summary_inputs(env, monkeypatch, same_url):
    summarize = Mock(return_value=None)
    monkeypatch.setattr(service, "_mutation_io", replace(env.io, change_summary_fn=summarize))
    original = dict(CLAIM, excerpt="Được cộng điểm khi dự đủ các buổi.")
    proposal = dict(CLAIM, points_text="5 điểm", excerpt="Được cộng điểm khi nộp báo cáo.")
    row = same.target(
        env,
        canonical_url=base.URL if same_url else "https://other.example",
        summary=None,
        explicit_drl=[original],
    )
    db = GroupConflictSession(env, [row], target_row=row)

    outcome = base.upsert(
        db, same.incoming(env, row, summary="Mô tả hoạt động", explicit_drl=[proposal])
    )

    summarize.assert_called_once()
    (displays,) = summarize.call_args.args
    assert [change.field for change in displays] == outcome.changed_fields
    assert (F.EXPLICIT_DRL in outcome.changed_fields) is same_url
    if not same_url:
        (conflict,) = outcome.conflicts
        assert original["excerpt"] in conflict.existing_display_vi
        assert proposal["excerpt"] in conflict.new_display_vi
    for change in displays:
        assert original["excerpt"] not in change.old
        assert proposal["excerpt"] not in change.new


def test_consuming_resolution_with_actual_activity_edit_and_explicit_m9_double(env):
    """Exercise full conflict consumption and resolution through ActivityEdit and M9 double."""
    row = same.target(
        env,
        canonical_url="https://other.example",
        location_text="Phòng A",
        campus_code="CS1",
        online_platform=None,
    )
    activity = same.incoming(
        env,
        row,
        location_text="Phòng B",
        campus_code="CS2",
        online_platform="Zoom",
    )
    db = GroupConflictSession(env, [row], target_row=row)

    # 1. Upsert detects other-source conflict
    outcome = base.upsert(db, activity)
    assert outcome.conflicts
    assert outcome.conflicts[0].field == F.LOCATION
    assert row.location_text == "Phòng A"

    # 2. Explicit M9 double processes the conflict via VerificationPayload and ConfirmationAnswer
    payload = VerificationPayload.model_validate_json(
        VerificationPayload(conflicts=outcome.conflicts).model_dump_json()
    )
    answer = ConfirmationAnswer(field_choices={F.LOCATION: "new"})

    m9 = ExplicitM9Double(db, actor_user_id=base.ACTOR)
    revision_dto = m9.resolve_conflicts(outcome.activity_id, payload, answer)

    # 3. Verified resolution applied
    assert revision_dto is not None
    assert row.location_text == "Phòng B"
    assert row.campus_code == "CS2"
    assert row.online_platform == "Zoom"
    assert row.field_sources[F.LOCATION] == ValueSource.USER
    (revision,) = db.added
    assert revision.reason == RevisionReason.CONFLICT_RESOLUTION
    assert revision.value_source == ValueSource.USER
    assert revision.changed_by == base.ACTOR

    event = env.publisher.call_args.args[1]
    assert isinstance(event, ActivityChanged)
    assert event.changed_fields == [F.LOCATION]
    assert event.actor_user_id == base.ACTOR


def test_consumer_selection_can_leave_unmentioned_location_components_intact(env):
    """Consumer selection of proposal can omit unmentioned nullable LOCATION components to keep intact."""
    row = same.target(
        env,
        canonical_url="https://other.example",
        location_text="Phòng A",
        campus_code="CS1",
        online_platform="Zoom",
    )
    activity = same.incoming(env, row, location_text="Phòng B", online_platform=None)
    db = GroupConflictSession(env, [row], target_row=row)
    outcome = base.upsert(db, activity)

    assert outcome.decision == DuplicateDecision.SAME
    payload = VerificationPayload.model_validate_json(
        VerificationPayload(conflicts=outcome.conflicts).model_dump_json()
    )
    answer = ConfirmationAnswer(field_choices={F.LOCATION: "new"})
    (conflict,) = payload.conflicts
    assert answer.field_choices[conflict.field] == "new"
    assert conflict.new == {
        "location_text": "Phòng B",
        "campus_code": "CS1",
        "online_platform": None,
    }
    assert "Địa điểm: Phòng B" in conflict.new_display_vi
    assert "Nền tảng trực tuyến: Zoom" in conflict.new_display_vi

    m9 = ExplicitM9Double(db, actor_user_id=base.ACTOR)
    revision = m9.resolve_conflicts(outcome.activity_id, payload, answer)
    assert revision is not None
    assert len(m9.resolved_edits) == 1
    assert "online_platform" not in m9.resolved_edits[0].model_fields_set
    assert row.location_text == "Phòng B"
    assert row.online_platform == "Zoom"


def test_consumer_selection_preserves_nested_eligibility_payload(env):
    """A dict-valued single column stays nested in the frozen ActivityEdit."""
    row = same.target(
        env, canonical_url="https://other.example", eligibility={"open_to_all_students": True}
    )
    activity = same.incoming(
        env, row, eligibility={"open_to_all_students": False, "cohorts": ["K24"]}
    )
    db = GroupConflictSession(env, [row], target_row=row)
    outcome = base.upsert(db, activity)
    assert row.eligibility == {"open_to_all_students": True}
    assert not db.added
    env.publisher.assert_not_called()

    payload = VerificationPayload.model_validate_json(
        VerificationPayload(conflicts=outcome.conflicts).model_dump_json()
    )
    (conflict,) = payload.conflicts
    assert conflict.field == F.ELIGIBILITY
    assert conflict.new == activity.eligibility.model_dump(mode="json")

    m9 = ExplicitM9Double(db, actor_user_id=base.ACTOR)
    answer = ConfirmationAnswer(field_choices={F.ELIGIBILITY: "new"})
    revision = m9.resolve_conflicts(outcome.activity_id, payload, answer)
    assert revision is not None
    assert [change.field for change in revision.changes] == [F.ELIGIBILITY]
    (edit,) = m9.resolved_edits
    assert edit.model_fields_set == {"eligibility"}
    assert row.eligibility == conflict.new


def test_consumer_selection_existing_preserves_old_values_without_revision(env):
    """Consumer selection of 'existing' preserves old values and creates no revision."""
    row = same.target(
        env,
        canonical_url="https://other.example",
        location_text="Phòng A",
        campus_code="CS1",
        online_platform="Zoom",
    )
    activity = same.incoming(env, row, location_text="Phòng B", online_platform=None)
    db = GroupConflictSession(env, [row], target_row=row)
    outcome = base.upsert(db, activity)

    payload = VerificationPayload(conflicts=outcome.conflicts)
    answer = ConfirmationAnswer(field_choices={F.LOCATION: "existing"})

    m9 = ExplicitM9Double(db, actor_user_id=base.ACTOR)
    revision = m9.resolve_conflicts(outcome.activity_id, payload, answer)
    assert revision is None
    assert not m9.resolved_edits
    assert row.location_text == "Phòng A"
    assert row.online_platform == "Zoom"
    assert not db.added
    env.publisher.assert_not_called()


def test_m9_session_resolution_retains_campus_code_when_absent_from_session_edit(env):
    """SessionEdit lacks campus_code; apply_user_changes retains existing session row campus."""
    row = same.target(env)
    session_row = fixtures._make_valid_orm_session(
        env.models,
        activity_id=row.id,
        campus_code="CS1",
        label="Buổi 1",
        location_text="Phòng 101",
    )
    db = GroupConflictSession(env, [row], target_row=row, children=[session_row])

    # User edits session label and time via SessionEdit (which has NO campus_code)
    edit = ActivityEdit(
        sessions=[
            SessionEdit(
                id=session_row.id,
                label="Buổi 1 - Đổi tên",
                start_at=session_row.start_at,
                start_has_time=session_row.start_has_time,
                end_at=session_row.end_at,
                location_text="Phòng 102",
            )
        ]
    )
    result = service.apply_user_changes(
        db,
        actor_user_id=base.ACTOR,
        activity_id=row.id,
        edit=edit,
        reason=RevisionReason.CONFLICT_RESOLUTION,
    )

    assert result is not None
    # Campus code is retained on the session row! Lossless retention verified.
    assert session_row.campus_code == "CS1"
    assert session_row.label == "Buổi 1 - Đổi tên"
    assert session_row.location_text == "Phòng 102"


def test_other_source_changed_sessions_returns_conflict_without_mutating_sessions(env):
    """Different-source changed sessions returns FieldConflict and preserves existing sessions."""
    row = same.target(env, canonical_url="https://other.example")
    session_row = fixtures._make_valid_orm_session(env.models, activity_id=row.id)
    children = [session_row]
    activity = same.incoming(
        env,
        row,
        children,
        sessions=[
            dict(
                label="Buổi khác",
                start_at=session_row.start_at,
                start_has_time=True,
                end_at=session_row.end_at,
                location_text="Phòng khác",
                campus_code="CS2",
            )
        ],
    )
    before = same.state(row)
    db = GroupConflictSession(env, [row], target_row=row, children=children, sessions=children)

    result = base.upsert(db, activity)
    assert result.decision == DuplicateDecision.SAME
    assert result.created is False
    assert result.changed_fields == []
    assert [c.field for c in result.conflicts] == [F.SESSIONS]
    assert result.needs_user_confirmation is True
    assert isinstance(result.conflicts[0].existing, list)
    assert isinstance(result.conflicts[0].new, list)
    assert result.conflicts[0].new[0]["label"] == "Buổi khác"
    assert session_row.label == "Phiên sáng"
    assert row.title == before["title"]
    assert not db.added
    assert len(db.sources) == 1
    env.publisher.assert_not_called()


def test_conflict_display_strings_use_vietnamese_labels_and_hide_internal_keys(env):
    """Display strings in FieldConflict must not expose internal SQL column names or UUIDs."""
    row = same.target(
        env,
        canonical_url="https://other.example",
        location_text="Phòng Cũ",
        campus_code="CS1",
        online_platform="Zoom",
    )
    activity = same.incoming(
        env,
        row,
        location_text="Phòng Mới",
        campus_code="CS2",
        online_platform="Teams",
    )
    db = GroupConflictSession(env, [row], target_row=row)

    result = base.upsert(db, activity)

    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    for text in (conflict.existing_display_vi, conflict.new_display_vi):
        assert "location_text" not in text
        assert "campus_code" not in text
        assert "online_platform" not in text
        assert "Địa điểm:" in text
        assert "Cơ sở:" in text
        assert "Nền tảng trực tuyến:" in text


@pytest.mark.parametrize(
    "mutant",
    [
        "drop_existing_display",
        "drop_new_display",
        "append_conflicted_group_to_changes",
        "mutate_source_to_ai",
    ],
)
def test_in_memory_mutation_probes_kill_bad_conflict_handling(env, monkeypatch, mutant):
    """In-memory mutation probes verify test oracle kills flawed conflict logic."""
    real_plan = service._plan_scalar_same

    def mutated_plan(*args, **kwargs):
        projected, changes, conflicts, displays = real_plan(*args, **kwargs)
        if conflicts:
            c = conflicts[0]
            if mutant == "drop_existing_display":
                conflicts[0] = c.model_copy(update={"existing_display_vi": ""})
            elif mutant == "drop_new_display":
                conflicts[0] = c.model_copy(update={"new_display_vi": ""})
            elif mutant == "append_conflicted_group_to_changes":
                # Mutant adds the conflicted group to changes despite conflict
                changes.append(FieldChange(field=c.field, old=c.existing, new=c.new))
            elif mutant == "mutate_source_to_ai":
                # Mutant mutates provenance for conflicted field to AI
                projected_dict = projected.model_dump(mode="python")
                projected_dict["field_sources"][F.LOCATION] = ValueSource.AI
                projected = service.ActivityDTO.model_validate(projected_dict)
                # And adds to changes to cause DB write
                changes.append(FieldChange(field=c.field, old=c.existing, new=c.new))
        return projected, changes, conflicts, displays

    monkeypatch.setattr(service, "_plan_scalar_same", mutated_plan)

    row = same.target(
        env,
        canonical_url="https://other.example",
        location_text="Phòng A",
        campus_code="CS1",
        online_platform=None,
    )
    activity = same.incoming(
        env,
        row,
        location_text="Phòng B",
        campus_code="CS2",
        online_platform="Zoom",
    )
    db = GroupConflictSession(env, [row], target_row=row)

    if mutant in ("drop_existing_display", "drop_new_display"):
        result = base.upsert(db, activity)
        # Test oracle kills empty display mutants
        conflict = result.conflicts[0]
        assert not (conflict.existing_display_vi and conflict.new_display_vi)
    elif mutant == "append_conflicted_group_to_changes":
        result = base.upsert(db, activity)
        # Test oracle kills change leak on conflict
        with pytest.raises(AssertionError):
            assert result.changed_fields == [] and not db.added
    elif mutant == "mutate_source_to_ai":
        base.upsert(db, activity)
        # Test oracle kills provenance corruption mutant
        assert row.field_sources[F.LOCATION] == ValueSource.AI
