"""M8 pages and partials through FastAPI (SQLite + stubs): render, forms, HTMX, authz, XSS escaping."""

from collections.abc import Iterator

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts.common import CurrentUser
from app.core.deps import csrf_protect, get_db, require_user
from app.main import create_app
from app.models.profile import StudentProfile
from app.modules.profile import service
from tests.m8_support import M8Env, clock, env, make_activity, register, vn  # noqa: F401

HX = {"HX-Request": "true"}


class Users:
    def __init__(self, m8: M8Env) -> None:
        self.alice = CurrentUser(id=m8.user(), email="a@example.com", display_name=None)
        self.bob = CurrentUser(id=m8.user(), email="b@example.com", display_name=None)
        self.current = self.alice


@pytest.fixture
def setup(
    clock,  # noqa: F811
    env: M8Env,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, Users, M8Env]]:
    users = Users(env)
    monkeypatch.setattr(
        "app.modules.tracker.web.calendar_service.is_event_sync_active", lambda *_: False
    )
    # A key is needed: ``with TestClient`` runs the lifespan, which refuses to start without SECRET_KEY.
    app = create_app(Settings(_env_file=None, secret_key="m" * 32))

    def _db() -> Iterator:
        session = env.session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_user] = lambda: users.current
    # Login + CSRF are M1's and tested by M1 (tests/integration/test_auth_flow.py); here they are
    # replaced so the M8 pages run on SQLite without the users table / signed cookie.
    app.dependency_overrides[csrf_protect] = lambda: None
    with TestClient(app) as client:
        yield client, users, env


def test_dashboard_years_follow_each_students_profile(setup, monkeypatch) -> None:
    client, users, _ = setup
    # The M8 fixture only stores profiles and terms.
    monkeypatch.setattr("app.modules.drl.web.score_term_ids", lambda *_: [])
    monkeypatch.setattr("app.modules.drl.web._get_active_regulation", lambda *_: None)
    assert (
        client.post("/profile", data={"cohort": "K24"}, follow_redirects=False).status_code == 303
    )
    assert 'value="2024-2025"' in client.get("/dashboard").text
    selection = {"academic_year": "2024-2025", "semester": "HK2"}
    chosen = client.post("/dashboard/term", data=selection)
    assert chosen.status_code == 200
    assert 'value="2024-2025" selected' in chosen.text
    for number in (3, 1):
        selection["semester"] = f"HK{number}"
        switched = client.post("/dashboard/term", data=selection)
        assert switched.status_code == 200
        assert f'value="HK{number}" selected>Học kỳ {number}</option>' in switched.text
    users.current = users.bob
    assert 'value="2024-2025"' not in client.get("/dashboard").text
    assert client.post("/dashboard/term", data=selection).status_code == 422


def test_profile_page_and_save(setup) -> None:
    client, _, _ = setup
    page = client.get("/profile")
    assert page.status_code == 200
    assert "Hồ sơ của bạn" in page.text and "Lịch học hằng tuần" in page.text
    assert 'class="cq-save-action">Lưu hồ sơ</button>' in page.text
    ok = client.post(
        "/profile",
        data={"faculty_code": "cntt", "cohort": "K2024", "interest_tags": ["volunteer"]},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    bad = client.post("/profile", data={"faculty_code": "khong_co"})
    assert bad.status_code == 422 and "Khoa không có trong danh sách." in bad.text


def test_busy_slot_htmx_flow_and_authz(setup) -> None:
    client, users, _ = setup
    r = client.post(
        "/profile/busy-slots",
        headers=HX,
        data={
            "kind": "weekly",
            "weekday": "5",
            "start_time": "07:00",
            "end_time": "09:00",
            "label": "CTDL",
        },
    )
    assert r.status_code == 200 and r.headers["HX-Trigger"] == "busySlotsChanged"
    assert "CTDL" in r.text
    overnight = client.post(
        "/profile/busy-slots",
        headers=HX,
        data={"kind": "weekly", "weekday": "1", "start_time": "22:00", "end_time": "01:00"},
    )
    assert overnight.status_code == 422 and "nửa đêm" in overnight.text
    slot_id = r.text.split("/profile/busy-slots/")[1].split("/delete")[0]
    users.current = users.bob
    assert client.post(f"/profile/busy-slots/{slot_id}/delete", headers=HX).status_code == 404
    users.current = users.alice
    assert client.post(f"/profile/busy-slots/{slot_id}/delete", headers=HX).status_code == 200


@pytest.mark.parametrize(
    "path",
    ["/profile", "/onboarding?step=1", "/onboarding?step=2", "/onboarding?step=3", "/tracker"],
)
def test_m8_pages_are_wrapped_in_main_container(setup, path: str) -> None:
    client, _, _ = setup
    page = client.get(path)
    assert page.status_code == 200
    assert page.text.count('<main class="container">') == 1  # bug #18: content not flush left
    assert '<link rel="stylesheet" href="/static/css/m8.css?v=' in page.text


def test_m8_stylesheet_is_served_and_the_fallback_layout_is_gone(setup) -> None:
    client, _, _ = setup
    css = client.get("/static/css/m8.css")
    assert css.status_code == 200 and ".cq-conflict" in css.text
    assert "CampusQuest</strong>" not in client.get("/profile").text  # old fallback header


def test_busy_slot_in_the_past_is_422_but_ongoing_and_future_are_saved(setup) -> None:
    client, _, _ = setup  # frozen clock: 2026-11-18 09:00 (Vietnam time)

    def post(start: str, end: str):
        return client.post(
            "/profile/busy-slots",
            headers=HX,
            data={"kind": "one_off", "start_at": start, "end_at": end, "label": "Thi"},
        )

    old = post("2020-01-01T08:00", "2020-01-01T10:00")
    assert (
        old.status_code == 422 and "Chỉ nhập lịch bận chưa diễn ra hoặc đang diễn ra." in old.text
    )
    assert 'value="2020-01-01T08:00"' in old.text
    assert 'value="Thi"' in old.text
    assert old.text.count('class="cq-busy-entry" open') == 1
    assert old.text.index('class="cq-busy-entry" open') > old.text.index("Lịch học hằng tuần")
    yesterday = post("2026-11-17T08:00", "2026-11-17T10:00")
    assert yesterday.status_code == 422
    assert post("2026-11-18T08:00", "2026-11-18T10:00").status_code == 200  # ongoing
    assert post("2026-11-20T08:00", "2026-11-20T10:00").status_code == 200  # future


def test_busy_slot_unknown_kind_is_422_with_the_right_message(setup) -> None:
    client, _, _ = setup
    r = client.post(
        "/profile/busy-slots",
        headers=HX,
        data={"kind": "monthly", "weekday": "1", "start_time": "07:00", "end_time": "09:00"},
    )
    assert r.status_code == 422
    assert "Loại lịch bận không hợp lệ." in r.text
    assert "một lần chưa hợp lệ" not in r.text


def test_onboarding_three_steps(setup) -> None:
    client, users, m8 = setup
    assert "Bước 1" in client.get("/onboarding").text
    r = client.post(
        "/onboarding/1", data={"action": "next", "faculty_code": "cntt"}, follow_redirects=False
    )
    assert r.headers["location"] == "/onboarding?step=2"
    assert "score-form" in client.get("/onboarding?step=2").text
    step3 = client.get("/onboarding?step=3")
    assert "Kết nối Google Calendar" in step3.text and "Lịch bận 7 ngày tới" in step3.text
    with m8.session() as check:
        row = check.get(StudentProfile, users.alice.id)
        assert row is None or not row.onboarding_completed  # not finished before step 3
    done = client.post("/onboarding/3", data={"action": "skip"}, follow_redirects=False)
    assert done.headers["location"] == "/"
    with m8.session() as check:  # finishing step 3 goes through profile.service.complete_onboarding
        assert check.get(StudentProfile, users.alice.id).onboarding_completed is True


def test_timetable_fallback_routes(setup) -> None:
    client, _, _ = setup
    parsed = client.post(
        "/profile/timetable/parse", headers=HX, data={"text": "Thứ 2 07:30-09:30 CTDL"}
    )
    assert parsed.status_code == 200 and "Đã nhận diện 1 buổi học" in parsed.text
    saved = client.post(
        "/profile/timetable/confirm",
        headers=HX,
        data={
            "include": "0",
            "weekday": "0",
            "start_time": "07:30",
            "end_time": "09:30",
            "label": "CTDL",
        },
    )
    assert "Đã lưu 1 buổi học" in saved.text
    assert saved.headers["HX-Retarget"] == "#busy-slots"
    assert "CTDL" in saved.text and "/delete" in saved.text
    nothing = client.post("/profile/timetable/parse", headers=HX, data={"text": "abc"})
    assert nothing.status_code == 422 and "Chưa đọc được lịch" in nothing.text


def test_tracker_empty_state_offers_both_destinations(setup) -> None:
    client, _, _ = setup
    page = client.get("/tracker")
    assert page.status_code == 200
    links = page.text.split('class="cq-tracker-links">', 1)[1].split("</div>", 1)[0]
    assert 'href="/activities"' in links and 'href="/recommendations"' in links
    assert links.count('class="cq-line"') == 2
    assert 'role="button"' not in links


def test_timetable_ai_flag_on_shows_ai_warning(
    setup, fake_llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = setup
    monkeypatch.setenv("FEATURE_TIMETABLE_PARSE", "true")
    monkeypatch.setattr(service, "take_attempt", lambda *args: True)
    page = client.get("/profile")
    assert "gửi cho dịch vụ AI" in page.text and "đang phát triển" not in page.text
    nothing = client.post("/profile/timetable/parse", headers=HX, data={"text": "abc"})
    assert nothing.status_code == 422
    assert "đang phát triển" not in nothing.text and "Không đọc được buổi học nào" in nothing.text


def test_tracker_flow_conflict_partial_and_xss(setup) -> None:
    client, users, _ = setup
    act = register(
        make_activity(
            title="<script>alert(1)</script>",
            start_at=vn(2026, 11, 21, 7, 30),
            start_has_time=True,
            end_at=vn(2026, 11, 21, 11),
        )
    )
    button = client.get(f"/partials/track-button/{act.id}")
    assert "Theo dõi hoạt động" in button.text
    tracked = client.post(f"/tracker/track/{act.id}", headers=HX)
    assert tracked.headers["HX-Trigger"] == "participationChanged" and "Quan tâm" in tracked.text
    page = client.get("/tracker")
    assert page.status_code == 200
    assert "<script>alert(1)</script>" not in page.text and "&lt;script&gt;" in page.text
    assert 'value="planned"' in page.text and "Lên kế hoạch" in page.text
    assert 'name="remove" value="true"' in page.text and "Bỏ theo dõi" in page.text
    assert 'value="registered"' in page.text and "Tôi đã đăng ký" in page.text
    assert "Mở trang đăng ký" not in page.text
    pid = page.text.split('id="p-')[1].split('"')[0]
    planned = client.post(f"/tracker/{pid}/transition", headers=HX, data={"to_status": "planned"})
    assert planned.status_code == 200 and "Đã lên kế hoạch" in planned.text
    early = client.post(f"/tracker/{pid}/transition", headers=HX, data={"to_status": "attended"})
    assert early.status_code == 409 and "sau khi buổi hoạt động bắt đầu" in early.text
    conflict = client.get(f"/partials/conflict/{act.id}")
    assert "Không trùng lịch" in conflict.text
    users.current = users.bob
    assert (
        client.post(
            f"/tracker/{pid}/transition", headers=HX, data={"to_status": "withdrawn"}
        ).status_code
        == 404
    )
    assert "Bạn chưa theo dõi hoạt động nào" in client.get("/tracker").text


def test_tracking_feedback_is_inline_and_only_confirmed_after_post(setup) -> None:
    client, _, _ = setup
    activity = register(make_activity())

    control = client.get(f"/partials/track-button/{activity.id}")
    assert control.status_code == 200
    assert "data-track-feedback" in control.text
    assert 'aria-live="polite"' in control.text
    assert 'hx-disabled-elt="find button"' in control.text
    assert "Đã thêm vào Theo dõi" not in control.text

    first = client.post(f"/tracker/track/{activity.id}", headers=HX)
    again = client.post(f"/tracker/track/{activity.id}", headers=HX)
    assert first.status_code == again.status_code == 200
    assert first.headers["HX-Trigger"] == "participationChanged"
    assert f'id="track-button-{activity.id}"' in first.text
    assert "Đã thêm vào Theo dõi" in first.text
    assert "Đã thêm vào Theo dõi" in again.text
    existing = client.get(f"/partials/track-button/{activity.id}")
    assert "Đang theo dõi" in existing.text
    assert "Đã thêm vào Theo dõi" not in existing.text
    assert 'aria-label="Bỏ theo dõi"' in existing.text


def test_gallery_bookmark_is_reversible_or_shows_an_inline_conflict(setup) -> None:
    client, _, _ = setup
    activity = register(make_activity())
    saved = client.post(f"/tracker/track/{activity.id}?variant=bookmark", headers=HX)
    assert saved.status_code == 200
    assert saved.headers["HX-Trigger"] == "participationChanged"
    assert f'id="bookmark-btn-{activity.id}"' in saved.text
    assert 'aria-label="Bỏ theo dõi"' in saved.text
    assert "Đã thêm vào Theo dõi" in saved.text
    pid = client.get("/tracker").text.split('id="p-')[1].split('"')[0]
    path = f"/tracker/track/{activity.id}?variant=bookmark"
    for _ in range(2):
        removed = client.post(path, headers=HX, data={"remove": "true"})
        assert removed.status_code == 200
        assert 'aria-label="Theo dõi nhanh hoạt động"' in removed.text
        assert "Bạn chưa theo dõi hoạt động nào" in client.get("/tracker").text
        assert "Đang theo dõi" not in client.get(f"/partials/track-button/{activity.id}").text
    assert "Đã thêm vào Theo dõi" in client.post(path, headers=HX).text
    assert f'id="p-{pid}"' in client.get("/tracker").text
    client.post(f"/tracker/{pid}/transition", headers=HX, data={"to_status": "planned"})
    assert client.post(path, headers=HX, data={"remove": "true"}).status_code == 409
    assert "Đã lên kế hoạch" in client.get("/tracker").text
    current = client.post(path, headers=HX)
    assert 'name="expected_status" value="planned"' in current.text
    assert 'href="/tracker' not in current.text
    assert f'hx-get="/tracker/{pid}/panel' in client.get("/tracker").text
    for status in ("planned", "registered"):
        if status == "registered":
            for target in ("planned", "registered"):
                updated = client.post(
                    f"/tracker/{pid}/transition", headers=HX, data={"to_status": target}
                )
                assert updated.status_code == 200
        removed = client.post(path, headers=HX, data={"remove": "true", "expected_status": status})
        assert removed.status_code == 200 and "Đã bỏ theo dõi" in removed.text
        assert "Bạn chưa theo dõi hoạt động nào" in client.get("/tracker").text
        assert "Bỏ theo dõi" in client.post(path, headers=HX).text
        assert f'id="p-{pid}"' in client.get("/tracker").text

    cancelled = register(make_activity(status="cancelled"))
    failed = client.post(f"/tracker/track/{cancelled.id}?variant=bookmark", headers=HX)
    assert failed.status_code == 409
    assert 'role="alert"' in failed.text
    assert "Chỉ theo dõi được hoạt động đã công bố và chưa bị hủy." in failed.text
    assert "<form" not in failed.text
    assert "HX-Trigger" not in failed.headers


def test_follow_refused_for_cancelled_activity_is_an_inline_conflict(setup) -> None:
    client, _, _ = setup
    activity = register(make_activity(status="cancelled"))

    response = client.post(f"/tracker/track/{activity.id}", headers=HX)

    assert response.status_code == 409
    assert f'id="track-button-{activity.id}"' in response.text
    assert "Chỉ theo dõi được hoạt động đã công bố và chưa bị hủy." in response.text
    assert "HX-Trigger" not in response.headers
    assert "data-track-retry" not in response.text


def test_partials_render_error_state_instead_of_failing(setup) -> None:
    client, _, _ = setup
    missing = "00000000-0000-4000-8000-00000000dead"
    r = client.get(f"/partials/conflict/{missing}")
    assert r.status_code == 200 and "Không tải được phần này" in r.text


def test_tracker_direct_registration_and_return_to_saved(setup) -> None:
    client, _, _ = setup
    activity = register(
        make_activity(
            start_at=vn(2026, 11, 28, 9),
            start_has_time=True,
            roles_offered=["participant", "volunteer"],
            registration_url="https://example.org/register",
        )
    )
    client.post(f"/tracker/track/{activity.id}", headers=HX)
    pid = client.get("/tracker").text.split('id="p-')[1].split('"')[0]
    headers = {**HX, "HX-Target": f"tracker-options-{pid}"}
    panel = client.get(f"/tracker/{pid}/panel", headers=headers)
    html = BeautifulSoup(panel.text, "html.parser")
    assert html.select_one('a[href="https://example.org/register"]')
    for target in ("planned", "registered"):
        button = html.select_one(f'button[value="{target}"]')
        assert button is not None and button.find_parent("details") is None
        assert button.find_parent("form").select_one('select[name="role"]')
    assert "Đã lưu" in client.get("/tracker").text

    result = client.post(
        f"/tracker/{pid}/transition?variant=panel",
        headers=headers,
        data={"to_status": "registered", "role": "volunteer"},
    )
    assert result.status_code == 200
    registered = BeautifulSoup(result.text, "html.parser")
    assert registered.select_one('[data-participation-status="registered"]')
    assert (
        registered.select_one('button[value="interested"]').get_text(strip=True)
        == "Rút khỏi kế hoạch"
    )
    assert registered.select_one('input[name="expected_status"][value="registered"]')
    assert not registered.select_one('button[value="missed"]')
    assert "liên hệ ban tổ chức" in result.text

    result = client.post(
        f"/tracker/{pid}/transition?variant=workspace", headers=HX, data={"to_status": "interested"}
    )
    assert result.status_code == 200 and "Bạn vẫn theo dõi hoạt động này." in result.text
    assert f'id="p-{pid}"' in client.get("/tracker?tab=saved").text
    assert 'value="volunteer" selected' in client.get(f"/tracker/{pid}/panel", headers=headers).text
    assert (
        client.post(
            f"/tracker/track/{activity.id}?variant=tracker_list",
            headers=HX,
            data={"remove": "true", "expected_status": "registered"},
        ).status_code
        == 409
    )
    assert f'id="p-{pid}"' in client.get("/tracker").text


def test_tracker_expired_form_does_not_block_self_report(setup) -> None:
    client, _, _ = setup
    act = register(
        make_activity(
            start_at=vn(2026, 11, 28, 9),
            registration_url="https://example.org/register",
            registration_deadline=vn(2026, 10, 20, 9),
        )
    )
    client.post(f"/tracker/track/{act.id}", headers=HX)
    pid = client.get("/tracker").text.split('id="p-')[1].split('"')[0]
    page = client.get(f"/tracker/{pid}/panel")
    assert "Mở trang đăng ký" not in page.text
    assert "Tôi đã đăng ký" in page.text
