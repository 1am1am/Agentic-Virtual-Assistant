"""Scenario suite: 10 synthetic student scenarios verifying top-3 expectations (spec M07 §9, S3, S5, S9)."""

from __future__ import annotations

import uuid
from datetime import UTC, timedelta

import pytest

from app.contracts.activity import ActivityDTO
from app.contracts.drl import EvaluationDTO, ScoreSummary
from app.contracts.enums import (
    ActivityFormat,
    ActivityTag,
    AttendanceRequirement,
    CalendarStatus,
    ConflictStatus,
    DRLBasis,
    EligibilityStatus,
    OverallBasis,
)
from app.contracts.extraction import EligibilityConstraints
from app.contracts.profile import ProfileDTO
from app.models.calendar import CalendarBusyInterval, CalendarConnection
from app.models.profile import Term
from app.modules.catalog import service as catalog_service
from app.modules.drl import service as drl_service
from app.modules.profile import service as profile_service
from app.modules.recommendation import service
from app.modules.tracker import service as tracker_service
from app.modules.verification import service as verification_service
from tests.unit.recommendation.conftest import (
    Clock,
    RecEnv,
    make_activity,
    make_evaluation,
    make_profile,
    make_session,
    make_summary,
    vn,
)


def _wire_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    profile: ProfileDTO,
    summary: ScoreSummary,
    activities: list[ActivityDTO],
    evaluations: dict[uuid.UUID, EvaluationDTO],
    reported_ids: list[uuid.UUID] | None = None,
) -> None:
    term_id = summary.term_id
    by_id = {a.id: a for a in activities}

    monkeypatch.setattr(profile_service, "get_profile", lambda db, uid: profile)
    monkeypatch.setattr(
        profile_service,
        "resolve_term",
        lambda db, uid: type(
            "TermObj",
            (),
            {
                "id": term_id,
                "start_date": vn(2026, 9, 1).date(),
                "end_date": vn(2027, 1, 31).date(),
            },
        )(),
    )
    monkeypatch.setattr(
        profile_service,
        "update_profile",
        lambda db, uid, upd: profile.model_copy(
            update={k: getattr(upd, k) for k in upd.model_fields_set}
        ),
    )
    monkeypatch.setattr(drl_service, "get_score_summary", lambda db, uid, tid: summary)
    monkeypatch.setattr(
        drl_service,
        "get_current_evaluations",
        lambda db, ids: {aid: evaluations[aid] for aid in ids if aid in evaluations},
    )
    monkeypatch.setattr(
        catalog_service, "list_recommendable_activities", lambda db, now: activities
    )
    monkeypatch.setattr(
        catalog_service,
        "get_activity",
        lambda db, aid, viewer_user_id=None: by_id[aid],
    )
    monkeypatch.setattr(tracker_service, "list_participations", lambda db, uid, statuses=None: [])
    monkeypatch.setattr(
        verification_service,
        "list_reported_activity_ids",
        lambda db, ids: [aid for aid in (reported_ids or []) if aid in ids],
    )


def _seed_term_and_google(rec_env: RecEnv, uid: uuid.UUID, blocks: list[tuple]) -> uuid.UUID:
    with rec_env.session() as db:
        term = Term(
            code="HK1-2627",
            name="Học kỳ 1 2026-2027",
            start_date=vn(2026, 9, 1).date(),
            end_date=vn(2027, 1, 31).date(),
            is_current=True,
        )
        db.add(term)
        db.flush()
        if blocks:
            db.add(
                CalendarConnection(
                    user_id=uid,
                    provider="google",
                    encrypted_refresh_token=b"enc",
                    calendar_ids=["primary"],
                    scopes=["https://www.googleapis.com/auth/calendar.freebusy"],
                    status=CalendarStatus.ACTIVE.value,
                    last_synced_at=vn(2026, 11, 20, 8, 0),
                )
            )
            for start, end in blocks:
                db.add(
                    CalendarBusyInterval(
                        user_id=uid,
                        calendar_id="primary",
                        start_at=start.astimezone(UTC),
                        end_at=end.astimezone(UTC),
                    )
                )
        db.commit()
        return term.id


def test_scenario_01_s9_google_calendar_conflict(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S9: Saturday 07:00-12:00 Google busy block demotes Saturday activity and warns 'Lịch Google'."""
    uid = rec_env.user()
    term_id = _seed_term_and_google(
        rec_env, uid, [(vn(2026, 11, 21, 7, 0), vn(2026, 11, 21, 12, 0))]
    )
    profile = make_profile(uid, interest_tags=[ActivityTag.CAREER, ActivityTag.VOLUNTEER])
    summary = make_summary(uid, term_id)

    a_thu = make_activity(
        title="Hội thảo Thứ Ba", start_at=vn(2026, 11, 24, 8, 0), end_at=vn(2026, 11, 24, 10, 0)
    )
    a_online = make_activity(
        title="Workshop Online",
        format=ActivityFormat.ONLINE,
        campus_code="online",
        tags=[ActivityTag.VOLUNTEER],
        start_at=vn(2026, 11, 25, 19, 0),
        end_at=vn(2026, 11, 25, 20, 30),
    )
    a_fri = make_activity(
        title="Tọa đàm Thứ Sáu", start_at=vn(2026, 11, 27, 14, 0), end_at=vn(2026, 11, 27, 16, 0)
    )
    a_sat = make_activity(
        title="Hoạt động Sáng Thứ Bảy",
        tags=[ActivityTag.VOLUNTEER],
        start_at=vn(2026, 11, 21, 8, 0),
        end_at=vn(2026, 11, 21, 11, 0),
    )
    evals = {
        a_thu.id: make_evaluation(a_thu.id, points_min=4.0, points_max=4.0),
        a_online.id: make_evaluation(
            a_online.id, category_code="C3", points_min=3.0, points_max=3.0
        ),
        a_fri.id: make_evaluation(
            a_fri.id, points_min=3.0, points_max=3.0, basis=DRLBasis.EXPLICIT
        ),
        a_sat.id: make_evaluation(a_sat.id, category_code="C3", points_min=5.0, points_max=5.0),
    }
    _wire_stubs(
        monkeypatch,
        profile=profile,
        summary=summary,
        activities=[a_thu, a_online, a_fri, a_sat],
        evaluations=evals,
    )

    with rec_env.session() as db:
        res = service.get_recommendations(db, uid)

    titles = [item.activity.title for item in res.items]
    assert res.calendar_connected is True
    assert titles[:3] == ["Hội thảo Thứ Ba", "Workshop Online", "Tọa đàm Thứ Sáu"]
    assert titles[-1] == "Hoạt động Sáng Thứ Bảy"
    sat_item = next(i for i in res.items if i.activity.id == a_sat.id)
    assert sat_item.conflict.status == ConflictStatus.CONFLICT
    assert any("Trùng lịch" in w and "Lịch Google" in w for w in sat_item.warnings_vi)


def test_scenario_02_s3_partial_session_feasible_reason(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3: Multi-day activity with 'chọn 1 buổi' shows partial conflict and suggests feasible day 27/11."""
    uid = rec_env.user()
    term_id = _seed_term_and_google(
        rec_env,
        uid,
        [
            (vn(2026, 11, 25, 7, 0), vn(2026, 11, 25, 17, 0)),
            (vn(2026, 11, 26, 7, 0), vn(2026, 11, 26, 12, 0)),
        ],
    )
    profile = make_profile(uid)
    summary = make_summary(uid, term_id)
    s25 = make_session(vn(2026, 11, 25, 8, 0), vn(2026, 11, 25, 11, 0), label="25/11")
    s26 = make_session(vn(2026, 11, 26, 8, 0), vn(2026, 11, 26, 11, 0), label="26/11")
    s27 = make_session(vn(2026, 11, 27, 8, 0), vn(2026, 11, 27, 11, 0), label="27/11")
    fest = make_activity(
        title="Ngày hội Nghề nghiệp",
        attendance_requirement=AttendanceRequirement.ANY_ONE_SESSION,
        sessions=[s25, s26, s27],
        start_at=vn(2026, 11, 25, 8, 0),
        end_at=vn(2026, 11, 27, 17, 0),
    )
    ev = make_evaluation(fest.id, category_code="C2", points_min=4.0, points_max=4.0)
    _wire_stubs(
        monkeypatch, profile=profile, summary=summary, activities=[fest], evaluations={fest.id: ev}
    )

    with rec_env.session() as db:
        res = service.get_recommendations(db, uid)

    item = res.items[0]
    assert item.conflict.status == ConflictStatus.PARTIAL
    assert item.conflict.feasible_session_ids == [s27.id]
    assert any("Bạn có thể tham gia buổi 27/11" in r for r in item.reasons_vi)


def test_scenario_03_s5_full_category_ranks_lower_with_warning(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S5: C1 at 20/20 max ranks C1-only activity below C2/C3 activities and emits full-category warning."""
    uid = rec_env.user()
    term_id = _seed_term_and_google(rec_env, uid, [])
    profile = make_profile(uid)
    summary = make_summary(uid, term_id, potential_by_cat={"C1": 20.0, "C2": 5.0, "C3": 5.0})

    a_c1 = make_activity(
        title="CLB Học thuật C1", start_at=vn(2026, 11, 24, 9, 0), end_at=vn(2026, 11, 24, 11, 0)
    )
    a_c2 = make_activity(
        title="Sinh hoạt Công dân C2",
        start_at=vn(2026, 11, 24, 9, 0),
        end_at=vn(2026, 11, 24, 11, 0),
    )
    a_c3 = make_activity(
        title="Hiến máu C3", start_at=vn(2026, 11, 25, 9, 0), end_at=vn(2026, 11, 25, 11, 0)
    )
    evals = {
        a_c1.id: make_evaluation(
            a_c1.id, category_code="C1", category_name="Học tập", points_min=5.0, points_max=5.0
        ),
        a_c2.id: make_evaluation(
            a_c2.id,
            category_code="C2",
            category_name="Ý thức kỷ luật",
            points_min=5.0,
            points_max=5.0,
        ),
        a_c3.id: make_evaluation(
            a_c3.id,
            category_code="C3",
            category_name="Hoạt động chính trị - xã hội",
            points_min=3.0,
            points_max=3.0,
        ),
    }
    _wire_stubs(
        monkeypatch,
        profile=profile,
        summary=summary,
        activities=[a_c1, a_c2, a_c3],
        evaluations=evals,
    )

    with rec_env.session() as db:
        res = service.get_recommendations(db, uid)

    assert [i.activity.title for i in res.items] == [
        "Sinh hoạt Công dân C2",
        "Hiến máu C3",
        "CLB Học thuật C1",
    ]
    c1_item = res.items[-1]
    assert c1_item.useful_gain.min == 0.0
    assert c1_item.components.drl == 0.0
    assert any("C1 của bạn đã đạt tối đa" in w for w in c1_item.warnings_vi)


def test_scenario_04_target_reached_prioritizes_preference(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Target reached: shifts DRL weight to preference, boosting liked arts activity."""
    uid = rec_env.user()
    term_id = _seed_term_and_google(rec_env, uid, [])
    profile = make_profile(
        uid, interest_tags=[ActivityTag.ARTS_CULTURE], preferred_formats=[ActivityFormat.ONLINE]
    )
    summary = make_summary(uid, term_id, target_total=80.0, total_expected_min=85.0)

    a_art = make_activity(
        title="Đêm nhạc Sinh viên",
        tags=[ActivityTag.ARTS_CULTURE],
        format=ActivityFormat.ONLINE,
        campus_code="online",
        start_at=vn(2026, 11, 24, 19, 0),
        end_at=vn(2026, 11, 24, 21, 0),
    )
    a_drl = make_activity(
        title="Hội nghị Chuyên đề",
        tags=[ActivityTag.ACADEMIC_SEMINAR],
        start_at=vn(2026, 11, 24, 8, 0),
        end_at=vn(2026, 11, 24, 11, 0),
    )
    evals = {
        a_art.id: make_evaluation(
            a_art.id, category_code="C3", points_min=1.0, points_max=1.0, basis=DRLBasis.ESTIMATED
        ),
        a_drl.id: make_evaluation(
            a_drl.id, category_code="C1", points_min=5.0, points_max=5.0, basis=DRLBasis.EXPLICIT
        ),
    }
    _wire_stubs(
        monkeypatch, profile=profile, summary=summary, activities=[a_drl, a_art], evaluations=evals
    )

    with rec_env.session() as db:
        res = service.get_recommendations(db, uid)

    assert res.target_reached is True
    assert res.items[0].activity.title == "Đêm nhạc Sinh viên"


def test_scenario_05_faculty_cohort_and_other_conditions_filtering(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eligibility excludes wrong faculty/cohort while keeping unknown-condition activities with warning."""
    uid = rec_env.user()
    term_id = _seed_term_and_google(rec_env, uid, [])
    profile = make_profile(uid, faculty_code="cntt", cohort="K2023")
    summary = make_summary(uid, term_id)

    a_cntt = make_activity(
        title="Hackathon CNTT",
        eligibility=EligibilityConstraints(faculty_codes=["cntt"], cohorts=["K23"]),
    )
    a_hoa = make_activity(
        title="Seminar Hóa học",
        eligibility=EligibilityConstraints(faculty_codes=["hoa_hoc"]),
    )
    a_gpa = make_activity(
        title="Học bổng Tài năng",
        eligibility=EligibilityConstraints(
            open_to_all_students=True, other_conditions="GPA >= 3.2"
        ),
    )
    a_open = make_activity(
        title="Ngày hội Việc làm",
        eligibility=EligibilityConstraints(open_to_all_students=True),
    )
    evals = {a.id: make_evaluation(a.id) for a in (a_cntt, a_hoa, a_gpa, a_open)}
    _wire_stubs(
        monkeypatch,
        profile=profile,
        summary=summary,
        activities=[a_hoa, a_cntt, a_gpa, a_open],
        evaluations=evals,
    )

    with rec_env.session() as db:
        res = service.get_recommendations(db, uid)

    titles = {item.activity.title for item in res.items}
    assert "Seminar Hóa học" not in titles
    assert titles == {"Hackathon CNTT", "Học bổng Tài năng", "Ngày hội Việc làm"}
    gpa_item = next(i for i in res.items if i.activity.title == "Học bổng Tài năng")
    assert gpa_item.eligibility.status == EligibilityStatus.UNKNOWN
    assert any("GPA >= 3.2" in w for w in gpa_item.warnings_vi)


def test_scenario_06_blank_profile_runs_cleanly_with_neutral_defaults(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blank student profile uses neutral defaults (0.5 preference/location) and warns unknown eligibility."""
    uid = rec_env.user()
    term_id = _seed_term_and_google(rec_env, uid, [])
    blank = make_profile(
        uid,
        faculty_code=None,
        cohort=None,
        preferred_campus_codes=[],
        preferred_formats=[],
        interest_tags=[],
        onboarding_completed=False,
    )
    summary = make_summary(uid, term_id)
    a_open = make_activity(title="Hoạt động Chung")
    a_fac = make_activity(
        title="Hoạt động Riêng Khoa", eligibility=EligibilityConstraints(faculty_codes=["cntt"])
    )
    evals = {a.id: make_evaluation(a.id) for a in (a_open, a_fac)}
    _wire_stubs(
        monkeypatch, profile=blank, summary=summary, activities=[a_fac, a_open], evaluations=evals
    )

    with rec_env.session() as db:
        res = service.get_recommendations(db, uid)

    assert len(res.items) == 2
    assert res.calendar_connected is False
    open_item = next(i for i in res.items if i.activity.id == a_open.id)
    assert open_item.components.preference == 0.5
    assert open_item.components.location == 0.5
    fac_item = next(i for i in res.items if i.activity.id == a_fac.id)
    assert fac_item.eligibility.status == EligibilityStatus.UNKNOWN


def test_scenario_07_urgent_deadline_ordering(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Urgent registration deadline <= 3d beats no deadline which beats >= 14d deadline."""
    uid = rec_env.user()
    term_id = _seed_term_and_google(rec_env, uid, [])
    now = vn(2026, 11, 20, 9, 0)
    profile = make_profile(uid)
    summary = make_summary(uid, term_id)

    a_urgent = make_activity(title="Đóng đơn sớm", registration_deadline=now + timedelta(days=2))
    a_none = make_activity(title="Không ghi hạn", registration_deadline=None)
    a_far = make_activity(title="Hạn còn xa", registration_deadline=now + timedelta(days=20))
    evals = {a.id: make_evaluation(a.id) for a in (a_urgent, a_none, a_far)}
    _wire_stubs(
        monkeypatch,
        profile=profile,
        summary=summary,
        activities=[a_far, a_none, a_urgent],
        evaluations=evals,
    )

    with rec_env.session() as db:
        res = service.get_recommendations(db, uid)

    assert [i.activity.title for i in res.items] == ["Đóng đơn sớm", "Không ghi hạn", "Hạn còn xa"]
    assert any("Hạn đăng ký còn 2 ngày" in r for r in res.items[0].reasons_vi)


def test_scenario_08_campus_and_online_preference_order(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preferred campus (linh_trung) and Online beat unknown campus which beats other campus (nvc)."""
    uid = rec_env.user()
    term_id = _seed_term_and_google(rec_env, uid, [])
    profile = make_profile(
        uid, preferred_campus_codes=["linh_trung"], preferred_formats=[ActivityFormat.OFFLINE]
    )
    summary = make_summary(uid, term_id)

    a_lt = make_activity(
        title="Cơ sở Linh Trung", campus_code="linh_trung", start_at=vn(2026, 11, 24, 8, 0)
    )
    a_unk = make_activity(title="Chưa rõ cơ sở", campus_code=None, start_at=vn(2026, 11, 25, 8, 0))
    a_nvc = make_activity(title="Cơ sở NVC", campus_code="nvc", start_at=vn(2026, 11, 26, 8, 0))
    a_on = make_activity(
        title="Hội thảo Trực tuyến",
        format=ActivityFormat.ONLINE,
        campus_code="online",
        start_at=vn(2026, 11, 27, 8, 0),
    )
    evals = {a.id: make_evaluation(a.id) for a in (a_lt, a_unk, a_nvc, a_on)}
    _wire_stubs(
        monkeypatch,
        profile=profile,
        summary=summary,
        activities=[a_nvc, a_unk, a_on, a_lt],
        evaluations=evals,
    )

    with rec_env.session() as db:
        res = service.get_recommendations(db, uid)

    titles = [i.activity.title for i in res.items]
    assert (
        titles.index("Cơ sở Linh Trung") < titles.index("Chưa rõ cơ sở") < titles.index("Cơ sở NVC")
    )
    assert res.items[titles.index("Hội thảo Trực tuyến")].components.location == 1.0


def test_scenario_09_hide_and_not_interested_rerank(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hide excludes an activity immediately; mark_not_interested updates tags and re-ranks remaining items."""
    uid = rec_env.user()
    term_id = _seed_term_and_google(rec_env, uid, [])
    state = {
        "profile": make_profile(uid, interest_tags=[ActivityTag.SPORTS, ActivityTag.CAREER]),
    }
    rec_env.seed_activity_id(a1_id := uuid.uuid4())

    a1 = make_activity(
        id=a1_id, title="Giải Bóng đá 1", tags=[ActivityTag.SPORTS], start_at=vn(2026, 11, 23, 8, 0)
    )
    a2 = make_activity(
        title="Giải Bóng đá 2", tags=[ActivityTag.SPORTS], start_at=vn(2026, 11, 24, 8, 0)
    )
    a3 = make_activity(
        title="Ngày hội Career", tags=[ActivityTag.CAREER], start_at=vn(2026, 11, 25, 8, 0)
    )
    evals = {a.id: make_evaluation(a.id, points_min=3.0, points_max=3.0) for a in (a1, a2, a3)}
    _wire_stubs(
        monkeypatch,
        profile=state["profile"],
        summary=make_summary(uid, term_id),
        activities=[a1, a2, a3],
        evaluations=evals,
    )
    monkeypatch.setattr(profile_service, "get_profile", lambda db, user_id: state["profile"])

    def _update(db, user_id, upd):
        state["profile"] = state["profile"].model_copy(
            update={k: getattr(upd, k) for k in upd.model_fields_set}
        )
        return state["profile"]

    monkeypatch.setattr(profile_service, "update_profile", _update)

    with rec_env.session() as db:
        initial = service.get_recommendations(db, uid)
        assert [i.activity.title for i in initial.items[:3]] == [
            "Giải Bóng đá 1",
            "Giải Bóng đá 2",
            "Ngày hội Career",
        ]
        service.hide_activity(db, uid, a1.id)
        db.commit()
        after_hide = service.get_recommendations(db, uid)
        assert [i.activity.title for i in after_hide.items] == [
            "Giải Bóng đá 2",
            "Ngày hội Career",
        ]
        updated = service.mark_not_interested(db, uid, ActivityTag.SPORTS)
        db.commit()
        assert ActivityTag.SPORTS not in updated.interest_tags
        after_not_int = service.get_recommendations(db, uid)
        assert after_not_int.items[0].activity.title == "Ngày hội Career"


def test_scenario_10_reported_unknown_time_unknown_drl_year_inferred(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch, rec_clock: Clock
) -> None:
    """Uncertain/reported activity still renders 2-4 truthful reasons and all mandatory warnings."""
    del rec_clock
    uid = rec_env.user()
    term_id = _seed_term_and_google(rec_env, uid, [])
    profile = make_profile(uid, interest_tags=[ActivityTag.ENVIRONMENT])
    summary = make_summary(uid, term_id)

    a_uncertain = make_activity(
        title="Chiến dịch Xanh",
        tags=[ActivityTag.ENVIRONMENT],
        start_at=None,
        start_has_time=False,
        end_at=None,
        overall_basis=OverallBasis.UNKNOWN,
        year_inferred=True,
        eligibility=EligibilityConstraints(other_conditions="Mang theo thẻ SV"),
    )
    a_solid = make_activity(title="Hội thảo Chính thức", tags=[ActivityTag.ENVIRONMENT])
    evals = {
        a_uncertain.id: make_evaluation(
            a_uncertain.id,
            category_code=None,
            basis=DRLBasis.UNKNOWN,
            points_min=None,
            points_max=None,
        ),
        a_solid.id: make_evaluation(a_solid.id, category_code="C3", points_min=4.0, points_max=4.0),
    }
    _wire_stubs(
        monkeypatch,
        profile=profile,
        summary=summary,
        activities=[a_uncertain, a_solid],
        evaluations=evals,
        reported_ids=[a_uncertain.id],
    )

    with rec_env.session() as db:
        res = service.get_recommendations(db, uid)

    assert res.items[0].activity.title == "Hội thảo Chính thức"
    uncertain = res.items[1]
    assert uncertain.conflict.status == ConflictStatus.UNKNOWN  # never CONFLICT when time unknown
    assert 2 <= len(uncertain.reasons_vi) <= 4
    warnings_text = "\n".join(uncertain.warnings_vi)
    assert "Chưa rõ thời gian" in warnings_text
    assert "Chưa có đánh giá ĐRL" in warnings_text
    assert "Năm tổ chức được suy đoán" in warnings_text
    assert "Có người báo thông tin chưa chính xác" in warnings_text
    assert "Mang theo thẻ SV" in warnings_text
