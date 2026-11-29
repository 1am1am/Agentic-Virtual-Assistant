"""Unit tests for M7 pure ranking formula, hard filters, tie-breakers, reasons and warnings."""

from __future__ import annotations

import uuid
from datetime import timedelta

from app.contracts.activity import ActivitySummaryDTO
from app.contracts.common import ConflictSource, PointRange
from app.contracts.drl import UsefulGain
from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    ConflictStatus,
    DRLBasis,
    EligibilityStatus,
    IntervalKind,
    OverallBasis,
)
from app.contracts.extraction import EligibilityConstraints
from app.contracts.profile import ConflictResult
from app.contracts.recommendation import (
    EligibilityResult,
    RecommendationFilters,
    RecommendationItem,
)
from app.modules.recommendation import explain, ranking
from tests.unit.recommendation.conftest import (
    make_activity,
    make_evaluation,
    make_profile,
    make_session,
    make_summary,
    simple_useful_gain,
    vn,
)


def test_hard_filters_cover_status_tracked_hidden_ineligible_ended_and_deadline() -> None:
    now = vn(2026, 11, 20, 9, 0)
    eligible = EligibilityResult(status=EligibilityStatus.ELIGIBLE, reasons_vi=["OK"])
    ineligible = EligibilityResult(status=EligibilityStatus.INELIGIBLE, reasons_vi=["No"])
    act = make_activity(
        start_at=vn(2026, 11, 25, 8, 0),
        end_at=vn(2026, 11, 25, 11, 0),
        registration_deadline=vn(2026, 11, 23, 23, 59),
    )

    assert not ranking.is_hard_filtered(
        act, now=now, eligibility=eligible, tracked_ids=set(), hidden_ids=set()
    )
    assert ranking.is_hard_filtered(
        act.model_copy(update={"status": ActivityStatus.CANCELLED}),
        now=now,
        eligibility=eligible,
        tracked_ids=set(),
        hidden_ids=set(),
    )
    assert ranking.is_hard_filtered(
        act, now=now, eligibility=eligible, tracked_ids={act.id}, hidden_ids=set()
    )
    assert ranking.is_hard_filtered(
        act, now=now, eligibility=eligible, tracked_ids=set(), hidden_ids={act.id}
    )
    assert ranking.is_hard_filtered(
        act, now=now, eligibility=ineligible, tracked_ids=set(), hidden_ids=set()
    )
    # Ended activity (end_at <= now)
    assert ranking.is_hard_filtered(
        act.model_copy(update={"end_at": now}),
        now=now,
        eligibility=eligible,
        tracked_ids=set(),
        hidden_ids=set(),
    )
    # Closed registration deadline
    assert ranking.is_hard_filtered(
        act.model_copy(update={"registration_deadline": now - timedelta(minutes=1)}),
        now=now,
        eligibility=eligible,
        tracked_ids=set(),
        hidden_ids=set(),
    )
    # Past start day with unknown end_at
    assert ranking.is_hard_filtered(
        act.model_copy(update={"start_at": vn(2026, 11, 19, 8, 0), "end_at": None}),
        now=now,
        eligibility=eligible,
        tracked_ids=set(),
        hidden_ids=set(),
    )
    # Same day with unknown end_at stays recommendable
    assert not ranking.is_hard_filtered(
        act.model_copy(update={"start_at": vn(2026, 11, 20, 8, 0), "end_at": None}),
        now=now,
        eligibility=eligible,
        tracked_ids=set(),
        hidden_ids=set(),
    )


def test_matches_filters_for_formats_dates_and_categories() -> None:
    act = make_activity(
        format=ActivityFormat.ONLINE,
        tags=[ActivityTag.WORKSHOP_SKILLS],
        start_at=vn(2026, 11, 25, 19, 0),
        end_at=vn(2026, 11, 25, 21, 0),
    )
    ev = make_evaluation(act.id, category_code="C2")

    assert ranking.matches_filters(act, ev, RecommendationFilters(formats=[ActivityFormat.ONLINE]))
    assert not ranking.matches_filters(
        act, ev, RecommendationFilters(formats=[ActivityFormat.OFFLINE])
    )
    assert ranking.matches_filters(act, ev, RecommendationFilters(category_codes=["C2"]))
    assert not ranking.matches_filters(act, ev, RecommendationFilters(category_codes=["C5"]))
    assert ranking.matches_filters(
        act,
        ev,
        RecommendationFilters(date_from=vn(2026, 11, 25).date(), date_to=vn(2026, 11, 26).date()),
    )
    assert not ranking.matches_filters(
        act, ev, RecommendationFilters(date_from=vn(2026, 11, 26).date())
    )


def test_components_and_target_reached_weight_redistribution() -> None:
    now = vn(2026, 11, 20, 9, 0)
    uid = uuid.uuid4()
    profile = make_profile(
        uid,
        preferred_campus_codes=["nvc"],
        preferred_formats=[ActivityFormat.OFFLINE],
        interest_tags=[ActivityTag.CAREER],
    )
    summary = make_summary(
        uid,
        potential_by_cat={"C1": 20.0, "C2": 10.0},
        target_by_cat={"C2": 15.0, "C3": 5.0},
    )
    act = make_activity(
        campus_code="nvc",
        format=ActivityFormat.OFFLINE,
        tags=[ActivityTag.CAREER],
        registration_deadline=now + timedelta(days=2),
    )
    ev = make_evaluation(act.id, category_code="C2", basis=DRLBasis.EXPLICIT)
    conflict = ConflictResult(
        status=ConflictStatus.NO_CONFLICT,
        feasible_session_ids=[],
        conflicting_session_ids=[],
        conflicts_with=[],
        message_vi="Không trùng lịch",
    )

    # C2 below target -> need_weight 1.0 -> 4/5 = 0.8
    gain_needed = simple_useful_gain(category="C2", points_min=4.0)
    c_needed = ranking.components_for(act, profile, summary, ev, gain_needed, conflict, now)
    assert c_needed.drl == 0.8
    assert c_needed.preference == 1.0
    assert c_needed.schedule == 1.0
    assert c_needed.location == 1.0
    assert c_needed.urgency == 1.0
    assert c_needed.certainty == 1.0

    # Category already at or above its per-category target -> need_weight 0.5 -> (4*0.5)/5 = 0.4
    gain_over_target = simple_useful_gain(category="C3", points_min=4.0)
    summary_c3_met = make_summary(
        uid,
        potential_by_cat={"C3": 10.0},
        target_by_cat={"C3": 10.0},
    )
    c_met = ranking.components_for(
        act, profile, summary_c3_met, ev, gain_over_target, conflict, now
    )
    assert c_met.drl == 0.4

    # Weight shift when semester target is reached
    w_normal = ranking.effective_weights(target_reached=False)
    w_reached = ranking.effective_weights(target_reached=True)
    assert w_normal["drl"] == 0.35 and w_normal["preference"] == 0.20
    assert w_reached["drl"] == 0.0 and w_reached["preference"] == 0.55

    # Higher preference beats higher DRL once target reached
    high_drl_low_pref = c_needed.model_copy(update={"drl": 1.0, "preference": 0.0})
    low_drl_high_pref = c_needed.model_copy(update={"drl": 0.0, "preference": 1.0})
    assert ranking.rank_score(high_drl_low_pref, target_reached=False) > ranking.rank_score(
        low_drl_high_pref, target_reached=False
    )
    assert ranking.rank_score(low_drl_high_pref, target_reached=True) > ranking.rank_score(
        high_drl_low_pref, target_reached=True
    )


def test_deterministic_sort_tie_breaking() -> None:
    uid = uuid.uuid4()
    id_a = uuid.UUID("00000000-0000-0000-0000-000000000001")
    id_b = uuid.UUID("00000000-0000-0000-0000-000000000002")
    conflict = ConflictResult(
        status=ConflictStatus.NO_CONFLICT,
        feasible_session_ids=[],
        conflicting_session_ids=[],
        conflicts_with=[],
        message_vi="Không trùng lịch",
    )
    elig = EligibilityResult(status=EligibilityStatus.ELIGIBLE, reasons_vi=["OK"])
    gain = simple_useful_gain()
    comp = ranking.components_for(
        make_activity(),
        make_profile(uid),
        make_summary(uid),
        None,
        gain,
        conflict,
        vn(2026, 11, 20),
    )

    early = make_activity(id=id_b, start_at=vn(2026, 11, 21, 8, 0))
    late_smaller_id = make_activity(id=id_a, start_at=vn(2026, 11, 25, 8, 0))
    late_larger_id = make_activity(id=id_b, start_at=vn(2026, 11, 25, 8, 0))
    unknown_start = make_activity(id=id_a, start_at=None, end_at=None)

    def wrap(act, score: float = 0.7) -> RecommendationItem:
        summary_dto = ActivitySummaryDTO(
            id=act.id,
            title=act.title,
            summary=act.summary,
            organizer=act.organizer,
            format=act.format,
            campus_code=act.campus_code,
            start_at=act.start_at,
            start_has_time=act.start_has_time,
            end_at=act.end_at,
            registration_deadline=act.registration_deadline,
            tags=list(act.tags),
            status=act.status,
            overall_basis=act.overall_basis,
        )
        return RecommendationItem(
            activity=summary_dto,
            rank_score=score,
            components=comp,
            useful_gain=gain,
            conflict=conflict,
            eligibility=elig,
            reasons_vi=["r1", "r2"],
            warnings_vi=[],
        )

    items = [wrap(unknown_start), wrap(late_larger_id), wrap(late_smaller_id), wrap(early)]
    sorted_ids = [item.activity.id for item in sorted(items, key=ranking.sort_key)]
    assert sorted_ids == [early.id, late_smaller_id.id, late_larger_id.id, unknown_start.id]


def test_explain_guarantees_2_to_4_reasons_and_all_mandatory_warnings() -> None:
    now = vn(2026, 11, 20, 9, 0)
    uid = uuid.uuid4()
    profile = make_profile(uid)
    summary = make_summary(uid, potential_by_cat={"C1": 20.0})

    # Case 1: Full category (S5) + Google conflict (S9) + unknown eligibility + estimated/unknown DRL + unknown time + year_inferred + reported
    s1 = make_session(vn(2026, 11, 21, 8, 0), vn(2026, 11, 21, 10, 0), label="Sáng 21/11")
    act = make_activity(
        sessions=[s1],
        start_at=None,
        start_has_time=False,
        end_at=None,
        overall_basis=OverallBasis.UNKNOWN,
        year_inferred=True,
        tags=[ActivityTag.OTHER],
        eligibility=EligibilityConstraints(other_conditions="Cần phỏng vấn"),
    )
    ev = make_evaluation(
        act.id, category_code="C1", basis=DRLBasis.UNKNOWN, points_min=None, points_max=None
    )
    gain = UsefulGain(min=0.0, max=0.0, by_category={}, full_categories=["C1"], uncertain=True)
    conflict = ConflictResult(
        status=ConflictStatus.CONFLICT,
        feasible_session_ids=[],
        conflicting_session_ids=[s1.id],
        conflicts_with=[ConflictSource(kind=IntervalKind.GOOGLE, label=None)],
        message_vi="Trùng với Lịch Google.",
    )
    elig = EligibilityResult(status=EligibilityStatus.UNKNOWN, reasons_vi=["Cần phỏng vấn"])
    comp = ranking.components_for(act, profile, summary, ev, gain, conflict, now)

    reasons_vi, warnings_vi = explain.reasons(
        act,
        profile,
        summary,
        ev,
        gain,
        conflict,
        elig,
        comp,
        target_reached=False,
        now=now,
        is_reported=True,
    )
    assert 2 <= len(reasons_vi) <= 4
    joined = "\n".join(warnings_vi)
    assert "Lịch Google" in joined and "Trùng lịch" in joined
    assert "Cần phỏng vấn" in joined
    assert "Chưa có đánh giá ĐRL" in joined
    assert "Chưa rõ thời gian" in joined
    assert "suy đoán" in joined
    assert "báo thông tin chưa chính xác" in joined

    # Case 2: S5 full category explicit points warning
    ev_c1 = make_evaluation(
        act.id, category_code="C1", basis=DRLBasis.EXPLICIT, points_min=5.0, points_max=5.0
    )
    _, s5_warnings = explain.reasons(
        act.model_copy(update={"overall_basis": OverallBasis.EXPLICIT, "year_inferred": False}),
        profile,
        summary,
        ev_c1,
        UsefulGain(
            min=0.0,
            max=0.0,
            by_category={"C1": PointRange(min=0.0, max=0.0)},
            full_categories=["C1"],
            uncertain=False,
        ),
        ConflictResult(
            status=ConflictStatus.NO_CONFLICT,
            feasible_session_ids=[],
            conflicting_session_ids=[],
            conflicts_with=[],
            message_vi="Không trùng lịch",
        ),
        EligibilityResult(status=EligibilityStatus.ELIGIBLE, reasons_vi=["OK"]),
        comp,
        target_reached=False,
        now=now,
    )
    assert any("C1 của bạn đã đạt tối đa" in w for w in s5_warnings)
