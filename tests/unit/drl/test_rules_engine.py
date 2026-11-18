"""Unit tests for the pure ĐRL rule engine (T5.2).

Owner: M5 | Status: implemented
"""

from __future__ import annotations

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
    ParticipantRole,
    TermScope,
    ValueSource,
)
from app.modules.drl.rules_engine import evaluate_with_rules


def _make_activity(
    *,
    fmt: ActivityFormat | None = ActivityFormat.OFFLINE,
    roles: list[ParticipantRole] | None = None,
    confidence: ConfidenceLevel = ConfidenceLevel.HIGH,
    confirmed_by_user: bool = False,
    field_sources: dict | None = None,
) -> ActivityDTO:
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    return ActivityDTO(
        id=uuid4(),
        title="Hội thảo kỹ năng mềm",
        summary="Hội thảo dành cho sinh viên HCMUS",
        organizer="Đoàn khoa CNTT",
        format=fmt,
        campus_code=None,
        start_at=now,
        start_has_time=True,
        end_at=None,
        registration_deadline=None,
        tags=[],
        status=ActivityStatus.PUBLISHED,
        overall_basis=None,
        location_text="Hội trường I",
        online_platform=None,
        sessions=[],
        attendance_requirement=AttendanceRequirement.UNKNOWN,
        registration_url=None,
        eligibility=EligibilityConstraints(),
        roles_offered=roles if roles is not None else [ParticipantRole.PARTICIPANT],
        required_evidence=None,
        explicit_drl=[],
        confidence_level=confidence,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        year_inferred=False,
        field_evidence={},
        field_sources=field_sources or {},
        created_by=None,
        confirmed_by=uuid4() if confirmed_by_user else None,
        confirmed_at=now if confirmed_by_user else None,
        canonical_url=None,
        source_urls=[],
        created_at=now,
        updated_at=now,
    )


def _make_rule(
    *,
    code: str,
    category_code: str,
    specificity: int,
    points_min: float | None,
    points_max: float | None,
    conditions: RuleConditions,
) -> RuleDTO:
    return RuleDTO(
        id=uuid4(),
        code=code,
        category_code=category_code,
        description=f"Mô tả quy định {code}",
        conditions=conditions,
        points_min=points_min,
        points_max=points_max,
        per_term_cap=None,
        citation=f"Điều {code}",
        source_text="Văn bản quy định ĐRL",
        specificity=specificity,
    )


def _make_regulation(rules: list[RuleDTO]) -> RegulationDTO:
    return RegulationDTO(
        id=uuid4(),
        code="TEST-2026",
        name="Quy định ĐRL mẫu",
        is_test_fixture=True,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code="TC2", name="Ý thức chấp hành nội quy", max_points=25.0, position=2),
            CategoryDTO(
                code="TC3", name="Hoạt động chính trị - xã hội", max_points=20.0, position=3
            ),
        ],
        rules=rules,
        features=["seminar", "skills", "volunteer", "blood_donation"],
        total_max=100.0,
    )


def test_rules_engine_picks_highest_specificity() -> None:
    general_rule = _make_rule(
        code="R3.1",
        category_code="TC3",
        specificity=1,
        points_min=2.0,
        points_max=3.0,
        conditions=RuleConditions(features_all=["seminar"]),
    )
    specific_rule = _make_rule(
        code="R3.2",
        category_code="TC3",
        specificity=3,
        points_min=4.0,
        points_max=5.0,
        conditions=RuleConditions(
            features_all=["seminar"],
            organizer_levels_any=[OrganizerLevel.FACULTY],
            formats_any=[ActivityFormat.OFFLINE],
        ),
    )
    reg = _make_regulation([general_rule, specific_rule])
    act = _make_activity(confidence=ConfidenceLevel.HIGH)

    options = evaluate_with_rules(act, ["seminar"], OrganizerLevel.FACULTY, reg)

    assert len(options) == 1
    opt = options[0]
    assert opt.basis == DRLBasis.ESTIMATED
    assert opt.rule_code == "R3.2"
    assert opt.citation == "Điều R3.2"
    assert opt.points_min == 4.0
    assert opt.points_max == 5.0
    assert opt.confidence == ConfidenceLevel.MEDIUM
    assert "chưa được xác nhận chính thức" in opt.explanation


def test_rules_engine_tie_breaks_by_lower_points_min() -> None:
    higher_pts = _make_rule(
        code="R3.A",
        category_code="TC3",
        specificity=2,
        points_min=5.0,
        points_max=6.0,
        conditions=RuleConditions(features_all=["volunteer"]),
    )
    lower_pts = _make_rule(
        code="R3.B",
        category_code="TC3",
        specificity=2,
        points_min=3.0,
        points_max=5.0,
        conditions=RuleConditions(features_all=["volunteer"]),
    )
    reg = _make_regulation([higher_pts, lower_pts])
    act = _make_activity()

    options = evaluate_with_rules(act, ["volunteer"], OrganizerLevel.UNIVERSITY, reg)

    assert len(options) == 1
    assert options[0].rule_code == "R3.B"
    assert options[0].points_min == 3.0


def test_rules_engine_confidence_low_when_single_condition_or_untrusted() -> None:
    single_cond = _make_rule(
        code="R3.1",
        category_code="TC3",
        specificity=1,
        points_min=3.0,
        points_max=3.0,
        conditions=RuleConditions(features_any=["seminar", "skills"]),
    )
    reg = _make_regulation([single_cond])
    act_high = _make_activity(confidence=ConfidenceLevel.HIGH)
    opts_single = evaluate_with_rules(act_high, ["seminar"], OrganizerLevel.UNKNOWN, reg)
    assert opts_single[0].confidence == ConfidenceLevel.LOW

    multi_cond = _make_rule(
        code="R3.2",
        category_code="TC3",
        specificity=2,
        points_min=3.0,
        points_max=3.0,
        conditions=RuleConditions(
            features_all=["seminar"],
            roles_any=[ParticipantRole.VOLUNTEER],
        ),
    )
    reg2 = _make_regulation([multi_cond])
    act_low_unconfirmed = _make_activity(
        roles=[ParticipantRole.VOLUNTEER],
        confidence=ConfidenceLevel.LOW,
        confirmed_by_user=False,
    )
    opts_untrusted = evaluate_with_rules(
        act_low_unconfirmed, ["seminar"], OrganizerLevel.FACULTY, reg2
    )
    assert opts_untrusted[0].confidence == ConfidenceLevel.LOW
    assert opts_untrusted[0].role_condition == ParticipantRole.VOLUNTEER

    # Same low-confidence activity, but user-confirmed -> MEDIUM
    act_confirmed = _make_activity(
        roles=[ParticipantRole.VOLUNTEER],
        confidence=ConfidenceLevel.LOW,
        field_sources={"title": ValueSource.USER},
    )
    opts_confirmed = evaluate_with_rules(act_confirmed, ["seminar"], OrganizerLevel.FACULTY, reg2)
    assert opts_confirmed[0].confidence == ConfidenceLevel.MEDIUM


def test_rules_engine_cross_category_options_share_alternative_group() -> None:
    r2 = _make_rule(
        code="R2.1",
        category_code="TC2",
        specificity=1,
        points_min=2.0,
        points_max=2.0,
        conditions=RuleConditions(features_all=["skills"]),
    )
    r3 = _make_rule(
        code="R3.1",
        category_code="TC3",
        specificity=1,
        points_min=3.0,
        points_max=3.0,
        conditions=RuleConditions(features_all=["skills"]),
    )
    reg = _make_regulation([r3, r2])
    act = _make_activity()

    options = evaluate_with_rules(act, ["skills"], OrganizerLevel.UNIVERSITY, reg)

    assert len(options) == 2
    assert [o.category_code for o in options] == ["TC2", "TC3"]
    assert all(o.combination_group == 1 for o in options)


def test_rules_engine_returns_unknown_when_no_rule_matches() -> None:
    rule = _make_rule(
        code="R3.1",
        category_code="TC3",
        specificity=2,
        points_min=5.0,
        points_max=5.0,
        conditions=RuleConditions(features_all=["blood_donation"]),
    )
    reg = _make_regulation([rule])
    act = _make_activity()

    options = evaluate_with_rules(act, ["seminar"], OrganizerLevel.FACULTY, reg)

    assert len(options) == 1
    opt = options[0]
    assert opt.basis == DRLBasis.UNKNOWN
    assert opt.category_code is None
    assert opt.points_min is None
    assert opt.points_max is None
    assert opt.rule_code is None
    assert opt.confidence == ConfidenceLevel.LOW
    assert opt.explanation == "Chưa đủ thông tin để ước tính ĐRL theo quy định hiện hành."
