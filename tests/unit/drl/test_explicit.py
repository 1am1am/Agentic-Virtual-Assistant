"""Unit tests for explicit ĐRL claim normalization (T5.1).

Owner: M5 | Status: draft (ready to run once M1 contracts & M4 regulation land)
"""

from __future__ import annotations

from uuid import uuid4

from app.contracts.drl import CategoryDTO, RegulationDTO
from app.contracts.enums import ConfidenceLevel, DRLBasis, ParticipantRole, TermScope
from app.contracts.extraction import ExplicitDRLClaim
from app.modules.drl.explicit import normalize_explicit_claims


def _sample_regulation() -> RegulationDTO:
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
        rules=[],
        features=[],
        total_max=100.0,
    )


def test_explicit_mapped_fixed_points_is_high_confidence(monkeypatch) -> None:
    reg = _sample_regulation()
    monkeypatch.setattr(
        "app.modules.drl.regulation.map_category_alias",
        lambda _reg, text: "TC3" if text == "tiêu chí 3" else None,
        raising=False,
    )
    claim = ExplicitDRLClaim(
        category_text="tiêu chí 3",
        points_text="5 điểm",
        points_min=5.0,
        points_max=5.0,
        applies_to_role=ParticipantRole.PARTICIPANT,
        combination_hint=None,
        excerpt="Sinh viên tham gia được cộng 5 điểm rèn luyện (tiêu chí 3)",
    )

    options = normalize_explicit_claims([claim], reg)

    assert len(options) == 1
    opt = options[0]
    assert opt.category_code == "TC3"
    assert opt.basis == DRLBasis.EXPLICIT
    assert opt.points_min == 5.0
    assert opt.points_max == 5.0
    assert opt.role_condition == ParticipantRole.PARTICIPANT
    assert opt.combination_group == 1
    assert opt.confidence == ConfidenceLevel.HIGH
    assert opt.rule_code is None
    assert "Thông báo ghi rõ:" in opt.explanation


def test_explicit_upper_bound_only_is_medium_confidence(monkeypatch) -> None:
    reg = _sample_regulation()
    monkeypatch.setattr(
        "app.modules.drl.regulation.map_category_alias",
        lambda _reg, _t: "TC3",
        raising=False,
    )
    claim = ExplicitDRLClaim(
        category_text="tiêu chí 3",
        points_text="tối đa 5 điểm",
        points_min=None,
        points_max=5.0,
        applies_to_role=None,
        combination_hint=None,
        excerpt="Cộng tối đa 5 điểm tiêu chí 3",
    )

    options = normalize_explicit_claims([claim], reg)

    assert options[0].confidence == ConfidenceLevel.MEDIUM
    assert options[0].points_min is None
    assert options[0].points_max == 5.0


def test_explicit_unmapped_category_keeps_points_and_warns(monkeypatch) -> None:
    reg = _sample_regulation()
    monkeypatch.setattr(
        "app.modules.drl.regulation.map_category_alias",
        lambda _reg, _t: None,
        raising=False,
    )
    claim = ExplicitDRLClaim(
        category_text=None,
        points_text="5 điểm",
        points_min=5.0,
        points_max=5.0,
        applies_to_role=None,
        combination_hint=None,
        excerpt="Tham gia được cộng 5 điểm ĐRL",
    )

    options = normalize_explicit_claims([claim], reg)

    assert options[0].category_code is None
    assert options[0].confidence == ConfidenceLevel.MEDIUM
    assert "không rõ tiêu chí" in options[0].explanation


def test_explicit_over_max_keeps_value_and_warns(monkeypatch) -> None:
    reg = _sample_regulation()
    monkeypatch.setattr(
        "app.modules.drl.regulation.map_category_alias",
        lambda _reg, _t: "TC3",
        raising=False,
    )
    claim = ExplicitDRLClaim(
        category_text="tiêu chí 3",
        points_text="25 điểm",
        points_min=25.0,
        points_max=25.0,
        applies_to_role=None,
        combination_hint=None,
        excerpt="Cộng 25 điểm tiêu chí 3",
    )

    options = normalize_explicit_claims([claim], reg)

    assert options[0].points_max == 25.0
    assert "vượt mức tối đa" in options[0].explanation


def test_explicit_and_splits_combination_groups(monkeypatch) -> None:
    reg = _sample_regulation()
    monkeypatch.setattr(
        "app.modules.drl.regulation.map_category_alias",
        lambda _reg, text: "TC2" if text == "TC2" else "TC3",
        raising=False,
    )
    claims = [
        ExplicitDRLClaim(
            category_text="TC2",
            points_text="2 điểm",
            points_min=2.0,
            points_max=2.0,
            applies_to_role=None,
            combination_hint="and",
            excerpt="2 điểm TC2",
        ),
        ExplicitDRLClaim(
            category_text="TC3",
            points_text="3 điểm",
            points_min=3.0,
            points_max=3.0,
            applies_to_role=None,
            combination_hint=None,
            excerpt="3 điểm TC3",
        ),
    ]

    options = normalize_explicit_claims(claims, reg)

    assert options[0].combination_group != options[1].combination_group


def test_explicit_with_real_m4_map_category_alias() -> None:
    reg = RegulationDTO(
        id=uuid4(),
        code="TEST-FIXTURE-0",
        name="TEST Regulation Fixture",
        is_test_fixture=True,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code="C1", name="TEST Category 1", max_points=20.0, position=1),
            CategoryDTO(code="C2", name="TEST Category 2", max_points=20.0, position=2),
            CategoryDTO(code="C3", name="TEST Category 3", max_points=20.0, position=3),
        ],
        rules=[],
        features=[],
        total_max=100.0,
    )
    claims = [
        ExplicitDRLClaim(
            category_text="Tiêu chí III",
            points_text="5 điểm",
            points_min=5.0,
            points_max=5.0,
            applies_to_role=ParticipantRole.PARTICIPANT,
            combination_hint=None,
            excerpt="Cộng 5 điểm Tiêu chí III",
        ),
        ExplicitDRLClaim(
            category_text="TC2",
            points_text="3 điểm",
            points_min=3.0,
            points_max=3.0,
            applies_to_role=None,
            combination_hint=None,
            excerpt="Cộng 3 điểm TC2",
        ),
    ]

    options = normalize_explicit_claims(claims, reg)

    assert len(options) == 2
    assert options[0].category_code == "C3"
    assert options[0].confidence == ConfidenceLevel.HIGH
    assert options[1].category_code == "C2"
    assert options[1].confidence == ConfidenceLevel.HIGH
