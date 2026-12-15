"""Exercise the three student assistant entry points in the real app and PostgreSQL."""

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.activity import FieldChange
from app.contracts.enums import ActivityField, NotificationType, ParticipationStatus
from app.contracts.events import ActivityCancelled, ActivityChanged
from app.contracts.tracker import TransitionRequest
from app.core import timeutil
from app.models.catalog import Activity, ActivitySession
from app.models.notifications import Notification
from app.models.platform import User
from app.models.tracker import Participation
from app.modules.drl import regulation
from app.modules.tracker import handlers
from app.modules.tracker import service as tracker

WEEK = "/assistant/free-this-week"
SCORE = "/assistant/drl-gap"
CHANGES = "/assistant/recent-changes"
HX = {"HX-Request": "true"}
A = "va-a@example.test"
B = "va-b@example.test"


def _at(day: int, hour: int = 9) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=timeutil.LOCAL_TZ)


@pytest.fixture
def va_clock(freeze_now: Callable[..., datetime]) -> datetime:
    return freeze_now("2026-12-07T08:00:00+07:00")


@pytest.fixture
def onboard(
    va_clock: datetime, login_as: Callable[..., TestClient], csrf_for: Callable[[TestClient], str]
) -> Callable[[str], TestClient]:
    def create(email: str) -> TestClient:
        client = login_as(email)
        token = csrf_for(client)
        first = client.post(
            "/onboarding/1",
            data={
                "csrf_token": token,
                "faculty_code": "cntt",
                "preferred_campus_codes": "nvc",
            },
        )
        assert first.status_code == 303
        for step in (2, 3):
            assert client.post(f"/onboarding/{step}", data={"csrf_token": token}).status_code == 303
        return client

    return create


def _uid(db: Session, email: str) -> UUID:
    result = db.scalar(select(User.id).where(User.email == email))
    assert result is not None
    return result


def _activity(db: Session, title: str, start: datetime, **over: object) -> Activity:
    values = {
        "title": title,
        "start_at": start,
        "start_has_time": True,
        "end_at": start + timedelta(hours=1),
        "status": "published",
        "confidence_level": "high",
        "eligibility": {"open_to_all_students": True},
    }
    activity = Activity(**(values | over))
    db.add(activity)
    db.flush()
    return activity


def _busy(client: TestClient, csrf_for: Callable[[TestClient], str], day: int, hour: int) -> None:
    response = client.post(
        "/profile/busy-slots",
        data={
            "csrf_token": csrf_for(client),
            "kind": "one_off",
            "label": "Lịch riêng",
            "start_at": f"2026-12-{day:02}T{hour:02}:00",
            "end_at": f"2026-12-{day:02}T{hour + 1:02}:00",
            "next": "/profile",
        },
    )
    assert response.status_code == 303


def _plan(db: Session, user: UUID, activity: Activity, *sessions: UUID) -> UUID:
    plan = tracker.track(db, user, activity.id)
    return tracker.transition(
        db,
        user,
        plan.id,
        TransitionRequest(
            to_status=ParticipationStatus.PLANNED,
            selected_session_ids=list(sessions),
        ),
    ).id


def test_week_and_home_use_owner_schedule_without_mutation(
    onboard: Callable[[str], TestClient],
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    capture_gateway_payloads: list,
) -> None:
    a, b = onboard(A), onboard(B)
    no_schedule = a.get(WEEK)
    assert no_schedule.status_code == 200 and "Chưa đủ dữ liệu" in no_schedule.text
    assert 'href="/profile#busy-slots"' in no_schedule.text
    _busy(a, csrf_for, 8, 9)
    _busy(b, csrf_for, 8, 14)

    with session_factory.begin() as db:
        morning = _activity(db, "<script>Buổi sáng</script>", _at(8))
        afternoon = _activity(db, "Buổi chiều phù hợp", _at(8, 14))
        _activity(db, "Tuần sau không thuộc cửa sổ", _at(14))
        _activity(db, "Chưa rõ giờ bí mật", _at(9, 0), start_has_time=False)
        _activity(db, "Đã hết hạn", _at(10), registration_deadline=timeutil.now())
        _activity(
            db, "Không rõ điều kiện", _at(10, 13), eligibility={"other_conditions": "Xác nhận"}
        )
        _activity(db, "Đã hủy", _at(11), status="cancelled")
        _activity(db, "Đang hoãn", _at(12), schedule_postponed=True)
        _activity(db, "Khung giờ đã qua", _at(7, 7))
        morning_id, afternoon_id = morning.id, afternoon.id

    answer_a = a.get(WEEK)
    answer_b = b.get(WEEK, headers=HX)
    assert answer_a.status_code == answer_b.status_code == 200
    assert "<html" in answer_a.text and "<html" not in answer_b.text
    assert answer_b.headers["cache-control"] == "private, no-store"
    assert "HX-Request" in answer_b.headers["vary"]
    assert "07/12/2026" in answer_a.text and "13/12/2026" in answer_a.text
    assert f"/activities/{afternoon_id}" in answer_a.text
    assert f"/activities/{morning_id}" not in answer_a.text
    assert "Buổi chiều phù hợp" in a.get("/").text
    assert f"/activities/{morning_id}" in answer_b.text
    assert f"/activities/{afternoon_id}" not in answer_b.text
    assert "<script>Buổi sáng</script>" not in answer_b.text
    assert "&lt;script&gt;Buổi sáng&lt;/script&gt;" in answer_b.text
    for rejected in (
        "Tuần sau",
        "Chưa rõ giờ bí mật",
        "Đã hết hạn",
        "Không rõ điều kiện",
        "Đã hủy",
        "Đang hoãn",
        "Khung giờ đã qua",
    ):
        assert rejected not in answer_a.text

    _busy(a, csrf_for, 8, 14)
    assert "Chưa tìm thấy hoạt động phù hợp" in a.get(WEEK).text
    assert f"/activities/{morning_id}" in b.get(WEEK).text
    with session_factory() as db:
        assert db.scalar(select(Participation.id)) is None
    assert not capture_gateway_payloads


def test_week_sunday_boundary_sessions_and_limit(
    onboard: Callable[[str], TestClient],
    csrf_for: Callable[[TestClient], str],
    freeze_now: Callable[..., datetime],
    session_factory: sessionmaker[Session],
) -> None:
    student = onboard(A)
    _busy(student, csrf_for, 13, 9)
    freeze_now("2026-12-12T17:30:00+00:00")  # Sunday 00:30 in Vietnam
    with session_factory.begin() as db:
        multiple = _activity(
            db,
            "Chọn buổi trong tuần",
            _at(13),
            attendance_requirement="any_one_session",
            end_at=_at(14, 12),
        )
        for index, (label, start) in enumerate(
            (
                ("Buổi trùng lịch", _at(13)),
                ("Buổi hợp lịch Chủ nhật", _at(13, 16)),
                ("Buổi tuần sau", _at(14)),
            )
        ):
            db.add(
                ActivitySession(
                    activity_id=multiple.id,
                    label=label,
                    start_at=start,
                    start_has_time=True,
                    end_at=start + timedelta(hours=1),
                    position=index,
                )
            )
        _activity(db, "Sát nửa đêm tuần sau", _at(14, 0))
    answer = student.get(WEEK, headers=HX)
    assert "13/12/2026" in answer.text
    assert "Buổi hợp lịch Chủ nhật" in answer.text
    assert "Buổi tuần sau" not in answer.text and "Sát nửa đêm tuần sau" not in answer.text
    with session_factory.begin() as db:
        for n in range(5):
            _activity(db, f"Lựa chọn {n}", _at(13, 11 + n))
    assert (
        len(BeautifulSoup(student.get(WEEK).text, "html.parser").select(".cq-assistant-suggestion"))
        == 2
    )


@pytest.mark.parametrize("path", [WEEK, SCORE, CHANGES])
def test_quick_answers_require_login_and_onboarding(
    path: str, make_client: Callable[..., TestClient], login_as: Callable[..., TestClient]
) -> None:
    guest = make_client().get(path)
    assert guest.status_code in (302, 303, 307)
    assert guest.headers["location"].startswith("/login")
    newcomer = login_as(A)
    assert newcomer.get(path).headers["location"] == "/onboarding"
    assert newcomer.get(path, headers=HX).headers["HX-Redirect"] == "/onboarding"


def test_quick_score_missing_regulation_target_and_account_isolation(
    onboard: Callable[[str], TestClient],
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
) -> None:
    a, b = onboard(A), onboard(B)
    assert "Chưa có dữ liệu điểm" in a.get(SCORE).text
    test_file = Path(__file__).parents[2] / "data/regulation/TEST_fixture.yaml"
    with session_factory() as db:
        regulation.load_regulation_file(db, test_file, activate=True, approved_by="")
    dashboard = BeautifulSoup(a.get("/dashboard").text, "html.parser")
    term_id = dashboard.select_one('input[name="term_id"]')["value"]
    assert (
        a.post(
            "/scores",
            data={
                "csrf_token": csrf_for(a),
                "term_id": term_id,
                "category_code": "C1",
                "points": "12.5",
            },
        ).status_code
        == 200
    )
    assert (
        a.post(
            "/target",
            data={
                "csrf_token": csrf_for(a),
                "term_id": term_id,
                "target_total": "10",
            },
        ).status_code
        == 200
    )
    answer_a, answer_b = a.get(SCORE, headers=HX), b.get(SCORE, headers=HX)
    assert "Đã xác nhận" in answer_a.text and "đã đạt mục tiêu theo điểm hiện có" in answer_a.text
    assert "12,5" in answer_a.text and "12,5" not in answer_b.text
    assert "Bạn còn thiếu" in answer_b.text
    unknown = a.get("/assistant/%3CsCrIpT%3E")
    assert unknown.status_code == 404 and "<sCrIpT>" not in unknown.text
    assert "Câu hỏi không có sẵn" in unknown.text


def _notification(
    uid: UUID,
    activity_id: UUID | None,
    title: str,
    delivered: datetime | None,
    *,
    kind: NotificationType = NotificationType.ACTIVITY_CHANGED,
    **over: object,
) -> Notification:
    fields = {
        "user_id": uid,
        "activity_id": activity_id,
        "type": kind.value,
        "title_vi": title,
        "message_vi": title,
        "due_at": timeutil.now() - timedelta(days=20),
        "delivered_at": delivered,
        "dedupe_key": str(uuid4()),
        "payload": {"field": "start"},
    }
    return Notification(**(fields | over))


def test_quick_changes_use_delivery_window_and_do_not_read_messages(
    onboard: Callable[[str], TestClient],
    session_factory: sessionmaker[Session],
) -> None:
    a, b = onboard(A), onboard(B)
    now = timeutil.now()
    assert "Chưa có thay đổi" in a.get(CHANGES).text
    with session_factory.begin() as db:
        aid, bid = _uid(db, A), _uid(db, B)
        rows = [_activity(db, f"Hoạt động {n}", _at(9)) for n in range(7)]
        for activity in rows[:6]:
            _plan(db, aid, activity)
        for index in range(4):
            db.add(
                _notification(
                    aid, rows[index].id, f"Thay đổi {index}", now - timedelta(hours=index)
                )
            )
        db.add(
            _notification(
                aid,
                rows[0].id,
                "<script>Bản mới đã đọc</script>",
                now + timedelta(0),
                id=UUID(int=(1 << 128) - 1),
                read_at=now,
            )
        )
        db.add_all(
            [
                _notification(
                    aid, rows[4].id, "Cũ hơn phạm vi", now - timedelta(days=7, seconds=1)
                ),
                _notification(aid, rows[5].id, "Chưa giao", None),
                _notification(aid, rows[5].id, "Ở tương lai", now + timedelta(seconds=1)),
                _notification(aid, rows[5].id, "Đã thu hồi", now, cancelled=True),
                _notification(aid, rows[6].id, "Chưa theo dõi", now),
                _notification(bid, rows[0].id, "Của người khác", now),
            ]
        )
        for n in range(40):
            db.add(_notification(aid, None, f"Nhắc {n}", now, kind=NotificationType.TIME_UNKNOWN))

    response = a.get(CHANGES, headers=HX)
    assert response.status_code == 200
    assert "&lt;script&gt;Bản mới đã đọc&lt;/script&gt;" in response.text
    assert all(marker in response.text for marker in ("Thay đổi 1", "Thay đổi 2"))
    assert all(
        marker not in response.text
        for marker in (
            "Thay đổi 0",
            "Thay đổi 3",
            "Cũ hơn phạm vi",
            "Chưa giao",
            "Ở tương lai",
            "Đã thu hồi",
            "Chưa theo dõi",
            "Của người khác",
            "Nhắc 0",
        )
    )
    assert "Thay đổi 1" not in b.get(CHANGES).text
    with session_factory() as db:
        assert (
            db.scalar(select(Notification.read_at).where(Notification.title_vi == "Thay đổi 1"))
            is None
        )


def test_changes_highlight_dates_without_replaying_the_notification(
    onboard: Callable[[str], TestClient],
    session_factory: sessionmaker[Session],
) -> None:
    student = onboard(A)
    with session_factory.begin() as db:
        owner = _uid(db, A)
        activity = _activity(db, "Thử thách sống khỏe", _at(10))
        _plan(db, owner, activity)
        activity_id = activity.id
        changes = [
            {"field": "title", "old": "Tên cũ", "new": activity.title},
            {"field": "summary", "old": "Mô tả rất dài " * 60, "new": "Nội dung mới"},
            {"field": "roles_offered", "old": ["competitor"], "new": ["participant"]},
            {"field": "required_evidence", "old": None, "new": "https://example.test/proof"},
            {"field": "end", "old": "2026-12-30T16:59:00Z", "new": "2026-12-31T16:59:00Z"},
            {
                "field": "start",
                "old": None,
                "new": {
                    "start_at": "2026-12-09T17:00:00Z",
                    "start_has_time": False,
                },
            },
            {"field": "registration_deadline", "old": "2026-12-08T08:00:00", "new": None},
        ]
        db.add(
            _notification(
                owner,
                activity_id,
                f"Hoạt động đã thay đổi: {activity.title}",
                timeutil.now(),
                payload={"changes": changes},
                message_vi="Bản đầy đủ " * 50,
            )
        )
    for headers in ({}, HX):
        result = student.get(CHANGES, headers=headers)
        assert result.status_code == 200
        card = BeautifulSoup(result.text, "html.parser").select_one(".cq-assistant-answer-list li")
        assert card.h4.text == "Thử thách sống khỏe"
        assert card.find("s").text == "30/12/2026 · 23:59"
        assert [value.text for value in card.select("p strong")] == [
            "10/12/2026",
            "31/12/2026 · 23:59",
        ]
        assert all("08:00" not in line.text for line in card.select("p"))
        assert "hạn đăng ký" in card.text and "minh chứng" in card.text
        assert card.a["href"] == f"/tracker/review/{activity_id}"
        for raw in ("Bản đầy đủ", "Mô tả", "participant", "Tên cũ", "example.test"):
            assert raw not in str(card)


def test_review_rechecks_and_rejects_stale_or_foreign_confirmation(
    onboard: Callable[[str], TestClient],
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
) -> None:
    a, b = onboard(A), onboard(B)
    _busy(a, csrf_for, 9, 9)
    with session_factory.begin() as db:
        aid, bid = _uid(db, A), _uid(db, B)
        activity = _activity(
            db,
            "Workshop hai buổi",
            _at(9),
            attendance_requirement="any_one_session",
            end_at=_at(10, 17),
        )
        slots = [
            ActivitySession(
                activity_id=activity.id,
                label="Buổi gốc",
                start_at=_at(9),
                start_has_time=True,
                end_at=_at(9, 10),
                position=0,
            ),
            ActivitySession(
                activity_id=activity.id,
                label="Buổi thay thế",
                start_at=_at(10, 14),
                start_has_time=True,
                end_at=_at(10, 15),
                position=1,
            ),
        ]
        db.add_all(slots)
        db.flush()
        activity_id, old_id, new_id = activity.id, slots[0].id, slots[1].id
        pid = _plan(db, aid, activity, old_id)
        _plan(db, bid, activity, old_id)
        handlers.handle_activity_changed(
            db,
            ActivityChanged(
                activity_id=activity_id,
                revision_id=uuid4(),
                changed_fields=[ActivityField.SESSIONS],
                changes=[FieldChange(field=ActivityField.SESSIONS, old="08:00", new="09:00")],
                significant=True,
                drl_relevant=False,
                summary_vi="Buổi gốc đã đổi giờ",
                actor_user_id=None,
            ),
        )
    path = f"/tracker/review/{activity_id}"
    assert path in a.get("/notifications").text and path in a.get(CHANGES).text
    first = a.get(path)
    assert "Lịch mới cần xem lại" in first.text and "Buổi thay thế" in first.text
    assert "Chưa phát hiện trùng lịch" in b.get(path).text
    soup = BeautifulSoup(first.text, "html.parser")
    data = {"session_id": str(new_id), "version": soup.select_one('input[name="version"]')["value"]}
    assert a.post(path, data=data).status_code == 422
    data["csrf_token"] = csrf_for(a)
    with session_factory.begin() as db:
        db.get(ActivitySession, new_id).start_at = _at(10, 13)
    stale = a.post(path, data=data)
    assert stale.status_code == 409 and "đã thay đổi" in stale.text
    fresh = BeautifulSoup(stale.text, "html.parser").select_one('input[name="version"]')["value"]
    data["version"] = fresh
    assert b.post(path, data=data | {"csrf_token": csrf_for(b)}).status_code == 409
    assert a.post(path, data=data | {"session_id": str(uuid4())}).status_code == 409
    assert a.post(path, data=data).status_code == 303
    assert a.post(path, data=data).status_code == 409
    with session_factory() as db:
        participation = db.get(Participation, pid)
        assert participation.selected_session_ids == [new_id]
        assert participation.status == ParticipationStatus.PLANNED
        reminders = db.scalars(
            select(Notification).where(
                Notification.user_id == aid,
                Notification.activity_id == activity_id,
                Notification.type == NotificationType.REMINDER_START,
                Notification.cancelled.is_(False),
            )
        ).all()
        assert reminders and {item.payload["session_id"] for item in reminders} == {str(new_id)}
    with session_factory.begin() as db:
        changed = db.get(Activity, activity_id)
        changed.schedule_postponed = True
    assert "Chưa có lịch mới" in a.get(path).text
    assert "Tạm hoãn, chưa có lịch mới" in a.get(CHANGES, headers=HX).text
    with session_factory.begin() as db:
        changed = db.get(Activity, activity_id)
        changed.status = "cancelled"
        changed.schedule_postponed = False
        db.flush()
        handlers.handle_activity_cancelled(
            db,
            ActivityCancelled(
                activity_id=activity_id,
                revision_id=uuid4(),
                actor_user_id=None,
            ),
        )
    assert "Hoạt động đã hủy" in a.get(path).text
    assert "Đã hủy" in a.get(CHANGES, headers=HX).text
    assert "Xác nhận đổi buổi" not in a.get(path).text
    assert path in a.get("/notifications").text
    with session_factory.begin() as db:
        db.get(Participation, pid).status = "withdrawn"
    assert a.get(path).status_code == 404


def test_changes_includes_exact_delivery_boundary_but_not_cancelled_or_out_of_window(
    onboard: Callable[[str], TestClient],
    session_factory: sessionmaker[Session],
) -> None:
    student = onboard(A)
    now = timeutil.now()
    with session_factory.begin() as db:
        owner = _uid(db, A)
        plans = [_activity(db, f"Kế hoạch {index}", _at(10)) for index in range(4)]
        for plan in plans:
            _plan(db, owner, plan)
        db.add_all(
            [
                _notification(owner, plans[0].id, "Đúng mốc bảy ngày", now - timedelta(days=7)),
                _notification(
                    owner,
                    plans[1].id,
                    "Ngoài mốc bảy ngày",
                    now - timedelta(days=7, microseconds=1),
                ),
                _notification(owner, plans[2].id, "Đã bị loại", now, cancelled=True),
                _notification(
                    owner, plans[3].id, "Giao sau thời điểm xem", now + timedelta(microseconds=1)
                ),
            ]
        )

    response = student.get(CHANGES)
    assert "Đúng mốc bảy ngày" in response.text
    assert all(
        title not in response.text
        for title in (
            "Ngoài mốc bảy ngày",
            "Đã bị loại",
            "Giao sau thời điểm xem",
        )
    )


@pytest.mark.parametrize("attendance", ["all_sessions", "specific_sessions", "unknown"])
def test_review_does_not_offer_single_slot_when_attendance_is_not_select_any(
    attendance: str,
    onboard: Callable[[str], TestClient],
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
) -> None:
    student = onboard(A)
    other = onboard(B)
    _busy(student, csrf_for, 9, 9)
    with session_factory.begin() as db:
        owner = _uid(db, A)
        activity = _activity(
            db,
            "Nhiều buổi có ràng buộc",
            _at(9),
            attendance_requirement=attendance,
            end_at=_at(10, 15),
        )
        for index, start in enumerate([_at(9), _at(10, 14)]):
            db.add(
                ActivitySession(
                    activity_id=activity.id,
                    label=f"Buổi {index}",
                    start_at=start,
                    start_has_time=True,
                    end_at=start + timedelta(hours=1),
                    position=index,
                )
            )
        db.flush()
        selected = db.scalar(
            select(ActivitySession.id).where(
                ActivitySession.activity_id == activity.id,
                ActivitySession.position == 0,
            )
        )
        _plan(db, owner, activity, selected)
        path = f"/tracker/review/{activity.id}"
    result = student.get(path)
    assert result.status_code == 200
    assert "Lịch mới cần xem lại" in result.text
    assert "Xác nhận đổi buổi" not in result.text
    assert other.get(path).status_code == 404


def test_quick_week_with_fresh_then_expired_google_snapshot(
    onboard: Callable[[str], TestClient],
    csrf_for: Callable[[TestClient], str],
    freeze_now: Callable[..., datetime],
    session_factory: sessionmaker[Session],
) -> None:
    student = onboard(A)
    with session_factory.begin() as db:
        _activity(db, "Hoạt động kiểm tra lịch Google", _at(10, 14))
    initial = student.get(WEEK)
    assert "Chưa đủ dữ liệu" in initial.text
    result = student.post(
        "/calendar/connect",
        data={
            "csrf_token": csrf_for(student),
            "next": WEEK,
        },
    )
    assert result.status_code == 303
    # The configured fake provider returns an internal OAuth callback.
    callback = result.headers["location"]
    assert callback.startswith("/calendar/oauth/callback?")
    assert student.get(callback).status_code == 303
    fresh = student.get(WEEK)
    assert "lịch Google giả lập" in fresh.text
    assert "Hoạt động kiểm tra lịch Google" in fresh.text
    freeze_now("2026-12-09T08:00:00+07:00")
    stale = student.get(WEEK)
    assert "Chưa đủ dữ liệu" in stale.text
    assert "Hoạt động kiểm tra lịch Google" not in stale.text


def test_today_prioritizes_unread_schedule_changes_for_the_owner(
    onboard: Callable[[str], TestClient],
    session_factory: sessionmaker[Session],
) -> None:
    a, b = onboard(A), onboard(B)
    now = timeutil.now()
    with session_factory.begin() as db:
        activity = _activity(db, "Workshop vừa đổi giờ", _at(9))
        aid = _uid(db, A)
        _plan(db, aid, activity)
        notice = _notification(aid, activity.id, "Workshop có lịch mới", now)
        db.add(notice)
        db.flush()
        activity_id, notice_id = activity.id, notice.id

    panel = BeautifulSoup(a.get("/").text, "html.parser").select_one("#assistant-result")
    assert panel is not None and "Kế hoạch có thay đổi" in panel.text
    assert panel.select_one(f'a[href="/tracker/review/{activity_id}"]') is not None
    assert panel.select_one('a[href="/assistant/recent-changes"]') is not None
    assert "Kế hoạch có thay đổi" not in b.get("/").text
    today = a.get("/assistant/today", headers=HX)
    assert today.status_code == 200 and "<html" not in today.text
    with session_factory.begin() as db:
        notice = db.get(Notification, notice_id)
        assert notice.read_at is None
        notice.read_at = now
    assert "Kế hoạch có thay đổi" not in a.get("/assistant/today", headers=HX).text


def test_assistant_followups_refine_and_restore_the_active_filters(
    onboard: Callable[[str], TestClient],
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
) -> None:
    a = onboard(A)
    _busy(a, csrf_for, 12, 15)
    with session_factory.begin() as db:
        _activity(db, "Workshop thứ Ba", _at(8, 13))
        _activity(db, "Workshop thứ Bảy", _at(12, 0))
        _activity(db, "Workshop tuần sau", _at(14))
    base = a.get(WEEK, headers=HX)
    assert "Workshop thứ Ba" in base.text and "Workshop thứ Bảy" in base.text
    follow = BeautifulSoup(base.text, "html.parser").find("a", string="Chỉ xem cuối tuần")["href"]
    weekend = a.get(follow, headers=HX)
    assert "Workshop thứ Bảy" in weekend.text and "Workshop thứ Ba" not in weekend.text
    assert "Workshop tuần sau" not in weekend.text
    assert "Cuối tuần" in weekend.text and "12/12/2026" in weekend.text
    drl = BeautifulSoup(weekend.text, "html.parser").find("a", string="Ưu tiên ĐRL")["href"]
    prioritized = a.get(drl)
    assert prioritized.status_code == 200 and "<html" in prioritized.text
    assert "Workshop thứ Bảy" in prioritized.text and "Workshop thứ Ba" not in prioritized.text
    assert "Chưa xác định được ĐRL hữu ích" in prioritized.text
    assert "Ưu tiên ĐRL" in prioritized.text
    reset = BeautifulSoup(prioritized.text, "html.parser").find("a", string="Bỏ ưu tiên ĐRL")[
        "href"
    ]
    assert "window=weekend" in reset
    assert "Workshop thứ Bảy" in a.get(reset).text
    assert a.get(f"{WEEK}?window=bad", headers=HX).status_code == 422


def test_week_distinguishes_uncertain_options_from_verified_matches(
    onboard: Callable[[str], TestClient],
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
) -> None:
    student = onboard(A)
    _busy(student, csrf_for, 12, 15)
    with session_factory.begin() as db:
        _activity(db, "Cuộc thi dài ngày", _at(2, 0), start_has_time=False, end_at=_at(15, 0))
        _activity(db, "Kết thúc trước cuối tuần", _at(2, 0), start_has_time=False, end_at=_at(10))
        _activity(db, "Chỉ ghi ngày", _at(13, 0), start_has_time=False, end_at=None)
        _activity(db, "Workshop chi hội", _at(12), eligibility={"other_conditions": "Hội viên"})
        _activity(db, "Trùng giờ học", _at(12, 15), eligibility={"other_conditions": "Hội viên"})
        _activity(
            db,
            "Sai khoa",
            _at(12, 0),
            start_has_time=False,
            eligibility={"faculty_codes": ["other"]},
        )
        _activity(db, "Quá hạn", _at(12), registration_deadline=_at(6))
        _activity(db, "Đã hủy", _at(13), status="cancelled")
    response = student.get(f"{WEEK}?window=weekend&drl=true", headers=HX)
    assert response.status_code == 200
    text = response.text
    assert "Chưa rõ giờ" in text and "Cần kiểm tra điều kiện tham gia" in text
    cards = BeautifulSoup(text, "html.parser").select(".cq-assistant-suggestion h4")
    assert len(cards) == 2 and cards[0].text == "Workshop chi hội"
    assert cards[1].text in {"Cuộc thi dài ngày", "Chỉ ghi ngày"}
    assert "Chưa phát hiện trùng lịch" not in text and "00:00" not in text
    for excluded in ("Kết thúc trước cuối tuần", "Sai khoa", "Quá hạn", "Đã hủy", "Trùng giờ học"):
        assert excluded not in text
    today = student.get("/assistant/today", headers=HX).text
    assert "Workshop chi hội" not in today and "Cuộc thi dài ngày" not in today
    with session_factory.begin() as db:
        _activity(db, "Buổi hợp lịch", _at(12, 10))
    matched = student.get(f"{WEEK}?window=weekend&drl=true", headers=HX).text
    assert "Buổi hợp lịch" in matched and "Chưa phát hiện trùng lịch" in matched
    assert "Workshop chi hội" not in matched and "Cuộc thi dài ngày" not in matched


def test_home_registered_ongoing_plan_until_end(
    onboard: Callable[[str], TestClient],
    freeze_now: Callable[..., datetime],
    session_factory: sessionmaker[Session],
) -> None:
    student = onboard(A)
    with session_factory.begin() as db:
        activity = _activity(
            db, "Kế hoạch dài ngày", _at(8, 0), start_has_time=False, end_at=_at(12)
        )
        user = _uid(db, A)
        pid = _plan(db, user, activity)
        tracker.transition(
            db, user, pid, TransitionRequest(to_status=ParticipationStatus.REGISTERED)
        )
    freeze_now("2026-12-10T08:00:00+07:00")
    card = BeautifulSoup(student.get("/").text, "html.parser").select_one(".cq-discovery-upcoming")
    assert (
        "Đang diễn ra" in card.text
        and "Đã đăng ký" in card.text
        and "Kế hoạch dài ngày" in card.text
    )
    freeze_now("2026-12-12T09:00:00+07:00")
    assert "Bạn chưa có kế hoạch sắp tới" in student.get("/").text
