"""Unit tests for compute_useful_gain and score summary math (T5.3).

Owner: M5 | Status: implemented
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.contracts.drl import (
    AwardOptionDTO,
    CategoryDTO,
    EvaluationDTO,
    RegulationDTO,
    ScoreEntryDTO,
)
from app.contracts.enums import (
    ConfidenceLevel,
    DRLBasis,
    OrganizerLevel,
    OverallBasis,
    ParticipantRole,
    ScoreSource,
    ScoreStage,
    TermScope,
)
from app.modules.drl.gain import compute_useful_gain
from app.modules.drl.scores import compute_score_summary


def _make_regulation() -> RegulationDTO:
    return RegulationDTO(
        id=uuid4(),
        code="HCMUS-2026",
        name="Quy định ĐRL",
        is_test_fixture=False,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code="TC1", name="Học tập", max_points=20.0, position=1),
            CategoryDTO(code="TC2", name="Nội quy", max_points=25.0, position=2),
            CategoryDTO(code="TC3", name="CT-XH", max_points=20.0, position=3),
            CategoryDTO(code="TC4", name="Công dân", max_points=25.0, position=4),
            CategoryDTO(code="TC5", name="Cán bộ lớp", max_points=10.0, position=5),
        ],
        rules=[],
        features=[],
        total_max=100.0,
    )


def _make_evaluation(options: list[AwardOptionDTO]) -> EvaluationDTO:
    return EvaluationDTO(
        id=uuid4(),
        activity_id=uuid4(),
        regulation_version_id=uuid4(),
        regulation_code="HCMUS-2026",
        is_test_regulation=False,
        evaluator_version="rules-1.0.0+drl_tagger/v1",
        overall_basis=OverallBasis.MIXED,
        drl_features=[],
        organizer_level=OrganizerLevel.FACULTY,
        options=options,
        created_at=datetime(2026, 11, 18, 12, 0, tzinfo=UTC),
    )


def test_score_summary_separates_stages_and_applies_caps() -> None:
    reg = _make_regulation()
    uid, tid = uuid4(), uuid4()
    entries = [
        # TC1: has official (12) AND self_reported (15) -> current uses official (12)
        ScoreEntryDTO(
            id=uuid4(),
            term_id=tid,
            category_code="TC1",
            source_type=ScoreSource.OFFICIAL,
            points=12.0,
            points_max=None,
            participation_id=None,
            superseded=False,
            note=None,
            stage=None,
        ),
        ScoreEntryDTO(
            id=uuid4(),
            term_id=tid,
            category_code="TC1",
            source_type=ScoreSource.SELF_REPORTED,
            points=15.0,
            points_max=None,
            participation_id=None,
            superseded=False,
            note=None,
            stage=None,
        ),
        # TC3: self_reported (14) + attended (3..5) + planned (5..6 -> capped at 20)
        ScoreEntryDTO(
            id=uuid4(),
            term_id=tid,
            category_code="TC3",
            source_type=ScoreSource.SELF_REPORTED,
            points=14.0,
            points_max=None,
            participation_id=None,
            superseded=False,
            note=None,
            stage=None,
        ),
        ScoreEntryDTO(
            id=uuid4(),
            term_id=tid,
            category_code="TC3",
            source_type=ScoreSource.SYSTEM_ESTIMATED,
            points=3.0,
            points_max=5.0,
            participation_id=uuid4(),
            superseded=False,
            note=None,
            stage=ScoreStage.ATTENDED,
        ),
        ScoreEntryDTO(
            id=uuid4(),
            term_id=tid,
            category_code="TC3",
            source_type=ScoreSource.SYSTEM_ESTIMATED,
            points=5.0,
            points_max=6.0,
            participation_id=uuid4(),
            superseded=False,
            note=None,
            stage=ScoreStage.PLANNED,
        ),
        # Superseded entry must be ignored
        ScoreEntryDTO(
            id=uuid4(),
            term_id=tid,
            category_code="TC3",
            source_type=ScoreSource.SYSTEM_ESTIMATED,
            points=10.0,
            points_max=10.0,
            participation_id=uuid4(),
            superseded=True,
            note=None,
            stage=ScoreStage.PLANNED,
        ),
    ]

    summary = compute_score_summary(
        user_id=uid,
        term_id=tid,
        regulation=reg,
        entries=entries,
        target_total=80.0,
    )

    tc1 = next(c for c in summary.categories if c.code == "TC1")
    tc3 = next(c for c in summary.categories if c.code == "TC3")

    assert tc1.confirmed == 12.0
    assert tc1.current == 12.0
    assert tc3.confirmed == 0.0
    assert tc3.current == 14.0
    assert tc3.expected_min == 17.0
    assert tc3.expected_max == 19.0
    assert tc3.potential_min == 20.0  # capped at 20
    assert tc3.potential_max == 20.0
    assert summary.total_confirmed == 12.0
    assert summary.total_current == 26.0
    assert summary.total_expected_min == 29.0
    assert summary.gap == 51.0  # 80 - 29


def test_useful_gain_picks_best_uncapped_alternative_and_marks_full() -> None:
    reg = _make_regulation()
    uid, tid = uuid4(), uuid4()
    # TC3 is already full (20/20); TC1 has 17/20 (3 pts room left)
    entries = [
        ScoreEntryDTO(
            id=uuid4(),
            term_id=tid,
            category_code="TC3",
            source_type=ScoreSource.OFFICIAL,
            points=20.0,
            points_max=None,
            participation_id=None,
            superseded=False,
            note=None,
            stage=None,
        ),
        ScoreEntryDTO(
            id=uuid4(),
            term_id=tid,
            category_code="TC1",
            source_type=ScoreSource.OFFICIAL,
            points=17.0,
            points_max=None,
            participation_id=None,
            superseded=False,
            note=None,
            stage=None,
        ),
    ]
    summary = compute_score_summary(user_id=uid, term_id=tid, regulation=reg, entries=entries)

    evaluation = _make_evaluation(
        [
            AwardOptionDTO(
                category_code="TC3",
                category_name="CT-XH",
                basis=DRLBasis.EXPLICIT,
                points_min=5.0,
                points_max=5.0,
                role_condition=ParticipantRole.PARTICIPANT,
                combination_group=1,
                confidence=ConfidenceLevel.HIGH,
                rule_code=None,
                citation=None,
                explanation="5đ TC3",
                evidence_excerpt=None,
            ),
            AwardOptionDTO(
                category_code="TC1",
                category_name="Học tập",
                basis=DRLBasis.EXPLICIT,
                points_min=4.0,
                points_max=4.0,
                role_condition=ParticipantRole.PARTICIPANT,
                combination_group=1,
                confidence=ConfidenceLevel.HIGH,
                rule_code=None,
                citation=None,
                explanation="4đ TC1",
                evidence_excerpt=None,
            ),
        ]
    )

    gain = compute_useful_gain(evaluation, summary, role=ParticipantRole.PARTICIPANT)

    assert gain.full_categories == ["TC3"]
    assert gain.min == 3.0  # capped by TC1 remaining room (20 - 17)
    assert gain.max == 3.0
    assert list(gain.by_category.keys()) == ["TC1"]
    assert gain.uncertain is False


def test_useful_gain_handles_upper_bound_only_and_additive_groups() -> None:
    reg = _make_regulation()
    summary = compute_score_summary(user_id=uuid4(), term_id=uuid4(), regulation=reg, entries=[])

    evaluation = _make_evaluation(
        [
            AwardOptionDTO(
                category_code="TC1",
                category_name="Học tập",
                basis=DRLBasis.EXPLICIT,
                points_min=None,
                points_max=6.0,
                role_condition=None,
                combination_group=1,
                confidence=ConfidenceLevel.MEDIUM,
                rule_code=None,
                citation=None,
                explanation="Tối đa 6đ TC1",
                evidence_excerpt=None,
            ),
            AwardOptionDTO(
                category_code="TC2",
                category_name="Nội quy",
                basis=DRLBasis.ESTIMATED,
                points_min=2.0,
                points_max=4.0,
                role_condition=ParticipantRole.ORGANIZER,
                combination_group=2,
                confidence=ConfidenceLevel.MEDIUM,
                rule_code="R2.1",
                citation="Mục II",
                explanation="Ước tính",
                evidence_excerpt=None,
            ),
        ]
    )

    gain_org = compute_useful_gain(evaluation, summary, role=ParticipantRole.ORGANIZER)
    assert gain_org.min == 5.0  # 0.5*6 + 2
    assert gain_org.max == 10.0  # 6 + 4
    assert gain_org.uncertain is True

    # Participant cannot take group 2 (ORGANIZER only)
    gain_part = compute_useful_gain(evaluation, summary, role=ParticipantRole.PARTICIPANT)
    assert gain_part.min == 3.0  # 0.5*6
    assert gain_part.max == 6.0


def test_useful_gain_none_evaluation_returns_zero_uncertain() -> None:
    reg = _make_regulation()
    summary = compute_score_summary(user_id=uuid4(), term_id=uuid4(), regulation=reg, entries=[])

    gain = compute_useful_gain(None, summary)

    assert gain.min == 0.0
    assert gain.max == 0.0
    assert gain.by_category == {}
    assert gain.uncertain is True
