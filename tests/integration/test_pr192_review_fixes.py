"""Regression tests for post-PR-#192 review fixes (BUG 01 – BUG 07)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import ActivityStatus, ConflictStatus, ParticipationStatus
from app.core.errors import InvalidTransitionError
from app.core.timeutil import now
from app.models.catalog import Activity, ActivitySession
from app.models.profile import Term
from app.models.tracker import Participation
from app.modules.profile import conflicts
from app.modules.profile import service as profile_service
from app.modules.tracker import state_machine
from tests.m8_support import make_activity, make_session, vn

HX = {"HX-Request": "true"}


def _ensure_term(db: Session) -> UUID:
    existing = db.query(Term).filter(Term.is_current.is_(True)).first()
    if existing:
        return existing.id
    t = Term(
        id=uuid4(),
        code=f"2026-2027-HK1-{uuid4().hex[:4]}",
        name="Học kỳ 1 · 2026-2027",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 1, 31),
        is_current=True,
    )
    db.add(t)
    db.flush()
    return t.id


def test_bug02_postponed_activity_returns_unknown_conflict_and_hides_register_cta(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """BUG 02: Postponed activities (single or multi-session) must return UNKNOWN conflict
    with postponement message and hide the prominent registration CTA on detail page."""
    # Pure conflict detection checks (single & multi-session)
    s1 = make_session(vn(2026, 12, 20, 8), vn(2026, 12, 20, 10))
    single_postponed = make_activity(
        start_at=vn(2026, 12, 20, 8),
        start_has_time=True,
        end_at=vn(2026, 12, 20, 10),
        schedule_postponed=True,
    )
    multi_postponed = make_activity(sessions=[s1], schedule_postponed=True)

    for act in (single_postponed, multi_postponed):
        res = profile_service.detect_conflict([], act)
        assert res.status == ConflictStatus.UNKNOWN
        assert res.message_vi == conflicts.MSG_POSTPONED

    # Full HTTP check on detail page and conflict partial
    ts = now()
    email = f"pr192-bug02-{uuid4().hex[:6]}@hcmus.edu.vn"
    make_user(email)
    aid = uuid4()
    with session_factory() as db:
        db.add(
            Activity(
                id=aid,
                title="Hội thảo tạm hoãn có URL đăng ký",
                status=ActivityStatus.PUBLISHED.value,
                start_at=ts + timedelta(days=5),
                end_at=ts + timedelta(days=5, hours=2),
                start_has_time=True,
                schedule_postponed=True,
                registration_url="https://example.com/register",
                registration_deadline=None,
                confidence_level="high",
            )
        )
        db.commit()

    client = login_as(email)
    detail = client.get(f"/activities/{aid}")
    assert detail.status_code == 200
    assert "Đăng ký với ban tổ chức" not in detail.text
    assert "tạm ẩn đăng ký mới" in detail.text

    conflict_html = client.get(f"/partials/conflict/{aid}", headers=HX)
    assert conflict_html.status_code == 200
    assert "Không trùng lịch" not in conflict_html.text
    assert "Chưa thể kiểm tra trùng lịch vì hoạt động đang tạm hoãn." in conflict_html.text


def test_bug03_focus_deep_link_resolves_exact_page_and_protects_privacy(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """BUG 03: /tracker?focus={pid} redirects to the exact page (1, 2, or 3) containing the card,
    falls back to All if tab no longer matches, and never leaks another user's participation."""
    ts = now()
    email_a = f"pr192-bug03a-{uuid4().hex[:6]}@hcmus.edu.vn"
    email_b = f"pr192-bug03b-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid_a = make_user(email_a)
    uid_b = make_user(email_b)

    pids_a: list[UUID] = []
    aids_a: list[UUID] = []
    other_pid = uuid4()
    with session_factory() as db:
        term_id = _ensure_term(db)
        for i in range(30):
            aid = uuid4()
            pid = uuid4()
            aids_a.append(aid)
            pids_a.append(pid)
            db.add(
                Activity(
                    id=aid,
                    title=f"Hoạt động phân trang #{i:02d}",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=ts + timedelta(days=1 + i),
                    end_at=ts + timedelta(days=1 + i, hours=2),
                    start_has_time=True,
                    confidence_level="high",
                )
            )
            db.flush()
            db.add(
                Participation(
                    id=pid,
                    user_id=uid_a,
                    activity_id=aid,
                    term_id=term_id,
                    status=ParticipationStatus.PLANNED.value,
                    role="participant",
                )
            )
        # User B's own participation (must not be resolvable by User A)
        other_aid = uuid4()
        db.add(
            Activity(
                id=other_aid,
                title="Bài của user B",
                status=ActivityStatus.PUBLISHED.value,
                start_at=ts + timedelta(days=35),
                end_at=ts + timedelta(days=35, hours=2),
                start_has_time=True,
                confidence_level="high",
            )
        )
        db.flush()
        db.add(
            Participation(
                id=other_pid,
                user_id=uid_b,
                activity_id=other_aid,
                term_id=term_id,
                status=ParticipationStatus.PLANNED.value,
                role="participant",
            )
        )
        db.commit()

    client_a = login_as(email_a)

    # Track button partial emits /tracker?focus={pid}#p-{pid} (and preserves tab hint from back)
    btn = client_a.get(
        f"/partials/track-button/{aids_a[15]}?back=%2Ftracker%3Ftab%3Dupcoming%26page%3D2",
        headers=HX,
    )
    assert btn.status_code == 200
    assert f"focus={pids_a[15]}" in btn.text
    assert "tab=upcoming" in btn.text

    # Item 0 -> page 1, Item 15 -> page 2, Item 28 -> page 3
    r1 = client_a.get(f"/tracker?focus={pids_a[0]}", follow_redirects=False)
    assert r1.status_code == 302
    assert r1.headers["location"] == f"/tracker#p-{pids_a[0]}"

    r2 = client_a.get(f"/tracker?focus={pids_a[15]}", follow_redirects=False)
    assert r2.status_code == 302
    assert r2.headers["location"] == f"/tracker?page=2#p-{pids_a[15]}"

    r3 = client_a.get(f"/tracker?focus={pids_a[28]}", follow_redirects=False)
    assert r3.status_code == 302
    assert r3.headers["location"] == f"/tracker?page=3#p-{pids_a[28]}"

    # Fallback: tab=attended does not contain planned item -> falls back to All on exact page
    r_fb = client_a.get(f"/tracker?tab=attended&focus={pids_a[15]}", follow_redirects=False)
    assert r_fb.status_code == 302
    assert r_fb.headers["location"] == f"/tracker?page=2#p-{pids_a[15]}"

    # Privacy & invalid UUID: other user's pid or garbage -> clean redirect without anchor/error
    r_other = client_a.get(f"/tracker?focus={other_pid}", follow_redirects=False)
    assert r_other.status_code == 302
    assert str(other_pid) not in r_other.headers["location"]
    r_bad = client_a.get("/tracker?focus=not-a-uuid", follow_redirects=False)
    assert r_bad.status_code == 302
    assert r_bad.headers["location"] == "/tracker"


def test_bug04_no_date_activity_blocks_checkin_and_keeps_register_and_corrections(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    """BUG 04: Activity with no start_at and no dated sessions keeps 'Tôi đã đăng ký',
    blocks planned/registered -> attended/missed, hides add-to-calendar, and keeps attended<->missed."""
    undated = make_activity(start_at=None, end_at=None)
    now_dt = vn(2026, 12, 14, 15)

    assert ParticipationStatus.REGISTERED in state_machine.allowed_transitions(
        ParticipationStatus.PLANNED, undated, now_dt
    )
    assert ParticipationStatus.ATTENDED not in state_machine.allowed_transitions(
        ParticipationStatus.PLANNED, undated, now_dt
    )
    assert ParticipationStatus.ATTENDED not in state_machine.allowed_transitions(
        ParticipationStatus.REGISTERED, undated, now_dt
    )
    with pytest.raises(InvalidTransitionError):
        state_machine.check_transition(
            ParticipationStatus.PLANNED, ParticipationStatus.ATTENDED, undated, now_dt
        )
    with pytest.raises(InvalidTransitionError):
        state_machine.check_transition(
            ParticipationStatus.REGISTERED, ParticipationStatus.MISSED, undated, now_dt
        )
    # Corrections on already-recorded results remain unlocked
    state_machine.check_transition(
        ParticipationStatus.ATTENDED, ParticipationStatus.MISSED, undated, now_dt
    )
    state_machine.check_transition(
        ParticipationStatus.MISSED, ParticipationStatus.ATTENDED, undated, now_dt
    )

    # HTTP flow check
    email = f"pr192-bug04-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    aid = uuid4()
    pid = uuid4()
    with session_factory() as db:
        term_id = _ensure_term(db)
        db.add(
            Activity(
                id=aid,
                title="Hoạt động chưa có ngày diễn ra",
                status=ActivityStatus.PUBLISHED.value,
                start_at=None,
                end_at=None,
                start_has_time=False,
                confidence_level="high",
            )
        )
        db.flush()
        db.add(
            Participation(
                id=pid,
                user_id=uid,
                activity_id=aid,
                term_id=term_id,
                status=ParticipationStatus.PLANNED.value,
                role="participant",
            )
        )
        db.commit()

    client = login_as(email)
    tok = csrf_for(client)
    page = client.get("/tracker")
    assert page.status_code == 200
    assert "no-store" in page.headers.get("cache-control", "")  # BUG 01 header check
    assert "Tôi đã đăng ký" in page.text
    assert "Chưa có ngày diễn ra để ghi nhận tham gia." in page.text
    assert "Thêm lịch thủ công" not in client.get(f"/tracker/{pid}/panel", headers=HX).text

    # API rejects attended directly with 409
    bad = client.post(
        f"/tracker/{pid}/transition?variant=workspace",
        headers=HX,
        data={"csrf_token": tok, "to_status": "attended"},
    )
    assert bad.status_code == 409


def test_bug05_and_bug07_ended_activity_ux_and_withdraw_copy(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    """BUG 05: Ended activity hides registration CTA on detail, replaces 'Lên kế hoạch' with
    'Ghi nhận đã tham gia' on Tracker, and allows direct interested -> attended.
    BUG 07: Withdrawing from a plan uses updated copy (not 'mục Đã lưu')."""
    ts = now()
    email = f"pr192-bug05-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    aid_ended = uuid4()
    pid_ended = uuid4()
    aid_future = uuid4()
    pid_future = uuid4()

    with session_factory() as db:
        term_id = _ensure_term(db)
        db.add_all(
            [
                Activity(
                    id=aid_ended,
                    title="Hội thảo đã kết thúc có URL đăng ký",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=ts - timedelta(days=3),
                    end_at=ts - timedelta(days=3) + timedelta(hours=2),
                    start_has_time=True,
                    registration_url="https://example.com/old-reg",
                    registration_deadline=None,
                    confidence_level="high",
                ),
                Activity(
                    id=aid_future,
                    title="Hội thảo sắp tới để rút kế hoạch",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=ts + timedelta(days=4),
                    end_at=ts + timedelta(days=4, hours=2),
                    start_has_time=True,
                    confidence_level="high",
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                Participation(
                    id=pid_ended,
                    user_id=uid,
                    activity_id=aid_ended,
                    term_id=term_id,
                    status=ParticipationStatus.INTERESTED.value,
                    role="participant",
                ),
                Participation(
                    id=pid_future,
                    user_id=uid,
                    activity_id=aid_future,
                    term_id=term_id,
                    status=ParticipationStatus.REGISTERED.value,
                    role="participant",
                ),
            ]
        )
        db.commit()

    client = login_as(email)
    tok = csrf_for(client)

    # Detail page hides registration CTA for ended activity
    detail = client.get(f"/activities/{aid_ended}")
    assert detail.status_code == 200
    assert "Đăng ký với ban tổ chức" not in detail.text
    assert "Hoạt động đã kết thúc." in detail.text

    # Tracker offers "Ghi nhận đã tham gia" (and NOT "Lên kế hoạch") for ended saved activity
    tracker_html = client.get("/tracker").text
    assert "Ghi nhận đã tham gia" in tracker_html
    assert "Rút khỏi kế hoạch vẫn giữ hoạt động trong danh sách theo dõi." in tracker_html
    assert "mục Đã lưu" not in tracker_html

    # Clicking "Ghi nhận đã tham gia" transitions interested -> attended directly
    res_att = client.post(
        f"/tracker/{pid_ended}/transition?variant=workspace",
        headers=HX,
        data={"csrf_token": tok, "to_status": "attended"},
    )
    assert res_att.status_code == 200
    assert "Đã tham gia" in res_att.text

    # BUG 07: Leaving plan shows updated flash copy
    res_leave = client.post(
        f"/tracker/{pid_future}/transition?variant=workspace",
        headers=HX,
        data={"csrf_token": tok, "to_status": "interested"},
    )
    assert res_leave.status_code == 200
    assert "Đã rút khỏi kế hoạch. Bạn vẫn theo dõi hoạt động này." in res_leave.text
    assert "mục Đã lưu" not in res_leave.text


def test_bug06_tracker_workspace_sql_count_stays_bounded(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """BUG 06: 30 participations must not trigger O(N) conflict queries on /tracker."""
    ts = now()
    email = f"pr192-bug06-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)

    with session_factory() as db:
        term_id = _ensure_term(db)
        for i in range(30):
            aid = uuid4()
            st = ParticipationStatus.PLANNED.value if i < 18 else ParticipationStatus.ATTENDED.value
            start_at = ts + timedelta(days=1 + i) if i < 18 else ts - timedelta(days=1 + i)
            db.add(
                Activity(
                    id=aid,
                    title=f"SQL perf #{i:02d}",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=start_at,
                    end_at=start_at + timedelta(hours=2),
                    start_has_time=True,
                    confidence_level="high",
                )
            )
            db.flush()
            if i == 0:
                db.add(
                    ActivitySession(
                        id=uuid4(),
                        activity_id=aid,
                        label="Buổi 1",
                        start_at=start_at,
                        end_at=start_at + timedelta(hours=2),
                        start_has_time=True,
                        position=0,
                    )
                )
            db.add(
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid,
                    term_id=term_id,
                    status=st,
                    role="participant",
                )
            )
        db.commit()

    client = login_as(email)
    engine = session_factory.kw["bind"]
    sql_count = 0

    def _count(*_args, **_kwargs) -> None:
        nonlocal sql_count
        sql_count += 1

    event.listen(engine, "before_cursor_execute", _count)
    try:
        sql_count = 0
        assert client.get("/tracker?tab=all").status_code == 200
        all_sql = sql_count

        sql_count = 0
        assert client.get("/tracker?tab=attended").status_code == 200
        attended_sql = sql_count
    finally:
        event.remove(engine, "before_cursor_execute", _count)

    # Previously 155 SQL for 30 items; must stay bounded (<= 25 including auth/middleware/footer).
    assert all_sql <= 25, f"Expected <= 25 SQL on /tracker?tab=all, got {all_sql}"
    assert attended_sql <= 20, f"Expected <= 20 SQL on /tracker?tab=attended, got {attended_sql}"


def test_bug06_adr12_self_conflict_parity_between_list_and_detail(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    monkeypatch,
) -> None:
    """BUG 06 parity: _attach_page_conflicts must match profile_service.check_conflict for
    all_sessions overall Google block (08:00-12:00), per-session block, ±5m vs >5m tolerance,
    disjoint session gap (not busy), single selected session, and real other-activity conflicts."""
    from app.contracts.common import Interval
    from app.contracts.enums import AttendanceRequirement, IntervalKind
    from app.modules.profile import integrations as profile_integrations
    from app.modules.tracker import service as tracker_service

    ts = now()
    base = (ts + timedelta(days=5)).replace(hour=1, minute=0, second=0, microsecond=0)  # 08:00 VN
    email = f"pr192-adr12-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    login_as(email)  # initialize M1 catalog read runtime

    aid_all = uuid4()
    aid_disjoint = uuid4()
    aid_gap = uuid4()
    aid_overlap = uuid4()
    aid_any = uuid4()
    s_any_1, s_any_2 = uuid4(), uuid4()

    with session_factory() as db:
        term_id = _ensure_term(db)
        db.add_all(
            [
                # all_sessions 08:00-12:00 with two adjacent sessions 08:00-10:00 and 10:00-12:00
                Activity(
                    id=aid_all,
                    title="All sessions 08-12",
                    status=ActivityStatus.PUBLISHED.value,
                    attendance_requirement=AttendanceRequirement.ALL_SESSIONS.value,
                    start_at=base,
                    end_at=base + timedelta(hours=4),
                    start_has_time=True,
                    confidence_level="high",
                ),
                # Disjoint sessions 08:00-10:00 & 14:00-16:00 (gap 10:00-14:00 is NOT busy!)
                Activity(
                    id=aid_disjoint,
                    title="Disjoint sessions",
                    status=ActivityStatus.PUBLISHED.value,
                    attendance_requirement=AttendanceRequirement.ALL_SESSIONS.value,
                    start_at=base + timedelta(days=1),
                    end_at=base + timedelta(days=1, hours=8),
                    start_has_time=True,
                    confidence_level="high",
                ),
                # Activity in the disjoint gap 11:00-13:00 (should NOT conflict!)
                Activity(
                    id=aid_gap,
                    title="Gap activity",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=base + timedelta(days=1, hours=3),
                    end_at=base + timedelta(days=1, hours=5),
                    start_has_time=True,
                    confidence_level="high",
                ),
                # Activity overlapping disjoint session 2 (14:30-15:30 -> MUST conflict!)
                Activity(
                    id=aid_overlap,
                    title="Overlap session 2",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=base + timedelta(days=1, hours=6, minutes=30),
                    end_at=base + timedelta(days=1, hours=7, minutes=30),
                    start_has_time=True,
                    confidence_level="high",
                ),
                # any_one_session where user selected only session 2 (10:00-12:00 on day+2)
                Activity(
                    id=aid_any,
                    title="Any one session",
                    status=ActivityStatus.PUBLISHED.value,
                    attendance_requirement=AttendanceRequirement.ANY_ONE_SESSION.value,
                    start_at=base + timedelta(days=2),
                    end_at=base + timedelta(days=2, hours=4),
                    start_has_time=True,
                    confidence_level="high",
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                ActivitySession(
                    id=uuid4(),
                    activity_id=aid_all,
                    label="S1",
                    start_at=base,
                    end_at=base + timedelta(hours=2),
                    start_has_time=True,
                    position=0,
                ),
                ActivitySession(
                    id=uuid4(),
                    activity_id=aid_all,
                    label="S2",
                    start_at=base + timedelta(hours=2),
                    end_at=base + timedelta(hours=4),
                    start_has_time=True,
                    position=1,
                ),
                ActivitySession(
                    id=uuid4(),
                    activity_id=aid_disjoint,
                    label="D1",
                    start_at=base + timedelta(days=1),
                    end_at=base + timedelta(days=1, hours=2),
                    start_has_time=True,
                    position=0,
                ),
                ActivitySession(
                    id=uuid4(),
                    activity_id=aid_disjoint,
                    label="D2",
                    start_at=base + timedelta(days=1, hours=6),
                    end_at=base + timedelta(days=1, hours=8),
                    start_has_time=True,
                    position=1,
                ),
                ActivitySession(
                    id=s_any_1,
                    activity_id=aid_any,
                    label="A1",
                    start_at=base + timedelta(days=2),
                    end_at=base + timedelta(days=2, hours=2),
                    start_has_time=True,
                    position=0,
                ),
                ActivitySession(
                    id=s_any_2,
                    activity_id=aid_any,
                    label="A2",
                    start_at=base + timedelta(days=2, hours=2),
                    end_at=base + timedelta(days=2, hours=4),
                    start_has_time=True,
                    position=1,
                ),
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid_all,
                    term_id=term_id,
                    status=ParticipationStatus.PLANNED.value,
                    role="participant",
                ),
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid_disjoint,
                    term_id=term_id,
                    status=ParticipationStatus.PLANNED.value,
                    role="participant",
                ),
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid_gap,
                    term_id=term_id,
                    status=ParticipationStatus.INTERESTED.value,
                    role="participant",
                ),
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid_overlap,
                    term_id=term_id,
                    status=ParticipationStatus.INTERESTED.value,
                    role="participant",
                ),
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid_any,
                    term_id=term_id,
                    status=ParticipationStatus.PLANNED.value,
                    role="participant",
                    selected_session_ids=[str(s_any_2)],
                ),
            ]
        )
        db.commit()

    def _run_case(
        google_blocks: list[Interval],
    ) -> tuple[dict[UUID, ConflictStatus], dict[UUID, ConflictStatus]]:
        monkeypatch.setattr(profile_integrations, "google_connected", lambda _db, _uid: True)
        monkeypatch.setattr(
            profile_integrations,
            "list_google_busy",
            lambda _db, _uid, s, e: [b for b in google_blocks if b.start < e and b.end > s],
        )
        with session_factory() as db:
            items, acts, _ = tracker_service._list_workspace_data(db, uid, ts)
            batch_items = tracker_service._attach_page_conflicts(db, uid, items, items, acts, ts)
            batch_map = {
                p.activity.id: (p.conflict.status if p.conflict else ConflictStatus.UNKNOWN)
                for p in batch_items
            }
            detail_map = {
                p.activity.id: profile_service.check_conflict(
                    db, uid, acts[p.activity.id], p.selected_session_ids or None
                ).status
                for p in items
            }
        return batch_map, detail_map

    # 1. Google 08:00-12:00 (matches overall all_sessions span) -> NO_CONFLICT in BOTH
    b1, d1 = _run_case(
        [Interval(start=base, end=base + timedelta(hours=4), kind=IntervalKind.GOOGLE)]
    )
    assert b1[aid_all] == d1[aid_all] == ConflictStatus.NO_CONFLICT
    # Disjoint gap activity has NO_CONFLICT; overlap activity has CONFLICT
    assert b1[aid_gap] == d1[aid_gap] == ConflictStatus.NO_CONFLICT
    assert b1[aid_overlap] == d1[aid_overlap] == ConflictStatus.CONFLICT

    # 2. Google 08:00-10:00 (matches S1) -> NO_CONFLICT in BOTH
    b2, d2 = _run_case(
        [Interval(start=base, end=base + timedelta(hours=2), kind=IntervalKind.GOOGLE)]
    )
    assert b2[aid_all] == d2[aid_all] == ConflictStatus.NO_CONFLICT

    # 3. Google 09:00-11:00 (straddles S1 & S2, not self) -> CONFLICT in BOTH
    b3, d3 = _run_case(
        [
            Interval(
                start=base + timedelta(hours=1),
                end=base + timedelta(hours=3),
                kind=IntervalKind.GOOGLE,
            )
        ]
    )
    assert b3[aid_all] == d3[aid_all] == ConflictStatus.CONFLICT

    # 4. Exact ±5 min tolerance (08:05-12:05) -> NO_CONFLICT; >5 min (08:06-12:06) -> CONFLICT
    b4, d4 = _run_case(
        [
            Interval(
                start=base + timedelta(minutes=5),
                end=base + timedelta(hours=4, minutes=5),
                kind=IntervalKind.GOOGLE,
            )
        ]
    )
    assert b4[aid_all] == d4[aid_all] == ConflictStatus.NO_CONFLICT

    b5, d5 = _run_case(
        [
            Interval(
                start=base + timedelta(minutes=6),
                end=base + timedelta(hours=4, minutes=6),
                kind=IntervalKind.GOOGLE,
            )
        ]
    )
    assert b5[aid_all] == d5[aid_all] == ConflictStatus.CONFLICT

    # 5. Selected single session (A2: 10:00-12:00 on day+2) with Google 10:00-12:00 -> NO_CONFLICT
    d2_base = base + timedelta(days=2)
    b6, d6 = _run_case(
        [
            Interval(
                start=d2_base + timedelta(hours=2),
                end=d2_base + timedelta(hours=4),
                kind=IntervalKind.GOOGLE,
            )
        ]
    )
    assert b6[aid_any] == d6[aid_any] == ConflictStatus.NO_CONFLICT


def test_bug06_zero_duration_and_missing_end_conflict_parity(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """Fix 2 (round 2): end_at == start_at (overall & session) and end_at=None fall back to 2h
    in both tracker batch conflict detection and profile.service.check_conflict."""
    from app.modules.tracker import service as tracker_service

    ts = now()
    base = (ts + timedelta(days=4)).replace(hour=1, minute=0, second=0, microsecond=0)  # 08:00 VN
    email = f"pr192-zerodur-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)

    aid_eq_overall = uuid4()
    aid_eq_session = uuid4()
    aid_no_end = uuid4()
    aid_blocker = uuid4()

    with session_factory() as db:
        term_id = _ensure_term(db)
        db.add_all(
            [
                # A1: 08:00-08:00 overall (end_at == start_at -> treated as 08:00-10:00)
                Activity(
                    id=aid_eq_overall,
                    title="Zero-duration overall 08:00-08:00",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=base,
                    end_at=base,
                    start_has_time=True,
                    confidence_level="high",
                ),
                # A2: session with 08:00-08:00 (end_at == start_at -> treated as 08:00-10:00)
                Activity(
                    id=aid_eq_session,
                    title="Zero-duration session 08:00-08:00",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=base,
                    end_at=base,
                    start_has_time=True,
                    confidence_level="high",
                ),
                # A3: missing end_at (08:00, None -> treated as 08:00-10:00)
                Activity(
                    id=aid_no_end,
                    title="Missing end 08:00",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=base,
                    end_at=None,
                    start_has_time=True,
                    confidence_level="high",
                ),
                # B: Planned 09:00-11:00 same day -> overlaps 08:00-10:00!
                Activity(
                    id=aid_blocker,
                    title="Planned blocker 09:00-11:00",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=base + timedelta(hours=1),
                    end_at=base + timedelta(hours=3),
                    start_has_time=True,
                    confidence_level="high",
                ),
            ]
        )
        db.flush()
        db.add(
            ActivitySession(
                id=uuid4(),
                activity_id=aid_eq_session,
                label="Buổi 08-08",
                start_at=base,
                end_at=base,
                start_has_time=True,
                position=0,
            )
        )
        db.add_all(
            [
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid_eq_overall,
                    term_id=term_id,
                    status=ParticipationStatus.INTERESTED.value,
                    role="participant",
                ),
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid_eq_session,
                    term_id=term_id,
                    status=ParticipationStatus.INTERESTED.value,
                    role="participant",
                ),
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid_no_end,
                    term_id=term_id,
                    status=ParticipationStatus.INTERESTED.value,
                    role="participant",
                ),
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid_blocker,
                    term_id=term_id,
                    status=ParticipationStatus.PLANNED.value,
                    role="participant",
                ),
            ]
        )
        db.commit()

    client = login_as(email)
    with session_factory() as db:
        items, acts, _ = tracker_service._list_workspace_data(db, uid, ts)
        batch_items = tracker_service._attach_page_conflicts(db, uid, items, items, acts, ts)
        batch_map = {
            p.activity.id: (p.conflict.status if p.conflict else ConflictStatus.UNKNOWN)
            for p in batch_items
        }
        detail_map = {
            p.activity.id: profile_service.check_conflict(
                db, uid, acts[p.activity.id], p.selected_session_ids or None
            ).status
            for p in items
        }

    for aid in (aid_eq_overall, aid_eq_session, aid_no_end):
        assert batch_map[aid] == detail_map[aid] == ConflictStatus.CONFLICT

    # Collapsed card on /tracker shows "Trùng lịch" badge for the 08:00-08:00 activity
    html = client.get("/tracker").text
    assert "Zero-duration overall 08:00-08:00" in html
    assert "Trùng lịch" in html
