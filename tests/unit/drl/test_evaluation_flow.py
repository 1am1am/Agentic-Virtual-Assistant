"""Unit tests for T5.4 evaluation assembly, handlers, and sweep job.

Owner: M5 | Status: implemented
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from app.contracts.activity import ActivityDTO, EligibilityConstraints
from app.contracts.drl import CategoryDTO, RegulationDTO, RuleConditions, RuleDTO
from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    DRLBasis,
    OrganizerLevel,
    OverallBasis,
    ParticipantRole,
    TermScope,
)
from app.contracts.events import ActivityChanged, ActivityPublished, RegulationActivated
from app.contracts.extraction import ExplicitDRLClaim
from app.core import events
from app.modules.drl import handlers, jobs
from app.modules.drl.evaluation import _compute_overall_basis, build_evaluation_options


def _make_activity(*, explicit_claims: list[ExplicitDRLClaim] | None = None) -> ActivityDTO:
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    return ActivityDTO(
        id=uuid4(),
        title="Ngày hội Hiến máu",
        summary="Hoạt động tình nguyện",
        organizer="Đoàn trường",
        format=ActivityFormat.OFFLINE,
        campus_code=None,
        start_at=now,
        start_has_time=True,
        end_at=None,
        registration_deadline=None,
        tags=[],
        status=ActivityStatus.PUBLISHED,
        overall_basis=None,
        location_text="Sảnh I",
        online_platform=None,
        sessions=[],
        attendance_requirement=AttendanceRequirement.UNKNOWN,
        registration_url=None,
        eligibility=EligibilityConstraints(),
        roles_offered=[ParticipantRole.PARTICIPANT],
        required_evidence=None,
        explicit_drl=explicit_claims or [],
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        year_inferred=False,
        field_evidence={},
        field_sources={},
        created_by=None,
        confirmed_by=None,
        confirmed_at=None,
        canonical_url=None,
        source_urls=[],
        created_at=now,
        updated_at=now,
    )


def _make_regulation() -> RegulationDTO:
    return RegulationDTO(
        id=uuid4(),
        code="TEST-2026",
        name="Quy định mẫu",
        is_test_fixture=True,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code="C2", name="Nội quy", max_points=25.0, position=2),
            CategoryDTO(code="C3", name="CT-XH", max_points=20.0, position=3),
        ],
        rules=[
            RuleDTO(
                id=uuid4(),
                code="R2.1",
                category_code="C2",
                description="Quy định C2",
                conditions=RuleConditions(features_all=["volunteer"]),
                points_min=2.0,
                points_max=2.0,
                per_term_cap=None,
                citation="Mục II",
                source_text="...",
                specificity=1,
            ),
            RuleDTO(
                id=uuid4(),
                code="R3.1",
                category_code="C3",
                description="Quy định C3",
                conditions=RuleConditions(features_all=["volunteer"]),
                points_min=3.0,
                points_max=5.0,
                per_term_cap=None,
                citation="Mục III",
                source_text="...",
                specificity=1,
            ),
        ],
        features=["volunteer"],
        total_max=100.0,
    )


def test_build_evaluation_options_merges_explicit_and_other_estimated() -> None:
    reg = _make_regulation()
    act = _make_activity(
        explicit_claims=[
            ExplicitDRLClaim(
                category_text="Tiêu chí 3",
                points_text="5 điểm",
                points_min=5.0,
                points_max=5.0,
                applies_to_role=ParticipantRole.PARTICIPANT,
                combination_hint=None,
                excerpt="Cộng 5 điểm Tiêu chí 3",
            )
        ]
    )

    options = build_evaluation_options(act, ["volunteer"], OrganizerLevel.UNIVERSITY, reg)

    # C3 uses explicit (not overwritten by R3.1), while C2 gets estimated R2.1
    assert [o.category_code for o in options] == ["C3", "C2"]
    assert options[0].basis == DRLBasis.EXPLICIT
    assert options[1].basis == DRLBasis.ESTIMATED
    assert _compute_overall_basis(options) == OverallBasis.MIXED


def test_build_evaluation_options_falls_back_to_unknown() -> None:
    reg = _make_regulation()
    act = _make_activity()

    options = build_evaluation_options(act, [], OrganizerLevel.UNKNOWN, reg)

    assert len(options) == 1
    assert options[0].basis == DRLBasis.UNKNOWN
    assert _compute_overall_basis(options) == OverallBasis.UNKNOWN


def test_handlers_register_expected_events_and_filter_drl_relevant(monkeypatch) -> None:
    events.clear_subscribers()
    try:
        handlers.register()
        assert set(events._subscribers.keys()) == {
            ActivityPublished,
            ActivityChanged,
            RegulationActivated,
        }
    finally:
        events.clear_subscribers()

    calls: list[tuple[object, bool]] = []

    class DummySession:
        def commit(self) -> None:
            pass

    @contextmanager
    def fake_factory():
        yield DummySession()

    monkeypatch.setattr(handlers, "get_session_factory", lambda: fake_factory)
    monkeypatch.setattr(
        handlers,
        "evaluate_activity",
        lambda _db, aid, *, force=False: calls.append((aid, force)),
    )

    aid = uuid4()
    handlers.on_activity_changed(
        ActivityChanged(
            activity_id=aid,
            revision_id=uuid4(),
            changed_fields=[],
            changes=[],
            significant=True,
            drl_relevant=False,
            summary_vi=None,
            actor_user_id=None,
        )
    )
    assert calls == []

    handlers.on_activity_changed(
        ActivityChanged(
            activity_id=aid,
            revision_id=uuid4(),
            changed_fields=[],
            changes=[],
            significant=True,
            drl_relevant=True,
            summary_vi=None,
            actor_user_id=None,
        )
    )
    assert calls == [(aid, True)]

    handlers.on_activity_published(ActivityPublished(activity_id=aid, actor_user_id=None))
    assert calls == [(aid, True), (aid, False)]


def test_sweep_unevaluated_skips_already_evaluated(monkeypatch) -> None:
    a1 = _make_activity()
    a2 = _make_activity()
    evaluated_ids: list[object] = []

    class DummySession:
        def commit(self) -> None:
            pass

    @contextmanager
    def fake_factory():
        yield DummySession()

    monkeypatch.setattr(jobs, "get_session_factory", lambda: fake_factory)
    monkeypatch.setattr(
        jobs.catalog_service,
        "list_recommendable_activities",
        lambda _db, _now: [a1, a2],
    )
    monkeypatch.setattr(
        jobs,
        "get_current_evaluations",
        lambda _db, _ids: {a1.id: object()},
    )
    monkeypatch.setattr(
        jobs,
        "evaluate_activity",
        lambda _db, aid: evaluated_ids.append(aid) or object(),
    )

    count = jobs.sweep_unevaluated(datetime(2026, 11, 20, 12, 0, tzinfo=UTC))

    assert count == 1
    assert evaluated_ids == [a2.id]


def test_evaluate_activity_returns_none_for_non_published_or_missing_regulation(
    monkeypatch,
) -> None:
    import pytest

    from app.core.errors import NotFoundError
    from app.modules.drl import evaluation

    draft_act = _make_activity().model_copy(update={"status": ActivityStatus.DRAFT})
    monkeypatch.setattr(
        evaluation.catalog_service,
        "get_activity",
        lambda _db, _aid, *, viewer_user_id=None: draft_act,
    )
    assert evaluation.evaluate_activity(None, draft_act.id) is None  # type: ignore[arg-type]

    pub_act = _make_activity()
    monkeypatch.setattr(
        evaluation.catalog_service,
        "get_activity",
        lambda _db, _aid, *, viewer_user_id=None: pub_act,
    )
    monkeypatch.setattr(
        evaluation.regulation_mod,
        "get_active_regulation",
        lambda _db: None,
        raising=False,
    )
    assert evaluation.evaluate_activity(None, pub_act.id) is None  # type: ignore[arg-type]

    class _EmptyDb:
        def get(self, _model: object, _id: object) -> None:
            return None

    with pytest.raises(NotFoundError):
        evaluation.get_evaluation(_EmptyDb(), uuid4())  # type: ignore[arg-type]


def test_row_to_evaluation_dto_handles_category_dto_without_id() -> None:
    from app.models.drl_eval import DrlAwardOption, DrlEvaluation
    from app.modules.drl import evaluation

    reg = _make_regulation()
    rule = reg.rules[0]
    row = DrlEvaluation(
        id=uuid4(),
        activity_id=uuid4(),
        regulation_version_id=reg.id,
        evaluator_version=evaluation.EVALUATOR_VERSION,
        drl_features=["volunteer"],
        organizer_level=OrganizerLevel.UNKNOWN.value,
        overall_basis=OverallBasis.MIXED.value,
        is_current=True,
    )
    row.created_at = datetime(2020, 1, 1, tzinfo=UTC)

    opt_explicit = DrlAwardOption(
        id=uuid4(),
        evaluation_id=row.id,
        category_id=None,
        basis=DRLBasis.EXPLICIT.value,
        points_min=5.0,
        points_max=5.0,
        role_condition=ParticipantRole.PARTICIPANT.value,
        combination_group=1,
        confidence=ConfidenceLevel.HIGH.value,
        rule_id=None,
        explanation="Thông báo ghi rõ: “5 điểm”.",
        evidence_excerpt="5 điểm",
    )
    opt_estimated = DrlAwardOption(
        id=uuid4(),
        evaluation_id=row.id,
        category_id=None,
        basis=DRLBasis.ESTIMATED.value,
        points_min=2.0,
        points_max=2.0,
        role_condition=None,
        combination_group=1,
        confidence=ConfidenceLevel.LOW.value,
        rule_id=rule.id,
        explanation="Ước tính theo Mục II.",
        evidence_excerpt=None,
    )

    class _FakeDb:
        def scalars(self, _q: object) -> object:
            class _Res:
                def all(self) -> list[DrlAwardOption]:
                    return [opt_explicit, opt_estimated]

            return _Res()

    dto = evaluation._row_to_evaluation_dto(_FakeDb(), row, reg)  # type: ignore[arg-type]
    assert dto.id == row.id
    assert len(dto.options) == 2
    assert dto.options[0].basis == DRLBasis.EXPLICIT
    assert dto.options[1].category_code == "C2"
    assert dto.options[1].rule_code == "R2.1"


def test_on_regulation_activated_continues_when_one_activity_fails(monkeypatch) -> None:
    a1 = _make_activity()
    a2 = _make_activity()
    calls: list[tuple[object, bool]] = []
    committed = False

    class _DummyDb:
        def commit(self) -> None:
            nonlocal committed
            committed = True

    @contextmanager
    def fake_factory():
        yield _DummyDb()

    def fake_evaluate(_db: object, aid: object, *, force: bool = False) -> None:
        calls.append((aid, force))
        if aid == a1.id:
            raise RuntimeError("boom")

    monkeypatch.setattr(handlers, "get_session_factory", lambda: fake_factory)
    monkeypatch.setattr(
        handlers.catalog_service,
        "list_recommendable_activities",
        lambda _db, _now: [a1, a2],
    )
    monkeypatch.setattr(handlers, "evaluate_activity", fake_evaluate)

    handlers.on_regulation_activated(RegulationActivated(regulation_version_id=uuid4()))

    assert calls == [(a1.id, True), (a2.id, True)]
    assert committed is True


def test_sweep_unevaluated_continues_when_one_activity_fails(monkeypatch) -> None:
    a1 = _make_activity()
    a2 = _make_activity()
    committed = False

    class _DummyDb:
        def commit(self) -> None:
            nonlocal committed
            committed = True

    @contextmanager
    def fake_factory():
        yield _DummyDb()

    def fake_evaluate(_db: object, aid: object) -> object:
        if aid == a1.id:
            raise RuntimeError("boom")
        return object()

    monkeypatch.setattr(jobs, "get_session_factory", lambda: fake_factory)
    monkeypatch.setattr(
        jobs.catalog_service,
        "list_recommendable_activities",
        lambda _db, _now: [a1, a2],
    )
    monkeypatch.setattr(jobs, "get_current_evaluations", lambda _db, _ids: {})
    monkeypatch.setattr(jobs, "evaluate_activity", fake_evaluate)

    count = jobs.sweep_unevaluated(datetime(2026, 11, 21, 12, 0, tzinfo=UTC))

    assert count == 1
    assert committed is True
