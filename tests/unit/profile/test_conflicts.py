"""Pure detect_conflict: REC-02 (a)–(e), S3, S4, S9, boundaries, missing end, self-conflict (M08 §9)."""

from app.contracts.activity import ActivityDTO
from app.contracts.common import Interval
from app.contracts.enums import AttendanceRequirement, ConflictStatus, IntervalKind
from app.core.stubs import load_fixture
from app.modules.profile import schedule
from app.modules.profile.service import detect_conflict
from tests.m8_support import make_activity, make_session, vn

AR = AttendanceRequirement
CS = ConflictStatus


def busy(start, end, kind=IntervalKind.CLASS, label=None) -> Interval:
    return Interval(start=start, end=end, kind=kind, label=label)


def festival(requirement: AttendanceRequirement = AR.ANY_ONE_SESSION) -> ActivityDTO:
    sessions = [
        make_session(vn(2026, 11, d, 8), vn(2026, 11, d, 11), label=f"Ngày {d}")
        for d in (25, 26, 27)
    ]
    return make_activity(
        title="Lễ hội",
        sessions=sessions,
        attendance_requirement=requirement,
        start_at=vn(2026, 11, 25, 8),
        start_has_time=True,
        end_at=vn(2026, 11, 27, 11),
    )


# --- REC-02 scenarios -------------------------------------------------------------------------


def test_a_three_day_festival_any_one_session_one_free_is_partial() -> None:
    act = festival()
    blocks = [
        busy(vn(2026, 11, 25, 7), vn(2026, 11, 25, 12), label="CTDL"),
        busy(vn(2026, 11, 26, 9), vn(2026, 11, 26, 10), label="OOP"),
    ]
    r = detect_conflict(blocks, act)
    assert r.status == CS.PARTIAL
    assert r.feasible_session_ids == [act.sessions[2].id]
    assert set(r.conflicting_session_ids) == {act.sessions[0].id, act.sessions[1].id}
    assert "Bạn có thể tham gia buổi 27/11" in r.message_vi  # S3 reason


def test_b_all_sessions_overlap_classes_is_conflict() -> None:
    act = festival(AR.ALL_SESSIONS)
    blocks = [busy(vn(2026, 11, 26, 8), vn(2026, 11, 26, 9), label="CTDL")]
    r = detect_conflict(blocks, act)
    assert r.status == CS.CONFLICT
    assert r.feasible_session_ids == []
    assert [s.label for s in r.conflicts_with] == ["CTDL"]
    assert "Lịch học: CTDL" in r.message_vi


def test_c_time_unknown_is_unknown_never_conflict() -> None:
    act = make_activity(start_at=vn(2026, 11, 21), start_has_time=False)  # date only
    everything = [busy(vn(2026, 11, 1), vn(2026, 12, 31))]
    r = detect_conflict(everything, act)
    assert r.status == CS.UNKNOWN
    assert r.message_vi == "Chưa rõ thời gian nên chưa kiểm tra được trùng lịch"
    assert r.conflicts_with == []


def test_d_overlap_with_google_busy_block_is_conflict() -> None:
    act = make_activity(
        start_at=vn(2026, 11, 21, 7, 30), start_has_time=True, end_at=vn(2026, 11, 21, 11)
    )
    r = detect_conflict([busy(vn(2026, 11, 21, 7), vn(2026, 11, 21, 12), IntervalKind.GOOGLE)], act)
    assert r.status == CS.CONFLICT
    assert r.conflicts_with[0].kind == IntervalKind.GOOGLE
    assert r.conflicts_with[0].label is None
    assert "Lịch Google" in r.message_vi


def test_e_overlap_with_another_planned_activity_is_conflict() -> None:
    act = make_activity(
        start_at=vn(2026, 11, 21, 8), start_has_time=True, end_at=vn(2026, 11, 21, 10)
    )
    other = busy(vn(2026, 11, 21, 9), vn(2026, 11, 21, 12), IntervalKind.ACTIVITY, "Ngày hội X")
    r = detect_conflict([other], act)
    assert r.status == CS.CONFLICT
    assert "Hoạt động khác: Ngày hội X" in r.message_vi


# --- example scenarios S3, S4, S9 (spec §6.8.4) -----------------------------------------------


def test_s3_busy_25th_and_morning_26th_partial_can_join_27th() -> None:
    act = load_fixture(ActivityDTO, "s3_festival_one_session")
    blocks = [
        busy(vn(2026, 11, 25, 0), vn(2026, 11, 26, 0), IntervalKind.BUSY, "Về quê"),
        busy(vn(2026, 11, 26, 7), vn(2026, 11, 26, 12), label="Giải tích"),
    ]
    r = detect_conflict(blocks, act)
    assert r.status == CS.PARTIAL
    assert "Bạn có thể tham gia buổi 27/11" in r.message_vi


def test_s4_unknown_time_fixture() -> None:
    act = load_fixture(ActivityDTO, "s4_unknown_time")
    assert detect_conflict([busy(vn(2026, 1, 1), vn(2027, 1, 1))], act).status == CS.UNKNOWN


def test_s9_google_saturday_morning_blocks_s1() -> None:
    act = load_fixture(ActivityDTO, "s1_blood_donation")
    google = load_fixture(Interval, "s9_google_saturday_morning")
    r = detect_conflict([google], act)
    assert r.status == CS.CONFLICT
    assert [s.kind for s in r.conflicts_with] == [IntervalKind.GOOGLE]


# --- boundaries and special rules -------------------------------------------------------------


def test_touching_intervals_do_not_overlap() -> None:
    act = make_activity(
        start_at=vn(2026, 11, 21, 9), start_has_time=True, end_at=vn(2026, 11, 21, 11)
    )
    before = busy(vn(2026, 11, 21, 7), vn(2026, 11, 21, 9))
    after = busy(vn(2026, 11, 21, 11), vn(2026, 11, 21, 13))
    assert detect_conflict([before, after], act).status == CS.NO_CONFLICT


def test_missing_end_assumes_two_hours_and_says_so() -> None:
    act = make_activity(start_at=vn(2026, 11, 21, 9), start_has_time=True, end_at=None)
    at_10 = busy(vn(2026, 11, 21, 10, 30), vn(2026, 11, 21, 12))
    at_11 = busy(vn(2026, 11, 21, 11), vn(2026, 11, 21, 12))
    r = detect_conflict([at_10], act)
    assert r.status == CS.CONFLICT
    assert "tạm tính 2 giờ" in r.message_vi
    assert detect_conflict([at_11], act).status == CS.NO_CONFLICT


def test_no_busy_is_no_conflict_with_all_sessions_feasible() -> None:
    act = festival()
    r = detect_conflict([], act)
    assert r.status == CS.NO_CONFLICT
    assert r.feasible_session_ids == [s.id for s in act.sessions]
    assert r.message_vi == "Không trùng lịch"


def test_specific_sessions_uses_selection_as_one_option() -> None:
    act = festival(AR.SPECIFIC_SESSIONS)
    blocks = [busy(vn(2026, 11, 25, 8), vn(2026, 11, 25, 9))]
    chosen = [act.sessions[1].id, act.sessions[2].id]
    assert detect_conflict(blocks, act, chosen).status == CS.NO_CONFLICT
    assert detect_conflict(blocks, act, [act.sessions[0].id]).status == CS.CONFLICT
    # without a selection every session is its own option -> partial
    assert detect_conflict(blocks, act).status == CS.PARTIAL


def test_unknown_requirement_is_capped_at_partial() -> None:
    act = festival(AR.UNKNOWN)
    everything = [busy(vn(2026, 11, 25), vn(2026, 11, 28))]
    r = detect_conflict(everything, act)
    assert r.status == CS.PARTIAL
    assert r.feasible_session_ids == []


def test_untimed_session_never_turns_into_conflict() -> None:
    timed = make_session(vn(2026, 11, 25, 8), vn(2026, 11, 25, 11))
    untimed = make_session(vn(2026, 11, 26), has_time=False)
    act = make_activity(sessions=[timed, untimed], attendance_requirement=AR.ANY_ONE_SESSION)
    r = detect_conflict([busy(vn(2026, 11, 25, 7), vn(2026, 11, 25, 12))], act)
    assert r.status == CS.UNKNOWN
    all_required = act.model_copy(update={"attendance_requirement": AR.ALL_SESSIONS})
    assert (
        detect_conflict([busy(vn(2026, 11, 25, 7), vn(2026, 11, 25, 12))], all_required).status
        == CS.UNKNOWN
    )


def test_multi_day_range_blocks_whole_range_only_when_continuous() -> None:
    long = dict(start_at=vn(2026, 11, 25, 8), start_has_time=True, end_at=vn(2026, 11, 27, 17))
    night = [busy(vn(2026, 11, 26, 20), vn(2026, 11, 26, 22))]
    continuous = make_activity(attendance_requirement=AR.ALL_SESSIONS, **long)
    assert detect_conflict(night, continuous).status == CS.CONFLICT
    flexible = make_activity(attendance_requirement=AR.ANY_ONE_SESSION, **long)
    assert detect_conflict(night, flexible).status == CS.UNKNOWN


def test_self_conflict_google_block_of_the_same_activity_is_dropped() -> None:
    act = make_activity(
        start_at=vn(2026, 11, 21, 7, 30), start_has_time=True, end_at=vn(2026, 11, 21, 11)
    )
    own = busy(vn(2026, 11, 21, 7, 27), vn(2026, 11, 21, 11, 4), IntervalKind.GOOGLE)
    other = busy(vn(2026, 11, 21, 7), vn(2026, 11, 21, 12), IntervalKind.GOOGLE)
    kept = schedule.drop_self_conflicts([own, other], act)
    assert kept == [other]
    assert detect_conflict(schedule.drop_self_conflicts([own], act), act).status == CS.NO_CONFLICT


def test_sources_are_deduplicated() -> None:
    act = festival(AR.ALL_SESSIONS)
    blocks = [busy(vn(2026, 11, d, 8), vn(2026, 11, d, 9), label="CTDL") for d in (25, 26)]
    assert len(detect_conflict(blocks, act).conflicts_with) == 1
