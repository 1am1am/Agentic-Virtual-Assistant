"""Integration tests for versioned ĐRL evaluation persistence (T5.4, DRL-05).

Owner: M5 | Status: implemented
Uses ``session_factory`` from tests/integration/conftest.py (requires PostgreSQL).
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.contracts.activity import ActivityDTO, EligibilityConstraints
from app.contracts.drl import CategoryDTO, RegulationDTO, RuleConditions, RuleDTO
from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    OrganizerLevel,
    ParticipantRole,
    TermScope,
)
from app.contracts.extraction import ExplicitDRLClaim
from app.core.errors import NotFoundError
from app.models.catalog import Activity
from app.models.drl_eval import DrlEvaluation
from app.models.regulation import DrlCategory, DrlRule, RegulationVersion
from app.modules.drl import evaluation


def test_evaluation_versioning_and_queries(
    session_factory: sessionmaker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    act_id = uuid4()
    reg_id = uuid4()
    cat_id = uuid4()
    rule_id = uuid4()

    with session_factory() as db:
        db.add(
            Activity(
                id=act_id,
                title="Ngày hội Hiến máu",
                status=ActivityStatus.PUBLISHED.value,
                confidence_level=ConfidenceLevel.HIGH.value,
                attendance_requirement=AttendanceRequirement.UNKNOWN.value,
                eligibility={},
                roles_offered=[ParticipantRole.PARTICIPANT.value],
                tags=[],
                explicit_drl=[],
                missing_fields=[],
                warnings=[],
                uncertain_fields=[],
                year_inferred=False,
                field_evidence={},
                field_sources={},
            )
        )
        db.add(
            RegulationVersion(
                id=reg_id,
                code="TEST-INT-2026",
                name="Test Integration Regulation",
                status="active",
                is_test_fixture=True,
                term_scope=TermScope.SEMESTER.value,
                features=["volunteer"],
                total_max=100,
            )
        )
        db.flush()
        db.add(
            DrlCategory(
                id=cat_id,
                regulation_version_id=reg_id,
                code="C3",
                name="CT-XH",
                max_points=20,
                position=3,
                aliases=["tiêu chí 3"],
            )
        )
        db.flush()
        db.add(
            DrlRule(
                id=rule_id,
                regulation_version_id=reg_id,
                category_id=cat_id,
                code="R3.1",
                description="Hiến máu",
                conditions={"features_all": ["volunteer"]},
                points_min=5,
                points_max=5,
                citation="Mục III",
                source_text="Hiến máu 5đ",
                specificity=1,
            )
        )
        db.commit()

    reg_dto = RegulationDTO(
        id=reg_id,
        code="TEST-INT-2026",
        name="Test Integration Regulation",
        is_test_fixture=True,
        term_scope=TermScope.SEMESTER,
        categories=[CategoryDTO(code="C3", name="CT-XH", max_points=20.0, position=3)],
        rules=[
            RuleDTO(
                id=rule_id,
                code="R3.1",
                category_code="C3",
                description="Hiến máu",
                conditions=RuleConditions(features_all=["volunteer"]),
                points_min=5.0,
                points_max=5.0,
                per_term_cap=None,
                citation="Mục III",
                source_text="Hiến máu 5đ",
                specificity=1,
            )
        ],
        features=["volunteer"],
        total_max=100.0,
    )
    act_dto = ActivityDTO(
        id=act_id,
        title="Ngày hội Hiến máu",
        summary=None,
        organizer=None,
        format=ActivityFormat.OFFLINE,
        campus_code=None,
        start_at=now,
        start_has_time=True,
        end_at=None,
        registration_deadline=None,
        tags=[],
        status=ActivityStatus.PUBLISHED,
        overall_basis=None,
        location_text=None,
        online_platform=None,
        sessions=[],
        attendance_requirement=AttendanceRequirement.UNKNOWN,
        registration_url=None,
        eligibility=EligibilityConstraints(),
        roles_offered=[ParticipantRole.PARTICIPANT],
        required_evidence=None,
        explicit_drl=[
            ExplicitDRLClaim(
                category_text="tiêu chí 3",
                points_text="5 điểm",
                points_min=5.0,
                points_max=5.0,
                applies_to_role=ParticipantRole.PARTICIPANT,
                combination_hint=None,
                excerpt="Cộng 5 điểm tiêu chí 3",
            )
        ],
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

    monkeypatch.setattr(
        evaluation.catalog_service,
        "get_activity",
        lambda _db, _aid, *, viewer_user_id=None: act_dto,
    )
    monkeypatch.setattr(
        evaluation.regulation_mod,
        "get_active_regulation",
        lambda _db: reg_dto,
        raising=False,
    )
    monkeypatch.setattr(
        evaluation.regulation_mod,
        "get_regulation",
        lambda _db, _rid: reg_dto,
        raising=False,
    )

    with session_factory() as db:
        v1 = evaluation.evaluate_activity(db, act_id)
        db.commit()
        assert v1 is not None
        assert v1.organizer_level == OrganizerLevel.UNKNOWN

        # Calling again without force returns the same v1
        v1_again = evaluation.evaluate_activity(db, act_id)
        assert v1_again is not None
        assert v1_again.id == v1.id

        # Force re-evaluation creates v2 and marks v1 non-current
        v2 = evaluation.evaluate_activity(db, act_id, force=True)
        db.commit()
        assert v2 is not None
        assert v2.id != v1.id

        rows = list(
            db.scalars(select(DrlEvaluation).where(DrlEvaluation.activity_id == act_id)).all()
        )
        assert len(rows) == 2
        assert sum(1 for r in rows if r.is_current) == 1

        cur = evaluation.get_current_evaluation(db, act_id)
        assert cur is not None
        assert cur.id == v2.id
        assert act_id in evaluation.get_current_evaluations(db, [act_id])
        assert evaluation.get_evaluation(db, v1.id).id == v1.id

        with pytest.raises(NotFoundError):
            evaluation.get_evaluation(db, uuid4())
