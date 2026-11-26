"""E2E: the MVP demo script of spec §6.8.1, steps 1-8, through the real app with fakes.

Owner: M3 | Layer: test
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §9 ("E2E tests/e2e/test_mvp_script.py:
spec §6.8.1 steps 1-8 with fakes; run manually on the demo laptop with real services before
milestones"), §11 (green on main from Day 7).

Runs on a throwaway PostgreSQL database with the real create_app(), real /register and the real
CSRF check (fixtures from tests/integration/conftest.py). Nothing calls Gemini or Google.

State on 25/11/2026 (M1 T1.4 part 2): create_app() wires auth, /dev, profile, tracker and the
drl router (M5), and binds the catalog reads, source IO and mutations. So:
- step 1 (register, onboarding, manual weekly slot) runs for real;
- step 1, ĐRL part (26/11, M3): two category scores and the target 80 through /scores, /target and
  /dashboard (M5), on M4's synthetic TEST regulation;
- every other part has a "route is wired" check marked strict xfail that names the OWNER who has
  not delivered the router yet (app/main.py includes a router as soon as its owner delivers one).
  When a route lands, its check XPASSes and fails the run: replace it with the real step
  (the docstring of each check says what the step must do).
"""

import re
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import ActivityTag
from app.models.platform import User
from app.modules.drl import regulation as regulation_service
from app.modules.drl import service as drl_service
from app.modules.profile import service as profile_service

PASSWORD = "e2e-correct-horse-battery"
TEST_REGULATION = Path(__file__).resolve().parents[2] / "data/regulation/TEST_fixture.yaml"
TERM_INPUT_RE = re.compile(r'name="term_id" value="([0-9a-f-]{36})"')


def waiting(owner: str, what: str) -> str:
    """Reason of a pending check: the owner has not delivered the router, main.py is ready."""
    return f"waiting for {owner} to deliver the router: {what}"


def register(client: TestClient, csrf_for: Callable[[TestClient], str], email: str) -> None:
    """Spec step 1: create an account through the real /register form (logs the user in)."""
    response = client.post(
        "/register",
        data={
            "csrf_token": csrf_for(client),
            "email": email,
            "display_name": "Sinh viên E2E",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 303, f"register failed: {response.status_code}"


def user_id(session_factory: sessionmaker[Session], email: str) -> UUID:
    with session_factory() as db:
        found = db.scalar(select(User.id).where(User.email == email))
    assert found is not None
    return found


@pytest.fixture
def student(
    make_client: Callable[..., TestClient], csrf_for: Callable[[TestClient], str]
) -> TestClient:
    """A newly registered, logged-in student (spec step 1, first part)."""
    client = make_client()
    register(client, csrf_for, "sv.e2e@example.com")
    return client


# --- step 1: register, onboard, manual weekly slot ----------------------------------------------


def test_step1_register_onboard_and_add_a_manual_weekly_slot(
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
) -> None:
    token = csrf_for(student)

    # Onboarding step 1: faculty, campus, interests.
    response = student.post(
        "/onboarding/1",
        data={
            "csrf_token": token,
            "faculty_code": "cntt",
            "preferred_campus_codes": ["nvc"],
            "interest_tags": ["career", "volunteer"],
        },
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/onboarding?step=2"
    # Step 2 (ĐRL scores, M5 partial) and step 3 (schedule, Google connect) are passed here;
    # their content is covered by the pending checks below.
    response = student.post("/onboarding/2", data={"csrf_token": token})
    assert response.headers["location"] == "/onboarding?step=3"
    response = student.post("/onboarding/3", data={"csrf_token": token})
    assert response.status_code == 303 and response.headers["location"] == "/"

    # One manual weekly busy slot.
    response = student.post(
        "/profile/busy-slots",
        data={
            "csrf_token": token,
            "kind": "weekly",
            "weekday": "2",
            "start_time": "07:30",
            "end_time": "11:30",
            "label": "Lớp CTDL",
            "next": "/profile",
        },
    )
    assert response.status_code == 303

    page = student.get("/profile")
    assert page.status_code == 200
    assert "Lớp CTDL" in page.text

    uid = user_id(session_factory, "sv.e2e@example.com")
    with session_factory() as db:
        profile = profile_service.get_profile(db, uid)
        term = profile_service.resolve_term(db, uid)
        slots = profile_service.list_busy_slots(db, uid, term.id)
    assert profile.onboarding_completed
    assert profile.faculty_code == "cntt"
    assert profile.preferred_campus_codes == ["nvc"]
    assert set(profile.interest_tags) == {ActivityTag.CAREER, ActivityTag.VOLUNTEER}
    assert [(s.label, s.weekday) for s in slots] == [("Lớp CTDL", 2)]


@pytest.mark.xfail(
    reason=(
        "bug bash #13: /register redirects to / and there is no home page yet (M7), so a new "
        "user lands on a 404; suggested fix (M1): send new users to /onboarding"
    ),
    strict=True,
    raises=AssertionError,
)
def test_step1_page_after_register_opens(
    make_client: Callable[..., TestClient], csrf_for: Callable[[TestClient], str]
) -> None:
    """The first page a new student sees after /register must open (reports/bugbash #13)."""
    client = make_client()
    response = client.post(
        "/register",
        data={
            "csrf_token": csrf_for(client),
            "email": "sv.landing@example.com",
            "display_name": "Sinh viên mới",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 303
    landing = client.get(response.headers["location"])
    assert landing.status_code == 200, (
        f"after register the student is sent to {response.headers['location']}, "
        f"which answers {landing.status_code}"
    )


@pytest.fixture
def active_test_regulation(session_factory: sessionmaker[Session]) -> None:
    """Activate M4's synthetic regulation (5 categories of max 20); the real one waits for review.

    `load_regulation_file` commits itself. The TEST file may be activated outside APP_ENV=demo.
    """
    with session_factory() as db:
        regulation_service.load_regulation_file(db, TEST_REGULATION, activate=True, approved_by="")


def dashboard_term_id(client: TestClient) -> str:
    """Open /dashboard and return the term id its score and target forms post (hidden input)."""
    page = client.get("/dashboard")
    assert page.status_code == 200
    assert "Bảng điểm Rèn luyện" in page.text
    found = set(TERM_INPUT_RE.findall(page.text))
    assert len(found) == 1, f"expected one term in the dashboard forms, got {found}"
    return found.pop()


def test_step1_drl_scores_and_target(
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    active_test_regulation: None,
) -> None:
    """Spec step 1, ĐRL part: enter scores for two categories, set the target 80, see the dashboard."""
    token = csrf_for(student)
    uid = user_id(session_factory, "sv.e2e@example.com")
    term_id = dashboard_term_id(student)  # what the student's browser would post

    for category, points in (("C1", "15"), ("C2", "12.5")):
        response = student.post(
            "/scores",
            data={
                "csrf_token": token,
                "term_id": term_id,
                "category_code": category,
                "points": points,
                "source_type": "self_reported",
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers.get("HX-Trigger") == "scoresSaved"

    # The default target is already 80, so first save another value to see the form really saves.
    for target in ("85", "80"):
        response = student.post(
            "/target", data={"csrf_token": token, "term_id": term_id, "target_total": target}
        )
        assert response.status_code == 200, response.text
        assert response.headers.get("HX-Trigger") == "targetSaved"
        with session_factory() as db:
            saved = drl_service.get_score_summary(db, uid, UUID(term_id)).target_total
        assert saved == float(target)

    with session_factory() as db:
        summary = drl_service.get_score_summary(db, uid, UUID(term_id))
    current = {c.code: c.current for c in summary.categories}
    assert (current["C1"], current["C2"]) == (15, 12.5)
    assert summary.total_current == 27.5
    assert summary.total_confirmed == 0  # self-reported scores are never "confirmed"
    assert (summary.target_total, summary.gap) == (80, 52.5)

    page = student.get("/dashboard").text
    assert "27.5 / 100" in page  # "Hiện tại (gồm điểm tự nhập)"
    assert "Mục tiêu học kỳ: <strong>80</strong>" in page
    assert "Còn thiếu: <strong>52.5 điểm</strong>" in page


def test_step1_scores_above_the_category_max_are_refused(
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    active_test_regulation: None,
) -> None:
    """A score above the category maximum (20 in the TEST regulation) is refused in Vietnamese."""
    uid = user_id(session_factory, "sv.e2e@example.com")
    term_id = dashboard_term_id(student)
    response = student.post(
        "/scores",
        data={
            "csrf_token": csrf_for(student),
            "term_id": term_id,
            "category_code": "C1",
            "points": "25",
        },
    )
    assert response.status_code == 422
    assert "HX-Trigger" not in response.headers
    with session_factory() as db:
        assert drl_service.get_score_summary(db, uid, UUID(term_id)).total_current == 0


def test_step1_pages_need_login(make_client: Callable[..., TestClient]) -> None:
    """The demo starts logged out: the profile page sends to /login (IO-65)."""
    response = make_client().get("/profile")
    assert response.status_code == 303 and response.headers["location"].startswith("/login")


# --- steps that wait for routes ---------------------------------------------------------------


def pending(path: str, step: str, reason: str) -> object:
    """A route check expected to fail with an assertion (a 404) until the router is wired."""
    return pytest.param(
        path,
        id=step,
        marks=pytest.mark.xfail(reason=reason, strict=True, raises=AssertionError),
    )


PENDING = [
    pending("/calendar", "step1-google-calendar-connect", waiting("M7", "/calendar")),
    pending("/submit", "step2-submit-text-and-url", waiting("M9", "/submit")),
    pending("/tasks", "step3-confirmation-screen", waiting("M9", "/tasks, /confirm/{id}")),
    pending("/activities", "step4-duplicate-from-second-source", waiting("M6", "/activities")),
    pending(
        "/recommendations",
        "step6-recommendations-with-calendar-conflict",
        waiting("M7", "/recommendations"),
    ),
    pending(
        "/notifications", "step7-report-and-change-notification", waiting("M4", "/notifications")
    ),
]


@pytest.mark.parametrize("path", PENDING)
def test_route_of_the_step_is_wired(student: TestClient, path: str) -> None:
    """When this XPASSes, write the real step here (spec §6.8.1):

    - step1-google-calendar-connect: POST /calendar/connect (fake Google), preview shows imported
      busy blocks (busy intervals only, never titles).
    - step2-submit-text-and-url: POST /submit/text and /submit/url (fake LLM answers); both
      become published activities with a ĐRL panel (/partials/drl-panel/{id}).
    - step3-confirmation-screen: an announcement without year/time opens /confirm/{id} with the
      uncertain fields highlighted; the correction publishes it with "Người dùng xác nhận".
    - step4-duplicate-from-second-source: the same activity from a second source is merged or the
      user is asked "same or different?".
    - step5 (same route as step 2): a Facebook URL shows "unsupported", then the text form works.
    - step6-recommendations-with-calendar-conflict: ranked list with reasons; one activity is
      marked as conflicting with a (fake) Google busy block.
    - step7-report-and-change-notification: plan an activity, "Thêm vào Google Calendar" link;
      two other accounts report a wrong location, the submitter accepts the correction and the
      planner gets a change notification.
    """
    assert student.get(path).status_code != 404, f"{path} is not wired"


@pytest.mark.xfail(
    reason=(
        "step 8 is not written yet and needs a published activity readable through the catalog "
        "pages: waiting for M6 to deliver the /activities router (the catalog runtime itself is "
        "bound since T1.4 part 2)"
    ),
    strict=True,
    raises=AssertionError,
)
def test_step8_attended_then_official_result(
    student: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Spec step 8: mark attended -> the dashboard shows the estimate apart -> enter the official
    result -> it moves to confirmed. Write the real step when this XPASSes."""
    assert student.get("/dashboard").status_code == 200  # wired since T1.4 part 2
    assert student.get("/activities").status_code != 404, "/activities is not wired (M6)"
