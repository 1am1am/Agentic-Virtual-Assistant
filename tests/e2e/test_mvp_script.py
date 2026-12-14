"""E2E: the MVP demo script of spec §6.8.1, steps 1-8, through the real app with fakes.

Owner: M3 | Layer: test
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §9 ("E2E tests/e2e/test_mvp_script.py:
spec §6.8.1 steps 1-8 with fakes; run manually on the demo laptop with real services before
milestones"), §11 (green on main from Day 7).

Runs on a throwaway PostgreSQL database with the real create_app(), real /register and the real
CSRF check (fixtures from tests/integration/conftest.py). Nothing calls Gemini or Google.

State on 29/11/2026 (M1 T1.9 wired the M9 and M6 routers and the catalog upsert):
- step 1 (register, onboarding, manual weekly slot) runs for real; after /register a new student
  lands on /onboarding (bug bash #13, fixed);
- step 1, ĐRL part (26/11, M3): two category scores and the target 80 through /scores, /target and
  /dashboard (M5), on M4's synthetic TEST regulation;
- step 4 (28/11, M3): the same activity pasted by a second student from another channel is
  merged (one catalogue row); the same title on another day asks "same or different?" and both
  answers work ("same" keeps the existing day, "different" publishes a second activity);
- step 8 (29/11, M3): planned -> the estimate (TEST rule C2.TEST1, 2 points) is only "Tiềm năng";
  "Đã tham gia" is refused before the start, accepted on the day -> "Dự kiến", 0 confirmed; confirming
  without the official result is refused; with C2 = 3 -> "Đã xác nhận" 3 replaces the estimate;
- step 7 (29/11, M3): a student plans the activity; two other accounts report a wrong location
  (the submitter cannot report their own, one report opens nothing); the submitter gets a
  notification and /reports/{task}, accepts the correction; the planner gets a change notification
  with the new location, the submitter none. The "Thêm vào Google Calendar" button is a strict
  xfail waiting for M7;
- step 2 by URL (29/11, M3): a school article served in memory goes through the REAL fetcher
  (SSRF guard, robots.txt first, main-content extraction drops menu and footer) -> published with
  its source link; the same URL again shows the existing activity without a new fetch;
- steps 2, 3 and 5 (27/11, M3): /submit/text -> background pipeline (fake Gemini answers) ->
  published activity with a ĐRL panel; an announcement without year or time -> pending ->
  /tasks -> /confirm -> published as "Người dùng xác nhận"; a Facebook URL is refused;
- every other part has a "route is wired" check marked strict xfail that names the OWNER who has
  not delivered the router yet (app/main.py includes a router as soon as its owner delivers one).
  When a route lands, its check XPASSes and fails the run: replace it with the real step
  (the docstring of each check says what the step must do).
"""

import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    ActivityTag,
    FeedbackKind,
    LLMPurpose,
    NotificationType,
    ParticipationStatus,
    PipelineOutcomeKind,
    RawStatus,
    VerificationTaskType,
)
from app.core import timeutil
from app.llm.fake import FakeLLM
from app.models.calendar import CalendarBusyInterval, CalendarConnection
from app.models.catalog import Activity
from app.models.platform import User
from app.models.tracker import Participation
from app.modules.catalog import service as catalog_service
from app.modules.drl import handlers as drl_handlers
from app.modules.drl import regulation as regulation_service
from app.modules.drl import service as drl_service
from app.modules.ingestion import fetcher as fetcher_mod
from app.modules.ingestion import pipeline as pipeline_mod
from app.modules.ingestion import service as ingestion_service
from app.modules.notifications import service as notifications_service
from app.modules.profile import service as profile_service
from app.modules.recommendation import handlers as recommendation_handlers
from app.modules.tracker import handlers as tracker_handlers
from app.modules.verification import handlers as verification_handlers
from app.modules.verification import service as verification_service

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


def test_step1_page_after_register_opens(
    make_client: Callable[..., TestClient], csrf_for: Callable[[TestClient], str]
) -> None:
    """The first page a new student sees after /register opens: onboarding (bug bash #13, fixed
    by M1 in T1.9)."""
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
    assert response.headers["location"] == "/onboarding"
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
    assert '<strong class="cq-target-value">80 / 100</strong>' in page
    assert "Thiếu 52.5" not in page
    assert '<progress value="27.5" max="80' in page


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


# --- steps 2, 3 and 5: submit, confirm, unsupported source (M9 + M6, wired by T1.9) -------------

SUBMIT_NOW = "2026-11-27T09:00:00+07:00"
SUBMISSION_RE = re.compile(r"^/submissions/([0-9a-f-]{36})$")

COMPLETE_TEXT = (
    "Khoa Công nghệ Thông tin tổ chức Hội thảo Kỹ năng phỏng vấn E2E lúc 08:00 đến 11:00 ngày "
    "10/12/2026 tại Hội trường I, cơ sở Nguyễn Văn Cừ. Sinh viên tham dự trực tiếp."
)
UNSURE_TEXT = (
    "Đoàn khoa mời các bạn tham gia Ngày hội Khởi nghiệp E2E vào ngày 12/12 tại sảnh nhà E, "
    "cơ sở Nguyễn Văn Cừ. Thời gian cụ thể sẽ thông báo sau."
)


def llm_activity(**fields: object) -> dict[str, object]:
    """One activity of the extraction answer (ExtractionOutputLLM) with empty defaults."""
    base: dict[str, object] = {
        "title": None,
        "summary": None,
        "organizer": None,
        "format": None,
        "location_text": None,
        "campus_hint": None,
        "online_platform": None,
        "overall_start": None,
        "overall_end": None,
        "sessions": [],
        "attendance_requirement": "unknown",
        "registration_url": None,
        "registration_deadline": None,
        "eligibility": {
            "open_to_all_students": None,
            "faculties": [],
            "cohorts": [],
            "other_conditions": None,
        },
        "roles_offered": ["participant"],
        "required_evidence": None,
        "explicit_drl": [],
        "activity_tags": [],
        "is_past_event": False,
        "is_cancellation_notice": False,
        "notice": {"kind": "none", "original_start": None, "original_end": None, "evidence": None},
        "ambiguities": [],
        "field_evidence": {"title": None, "overall_start": None, "location_text": None},
    }
    base.update(fields)
    return base


COMPLETE_ANSWER = {
    "is_activity": True,
    "detection_reason": "Thông báo hội thảo có ngày, giờ và địa điểm.",
    "activities": [
        llm_activity(
            title="Hội thảo Kỹ năng phỏng vấn E2E",
            summary="Hội thảo kỹ năng phỏng vấn cho sinh viên.",
            organizer="Khoa Công nghệ Thông tin",
            format="offline",
            location_text="Hội trường I, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="2026-12-10T08:00",
            overall_end="2026-12-10T11:00",
            activity_tags=["career"],
            field_evidence={
                "title": "Hội thảo Kỹ năng phỏng vấn E2E",
                "overall_start": "lúc 08:00 đến 11:00 ngày 10/12/2026",
                "location_text": "Hội trường I, cơ sở Nguyễn Văn Cừ",
            },
        )
    ],
}

UNSURE_ANSWER = {
    "is_activity": True,
    "detection_reason": "Thông báo ngày hội, chưa có giờ và năm.",
    "activities": [
        llm_activity(
            title="Ngày hội Khởi nghiệp E2E",
            organizer="Đoàn khoa",
            format="offline",
            location_text="sảnh nhà E, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="XXXX-12-12",
            activity_tags=["career"],
            ambiguities=["Thông báo chưa ghi giờ bắt đầu và năm."],
            field_evidence={
                "title": "Ngày hội Khởi nghiệp E2E",
                "overall_start": "vào ngày 12/12",
                "location_text": "sảnh nhà E, cơ sở Nguyễn Văn Cừ",
            },
        )
    ],
}

TAGGER_ANSWER = {
    "evidence": ["Khoa Công nghệ Thông tin tổ chức Hội thảo Kỹ năng phỏng vấn E2E"],
    "features": ["academic_seminar_workshop"],
    "organizer_level": "faculty",
}


@pytest.fixture
def pipeline_on_test_db(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    fake_llm: None,
    freeze_now: Callable[..., datetime],
) -> None:
    """The background pipeline and the after-commit handlers use the throwaway database, the
    clock is frozen on 27/11/2026 and Gemini is replaced by registered fake answers."""
    for module in (
        pipeline_mod,
        drl_handlers,
        verification_handlers,
        tracker_handlers,
        recommendation_handlers,
    ):
        monkeypatch.setattr(module, "get_session_factory", lambda: session_factory)
    freeze_now(SUBMIT_NOW)
    FakeLLM.register(
        LLMPurpose.EXTRACTION, lambda r: "Kỹ năng phỏng vấn E2E" in r.user_content, COMPLETE_ANSWER
    )
    FakeLLM.register(
        LLMPurpose.EXTRACTION, lambda r: "Ngày hội Khởi nghiệp E2E" in r.user_content, UNSURE_ANSWER
    )
    FakeLLM.register(LLMPurpose.DRL_TAGGER, None, TAGGER_ANSWER)


def submit_text(client: TestClient, csrf_for: Callable[[TestClient], str], text: str) -> str:
    """POST /submit/text like the browser (TestClient runs the background pipeline after the
    response) and return the raw announcement id from the redirect."""
    response = client.post("/submit/text", data={"csrf_token": csrf_for(client), "text": text})
    assert response.status_code == 303, response.text
    found = SUBMISSION_RE.match(response.headers["location"])
    assert found, response.headers["location"]
    return found.group(1)


def test_step2_submitted_text_becomes_a_published_activity(
    pipeline_on_test_db: None,  # first: the clock is frozen before the student registers
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    active_test_regulation: None,
) -> None:
    """Spec step 2: a complete announcement is extracted and published with a ĐRL panel."""
    uid = user_id(session_factory, "sv.e2e@example.com")
    raw_id = submit_text(student, csrf_for, COMPLETE_TEXT)

    with session_factory() as db:
        submission = ingestion_service.get_submission(db, uid, UUID(raw_id))
    assert submission.status == RawStatus.DONE, submission
    kinds = [o.kind for o in submission.outcomes]
    assert kinds == [PipelineOutcomeKind.CREATED_PUBLISHED], submission.outcomes
    activity_id = submission.outcomes[0].activity_id
    assert activity_id is not None

    with session_factory() as db:
        activity = catalog_service.get_activity(db, activity_id, viewer_user_id=uid)
    assert activity.status == ActivityStatus.PUBLISHED
    assert activity.title == "Hội thảo Kỹ năng phỏng vấn E2E"
    assert activity.location_text == "Hội trường I, cơ sở Nguyễn Văn Cừ"

    status_page = student.get(f"/submissions/{raw_id}")
    assert status_page.status_code == 200
    listing = student.get("/activities")
    assert listing.status_code == 200 and "Hội thảo Kỹ năng phỏng vấn E2E" in listing.text
    detail = student.get(f"/activities/{activity_id}")
    assert detail.status_code == 200 and f"/partials/drl-panel/{activity_id}" in detail.text
    panel = student.get(f"/partials/drl-panel/{activity_id}", headers={"HX-Request": "true"})
    assert panel.status_code == 200


ARTICLE_URL = "https://www.fit.hcmus.edu.vn/tin-tuc/d/workshop-git-cho-nguoi-moi-e2e"
ARTICLE_TITLE = "Workshop Git cho người mới E2E"
ARTICLE_HTML = """<!doctype html>
<html lang="vi">
  <head>
    <meta charset="utf-8">
    <title>Workshop Git cho người mới E2E - Khoa Công nghệ Thông tin</title>
    <meta property="article:published_time" content="2026-11-25">
  </head>
  <body>
    <nav><a href="/">Trang chủ</a> | <a href="/tin-tuc">Tin tức</a> | <a href="/lien-he">Liên hệ</a></nav>
    <main>
      <article>
        <h1>Workshop Git cho người mới E2E</h1>
        <p>Khoa Công nghệ Thông tin tổ chức Workshop Git cho người mới E2E từ 14:00 đến 16:00
        ngày 15/12/2026 tại phòng I.23, cơ sở Nguyễn Văn Cừ. Sinh viên mang theo máy tính cá nhân
        để thực hành tạo kho mã, nhánh và pull request.</p>
      </article>
    </main>
    <footer>Bản quyền thuộc Khoa Công nghệ Thông tin</footer>
  </body>
</html>
"""
URL_ANSWER = {
    "is_activity": True,
    "detection_reason": "Bài viết thông báo workshop có ngày, giờ và phòng.",
    "activities": [
        llm_activity(
            title=ARTICLE_TITLE,
            summary="Workshop thực hành Git: kho mã, nhánh và pull request.",
            organizer="Khoa Công nghệ Thông tin",
            format="offline",
            location_text="Phòng I.23, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="2026-12-15T14:00",
            overall_end="2026-12-15T16:00",
            activity_tags=["workshop_skills"],
            field_evidence={
                "title": ARTICLE_TITLE,
                "overall_start": "từ 14:00 đến 16:00 ngày 15/12/2026",
                "location_text": "phòng I.23, cơ sở Nguyễn Văn Cừ",
            },
        )
    ],
}


@pytest.fixture
def school_site(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """The school's news site, served in memory: the REAL fetcher runs (SSRF guard, robots.txt,
    content type, main-content extraction); only DNS and HTTP are replaced. Returns every request
    the fetcher sent, so a test can check what was read."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if str(request.url) == ARTICLE_URL:
            return httpx.Response(
                200, text=ARTICLE_HTML, headers={"Content-Type": "text/html; charset=utf-8"}
            )
        return httpx.Response(404)

    real_fetch = fetcher_mod.fetch_url
    monkeypatch.setattr(
        fetcher_mod,
        "fetch_url",
        lambda url: real_fetch(
            url, resolver=lambda host: ["203.162.4.190"], transport=httpx.MockTransport(handler)
        ),
    )
    FakeLLM.register(LLMPurpose.EXTRACTION, lambda r: ARTICLE_TITLE in r.user_content, URL_ANSWER)
    return seen


def test_step2_submitted_url_becomes_a_published_activity(
    pipeline_on_test_db: None,  # first: the clock is frozen before the student registers
    school_site: list[httpx.Request],
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    active_test_regulation: None,
) -> None:
    """Spec step 2, URL part: a public school article is read (robots.txt first), its main text
    is extracted and published with a ĐRL panel and its source link. The same URL a second time
    shows the existing activity without reading the site again."""
    uid = user_id(session_factory, "sv.e2e@example.com")
    response = student.post(
        "/submit/url", data={"csrf_token": csrf_for(student), "url": ARTICLE_URL}
    )
    assert response.status_code == 303, response.text
    found = SUBMISSION_RE.match(response.headers["location"])
    assert found, response.headers["location"]
    raw_id = UUID(found.group(1))

    paths = [r.url.path for r in school_site]
    assert paths[0] == "/robots.txt" and paths[-1].endswith("workshop-git-cho-nguoi-moi-e2e")
    assert all(r.method == "GET" for r in school_site)

    with session_factory() as db:
        submission = ingestion_service.get_submission(db, uid, raw_id)
        raw_text = ingestion_service.get_raw_text(db, raw_id)
    assert submission.status == RawStatus.DONE, submission
    assert [o.kind for o in submission.outcomes] == [PipelineOutcomeKind.CREATED_PUBLISHED]
    activity_id = submission.outcomes[0].activity_id
    assert activity_id is not None
    assert raw_text is not None and "phòng I.23" in raw_text  # the article body was extracted
    assert "Liên hệ" not in raw_text and "Bản quyền" not in raw_text  # menu and footer dropped

    with session_factory() as db:
        activity = catalog_service.get_activity(db, activity_id, viewer_user_id=uid)
    assert activity.status == ActivityStatus.PUBLISHED
    assert activity.title == ARTICLE_TITLE
    assert ARTICLE_URL in [activity.canonical_url, *activity.source_urls]

    detail = student.get(f"/activities/{activity_id}")
    assert detail.status_code == 200
    assert f"/partials/drl-panel/{activity_id}" in detail.text
    assert ARTICLE_URL in detail.text  # the student can open the original article
    panel = student.get(f"/partials/drl-panel/{activity_id}", headers={"HX-Request": "true"})
    assert panel.status_code == 200

    # Same link again (another student shares it): no new fetch, the existing activity is shown.
    requests_before = len(school_site)
    again = student.post("/submit/url", data={"csrf_token": csrf_for(student), "url": ARTICLE_URL})
    assert again.status_code == 303, again.text
    again_id = UUID(again.headers["location"].rsplit("/", 1)[1])
    with session_factory() as db:
        repeat = ingestion_service.get_submission(db, uid, again_id)
    assert [(o.kind, o.activity_id) for o in repeat.outcomes] == [
        (PipelineOutcomeKind.MERGED, activity_id)
    ]
    assert len(school_site) == requests_before


def test_step3_uncertain_announcement_is_confirmed_by_the_submitter(
    pipeline_on_test_db: None,  # first: the clock is frozen before the student registers
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    active_test_regulation: None,
) -> None:
    """Spec step 3: no year or time -> pending, a task on /tasks, /confirm highlights the
    uncertain fields; the corrected answer publishes it as "Người dùng xác nhận"."""
    uid = user_id(session_factory, "sv.e2e@example.com")
    raw_id = submit_text(student, csrf_for, UNSURE_TEXT)

    with session_factory() as db:
        submission = ingestion_service.get_submission(db, uid, UUID(raw_id))
        tasks = verification_service.list_open_tasks(db, uid)
    assert [o.kind for o in submission.outcomes] == [PipelineOutcomeKind.NEEDS_CONFIRMATION]
    activity_id = submission.outcomes[0].activity_id
    assert activity_id is not None
    assert [t.activity_id for t in tasks] == [activity_id]
    with session_factory() as db:
        pending = catalog_service.get_activity(db, activity_id, viewer_user_id=uid)
    assert pending.status == ActivityStatus.PENDING_CONFIRMATION
    assert ActivityField.START in {u.field for u in pending.uncertain_fields}

    # Pending: visible to the submitter only, never in the public list (AGENTS.md §4.4).
    make_user("sv.other@example.com")
    other = login_as("sv.other@example.com")
    assert "Ngày hội Khởi nghiệp E2E" not in other.get("/activities").text
    assert other.get(f"/confirm/{activity_id}").status_code == 404

    # The task card links to the confirmation screen (it shows no title yet: bug bash #21, M9).
    assert f'href="/confirm/{activity_id}"' in student.get("/tasks").text
    confirm = student.get(f"/confirm/{activity_id}")
    assert confirm.status_code == 200
    assert "Thời gian cụ thể sẽ thông báo sau" in confirm.text  # the original text is shown

    response = student.post(
        f"/confirm/{activity_id}",
        data={
            "csrf_token": csrf_for(student),
            "is_activity": "true",
            "title": "Ngày hội Khởi nghiệp E2E",
            "location_text": "sảnh nhà E, cơ sở Nguyễn Văn Cừ",
            "start_at": "2026-12-12T08:00",
            "end_at": "2026-12-12T11:00",
            "confirmed_fields": ["title", "location_text", "start_at", "end_at"],
        },
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/submissions/{raw_id}"

    after_sub = student.get(response.headers["location"])
    assert after_sub.status_code == 200
    assert "Cần kiểm tra thông tin" not in after_sub.text
    assert f'href="/confirm/{activity_id}"' not in after_sub.text
    assert f'href="/activities/{activity_id}?back=/submissions/{raw_id}"' in after_sub.text
    assert "Xem hoạt động" in after_sub.text

    with session_factory() as db:
        synced_sub = ingestion_service.get_submission(db, uid, UUID(raw_id))
        activity = catalog_service.get_activity(db, activity_id, viewer_user_id=uid)
        tasks = verification_service.list_open_tasks(db, uid)
    assert [(o.kind, o.activity_id) for o in synced_sub.outcomes] == [
        (PipelineOutcomeKind.CREATED_PUBLISHED, activity_id)
    ]
    assert activity.status == ActivityStatus.PUBLISHED
    assert activity.start_at is not None and activity.start_at.year == 2026
    assert tasks == []
    assert "Ngày hội Khởi nghiệp E2E" in other.get("/activities").text
    assert "Người dùng xác nhận" in student.get(f"/activities/{activity_id}").text


SECOND_SOURCE_TEXT = (
    "[Đoàn khoa CNTT] Nhắc lại: Hội thảo Kỹ năng phỏng vấn E2E diễn ra sáng 10/12/2026, 8h-11h, "
    "Hội trường I cơ sở Nguyễn Văn Cừ. Các bạn nhớ đến đúng giờ."
)
OTHER_DAY_TEXT = (
    "[CLB Kỹ năng] Hội thảo Kỹ năng phỏng vấn E2E (nguồn thứ hai) sáng 11/12/2026, 8h-11h, "
    "Hội trường I cơ sở Nguyễn Văn Cừ."
)
OTHER_DAY_ANSWER = {
    **COMPLETE_ANSWER,
    "activities": [
        {
            **COMPLETE_ANSWER["activities"][0],  # type: ignore[index]
            "overall_start": "2026-12-11T08:00",
            "overall_end": "2026-12-11T11:00",
            "field_evidence": {
                "title": "Hội thảo Kỹ năng phỏng vấn E2E",
                "overall_start": "sáng 11/12/2026, 8h-11h",
                "location_text": "Hội trường I cơ sở Nguyễn Văn Cừ",
            },
        }
    ],
}
SECOND_STUDENT = "sv.second@example.com"


def activity_ids_titled(session_factory: sessionmaker[Session], title: str) -> list[UUID]:
    """Every catalog row with this title, whatever its status (merged rows included)."""
    with session_factory() as db:
        return list(db.scalars(select(Activity.id).where(Activity.title == title)))


def published_ids_titled(session_factory: sessionmaker[Session], title: str) -> list[UUID]:
    with session_factory() as db:
        return list(
            db.scalars(
                select(Activity.id).where(
                    Activity.title == title, Activity.status == ActivityStatus.PUBLISHED
                )
            )
        )


def test_step4_same_activity_from_a_second_source_is_merged(
    pipeline_on_test_db: None,  # first: the clock is frozen before the student registers
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    active_test_regulation: None,
) -> None:
    """Spec step 4, first branch: another student pastes the same activity from another channel
    (other wording, same facts) -> SAME -> merged; the catalogue still has one activity."""
    first_raw = submit_text(student, csrf_for, COMPLETE_TEXT)
    with session_factory() as db:
        first = ingestion_service.get_submission(
            db, user_id(session_factory, "sv.e2e@example.com"), UUID(first_raw)
        )
    original_id = first.outcomes[0].activity_id
    assert original_id is not None

    second_uid = make_user(SECOND_STUDENT)
    second = login_as(SECOND_STUDENT)
    second_raw = submit_text(second, csrf_for, SECOND_SOURCE_TEXT)

    with session_factory() as db:
        submission = ingestion_service.get_submission(db, second_uid, UUID(second_raw))
        tasks = verification_service.list_open_tasks(db, second_uid)
    assert [o.kind for o in submission.outcomes] == [PipelineOutcomeKind.MERGED], submission
    assert submission.outcomes[0].activity_id == original_id
    assert tasks == []  # nothing to ask: same facts
    assert activity_ids_titled(session_factory, "Hội thảo Kỹ năng phỏng vấn E2E") == [original_id]

    listing = second.get(
        "/activities", params={"text": "Kỹ năng phỏng vấn E2E", "date_from": "", "date_to": ""}
    )
    assert listing.status_code == 200
    assert listing.text.count(f'href="/activities/{original_id}"') >= 1
    assert second.get(f"/submissions/{second_raw}").status_code == 200


@pytest.mark.parametrize("choice", ["same", "different"])
def test_step4_possible_duplicate_asks_same_or_different(
    pipeline_on_test_db: None,  # first: the clock is frozen before the student registers
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    active_test_regulation: None,
    choice: str,
) -> None:
    """Spec step 4, second branch: same title, organizer and place but another day -> POSSIBLE
    (dates never auto-merge) -> pending with a "same or different?" question for the submitter.
    "same" merges it into the existing activity; "different" publishes a second activity."""
    FakeLLM.register(
        LLMPurpose.EXTRACTION, lambda r: "nguồn thứ hai" in r.user_content, OTHER_DAY_ANSWER
    )
    title = "Hội thảo Kỹ năng phỏng vấn E2E"
    first_raw = submit_text(student, csrf_for, COMPLETE_TEXT)
    with session_factory() as db:
        first = ingestion_service.get_submission(
            db, user_id(session_factory, "sv.e2e@example.com"), UUID(first_raw)
        )
    original_id = first.outcomes[0].activity_id
    assert original_id is not None

    second_uid = make_user(SECOND_STUDENT)
    second = login_as(SECOND_STUDENT)
    second_raw = submit_text(second, csrf_for, OTHER_DAY_TEXT)

    with session_factory() as db:
        submission = ingestion_service.get_submission(db, second_uid, UUID(second_raw))
        tasks = verification_service.list_open_tasks(db, second_uid)
    assert [o.kind for o in submission.outcomes] == [PipelineOutcomeKind.NEEDS_CONFIRMATION]
    pending_id = submission.outcomes[0].activity_id
    assert pending_id is not None and pending_id != original_id
    duplicate_tasks = [t for t in tasks if t.type == VerificationTaskType.POSSIBLE_DUPLICATE]
    assert [(t.activity_id, t.candidate_activity_id) for t in duplicate_tasks] == [
        (pending_id, original_id)
    ]
    # Until answered: only the original is public, and only the second student sees the question.
    assert published_ids_titled(session_factory, title) == [original_id]
    assert student.get(f"/confirm/{pending_id}").status_code == 404

    confirm = second.get(f"/confirm/{pending_id}")
    assert confirm.status_code == 200
    assert "Hai thông báo này có phải cùng một hoạt động không?" in confirm.text
    assert 'name="duplicate_choice" value="same"' in confirm.text
    assert 'name="duplicate_choice" value="different"' in confirm.text
    assert 'name="confirm_step" value="duplicate"' in confirm.text
    assert "extracted-fields-panel" not in confirm.text  # Step 1 asks Cùng/Khác before edit form
    assert (
        "Phần được tô và gạch chân là chữ khác nhau giữa hai bản. Đây là nội dung trong thông báo."
        in confirm.text
    )

    # Before answering: the submitter has a verification notification on /notifications and the bell.
    assert any(
        kind == NotificationType.VERIFICATION_NEEDED and link == f"/confirm/{pending_id}"
        for kind, link in notifications_of(session_factory, second_uid)
    )
    assert 'data-unread-count="1"' in second.get("/partials/bell").text

    step1 = second.post(
        f"/confirm/{pending_id}",
        data={
            "csrf_token": csrf_for(second),
            "is_activity": "true",
            "confirm_step": "duplicate",
            "duplicate_choice": choice,
        },
    )
    assert step1.status_code == 303, step1.text

    if choice == "same":
        # Different day -> M6 returns START/END conflicts -> Step 2a asks Giữ giá trị hiện tại / Lấy giá trị mới.
        assert step1.headers["location"] == f"/confirm/{pending_id}?choice=same"
        step2_page = second.get(step1.headers["location"])
        assert step2_page.status_code == 200
        assert "Giữ giá trị hiện tại" in step2_page.text
        assert "Lấy giá trị mới" in step2_page.text
        response = second.post(
            f"/confirm/{pending_id}",
            data={
                "csrf_token": csrf_for(second),
                "is_activity": "true",
                "confirm_step": "merge_conflicts",
                "duplicate_choice": "same",
                "choice_start": "existing",
                "choice_end": "existing",
            },
        )
        assert response.status_code == 303, response.text
        assert response.headers["location"] == f"/submissions/{second_raw}"
        after_sub = second.get(response.headers["location"])
        assert after_sub.status_code == 200
        assert "Cần kiểm tra thông tin" not in after_sub.text
        assert f'href="/confirm/{pending_id}"' not in after_sub.text
        assert f'href="/activities/{original_id}?back=/submissions/{second_raw}"' in after_sub.text
        assert published_ids_titled(session_factory, title) == [original_id]
        with session_factory() as db:
            synced_sub = ingestion_service.get_submission(db, second_uid, UUID(second_raw))
            kept = catalog_service.get_activity(db, original_id, viewer_user_id=second_uid)
        assert [(o.kind, o.activity_id) for o in synced_sub.outcomes] == [
            (PipelineOutcomeKind.MERGED, original_id)
        ]
        assert kept.start_at is not None
        assert timeutil.to_local(kept.start_at).date().isoformat() == "2026-12-10"
    else:
        # Complete data + "different" -> publishes immediately and returns to /submissions/{raw_id}.
        assert step1.headers["location"] == f"/submissions/{second_raw}"
        after_sub = second.get(step1.headers["location"])
        assert after_sub.status_code == 200
        assert "Cần kiểm tra thông tin" not in after_sub.text
        assert f'href="/confirm/{pending_id}"' not in after_sub.text
        assert f'href="/activities/{pending_id}?back=/submissions/{second_raw}"' in after_sub.text
        with session_factory() as db:
            synced_sub = ingestion_service.get_submission(db, second_uid, UUID(second_raw))
        assert [(o.kind, o.activity_id) for o in synced_sub.outcomes] == [
            (PipelineOutcomeKind.CREATED_PUBLISHED, pending_id)
        ]
        assert sorted(published_ids_titled(session_factory, title)) == sorted(
            [original_id, pending_id]
        )

    with session_factory() as db:
        assert verification_service.list_open_tasks(db, second_uid) == []
    # Verification notification is dismissed from /notifications and bell unread count drops to 0.
    assert not any(
        kind == NotificationType.VERIFICATION_NEEDED and link == f"/confirm/{pending_id}"
        for kind, link in notifications_of(session_factory, second_uid)
    )
    assert "data-unread-count=" not in second.get("/partials/bell").text
    # Old confirmation link shows "Đã xử lý" for the owner (GET & POST), 404 for another user.
    revisit = second.get(f"/confirm/{pending_id}")
    assert revisit.status_code == 200 and "Đã xử lý" in revisit.text
    repost = second.post(
        f"/confirm/{pending_id}",
        data={
            "csrf_token": csrf_for(second),
            "confirm_step": "duplicate",
            "duplicate_choice": "different",
        },
    )
    assert repost.status_code == 200 and "Đã xử lý" in repost.text
    assert student.get(f"/confirm/{pending_id}").status_code == 404


SESSION_ACTIVITY_TEXT = (
    "Khoa CNTT tổ chức Chuỗi Workshop Kỹ năng mềm E2E gồm 2 buổi tại phòng I.23: "
    "Buổi 1 lúc 08:00-10:00 ngày 14/12/2026 và Buổi 2 lúc 08:00-10:00 ngày 16/12/2026."
)
SESSION_CHANGED_TEXT = (
    "[Thông báo cập nhật buổi] Chuỗi Workshop Kỹ năng mềm E2E tại phòng I.23: "
    "Buổi 1 lúc 08:00-10:00 ngày 15/12/2026 và Buổi 2 đổi sang 13:30-15:30 ngày 17/12/2026."
)
SESSION_ACTIVITY_ANSWER = {
    "is_activity": True,
    "detection_reason": "Chuỗi workshop 2 buổi có đầy đủ lịch.",
    "activities": [
        llm_activity(
            title="Chuỗi Workshop Kỹ năng mềm E2E",
            summary="Chuỗi workshop 2 buổi thực hành kỹ năng mềm cho sinh viên.",
            organizer="Khoa CNTT",
            format="offline",
            location_text="Phòng I.23, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="2026-12-14T08:00",
            overall_end="2026-12-16T10:00",
            sessions=[
                {
                    "label": "Buổi 1",
                    "start": "2026-12-14T08:00",
                    "end": "2026-12-14T10:00",
                    "location_text": "Phòng I.23",
                },
                {
                    "label": "Buổi 2",
                    "start": "2026-12-16T08:00",
                    "end": "2026-12-16T10:00",
                    "location_text": "Phòng I.23",
                },
            ],
            activity_tags=["workshop_skills"],
            field_evidence={
                "title": "Chuỗi Workshop Kỹ năng mềm E2E",
                "overall_start": "08:00-10:00 ngày 14/12/2026",
                "location_text": "phòng I.23",
            },
        )
    ],
}
SESSION_CHANGED_ANSWER = {
    "is_activity": True,
    "detection_reason": "Chuỗi workshop 2 buổi có buổi 1 và buổi 2 đổi lịch.",
    "activities": [
        llm_activity(
            title="Chuỗi Workshop Kỹ năng mềm E2E",
            summary="Chuỗi workshop 2 buổi thực hành kỹ năng mềm cho sinh viên.",
            organizer="Khoa CNTT",
            format="offline",
            location_text="Phòng I.23, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="2026-12-15T08:00",
            overall_end="2026-12-17T15:30",
            sessions=[
                {
                    "label": "Buổi 1",
                    "start": "2026-12-15T08:00",
                    "end": "2026-12-15T10:00",
                    "location_text": "Phòng I.23",
                },
                {
                    "label": "Buổi 2",
                    "start": "2026-12-17T13:30",
                    "end": "2026-12-17T15:30",
                    "location_text": "Phòng I.23",
                },
            ],
            activity_tags=["workshop_skills"],
            field_evidence={
                "title": "Chuỗi Workshop Kỹ năng mềm E2E",
                "overall_start": "08:00-10:00 ngày 15/12/2026",
                "location_text": "phòng I.23",
            },
        )
    ],
}


def test_step4_same_choice_with_changed_session_time_shows_comparison_before_merging(
    pipeline_on_test_db: None,
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    active_test_regulation: None,
) -> None:
    """M9+M6 integration: choosing 'Cùng hoạt động' when a session changed time does NOT merge
    immediately; M9 receives M6's SESSIONS diff, renders old/new times, and applies the chosen new
    session schedule on submit."""
    FakeLLM.register(
        LLMPurpose.EXTRACTION,
        lambda r: "Chuỗi Workshop Kỹ năng mềm E2E gồm 2 buổi" in r.user_content,
        SESSION_ACTIVITY_ANSWER,
    )
    FakeLLM.register(
        LLMPurpose.EXTRACTION,
        lambda r: "Thông báo cập nhật buổi" in r.user_content,
        SESSION_CHANGED_ANSWER,
    )

    first_raw = submit_text(student, csrf_for, SESSION_ACTIVITY_TEXT)
    with session_factory() as db:
        first_uid = user_id(session_factory, "sv.e2e@example.com")
        original_id = (
            ingestion_service.get_submission(db, first_uid, UUID(first_raw)).outcomes[0].activity_id
        )
    assert original_id is not None

    second_uid = make_user(SECOND_STUDENT)
    second = login_as(SECOND_STUDENT)
    second_raw = submit_text(second, csrf_for, SESSION_CHANGED_TEXT)
    with session_factory() as db:
        sub = ingestion_service.get_submission(db, second_uid, UUID(second_raw))
    assert [o.kind for o in sub.outcomes] == [PipelineOutcomeKind.NEEDS_CONFIRMATION]
    pending_id = sub.outcomes[0].activity_id
    assert pending_id is not None and pending_id != original_id

    # Step 1: pick "same" -> redirects to Step 2a (?choice=same) instead of merging silently.
    step1 = second.post(
        f"/confirm/{pending_id}",
        data={
            "csrf_token": csrf_for(second),
            "is_activity": "true",
            "confirm_step": "duplicate",
            "duplicate_choice": "same",
        },
    )
    assert step1.status_code == 303
    assert step1.headers["location"] == f"/confirm/{pending_id}?choice=same"

    # Step 2a: M9 displays M6's SESSIONS conflict with old 08:00 16/12 vs new 13:30 17/12.
    step2 = second.get(step1.headers["location"])
    assert step2.status_code == 200
    assert 'data-conflict-field="sessions"' in step2.text
    step2_plain = BeautifulSoup(step2.text, "html.parser").get_text()
    assert "08:00 16/12/2026" in step2_plain
    assert "13:30 17/12/2026" in step2_plain
    assert "cq-diff-mark" in step2.text

    # Confirm choosing the new session schedule -> merges and updates the target's session 2.
    merged = second.post(
        f"/confirm/{pending_id}",
        data={
            "csrf_token": csrf_for(second),
            "is_activity": "true",
            "confirm_step": "merge_conflicts",
            "duplicate_choice": "same",
            "choice_start": "new",
            "choice_end": "new",
            "choice_sessions": "new",
        },
    )
    assert merged.status_code == 303
    assert merged.headers["location"] == f"/submissions/{second_raw}"
    after_sub = second.get(merged.headers["location"])
    assert after_sub.status_code == 200
    assert "Cần kiểm tra thông tin" not in after_sub.text
    assert f'href="/confirm/{pending_id}"' not in after_sub.text
    assert f'href="/activities/{original_id}?back=/submissions/{second_raw}"' in after_sub.text

    with session_factory() as db:
        synced_sub = ingestion_service.get_submission(db, second_uid, UUID(second_raw))
        updated = catalog_service.get_activity(db, original_id, viewer_user_id=second_uid)
        assert verification_service.list_open_tasks(db, second_uid) == []
    assert [(o.kind, o.activity_id) for o in synced_sub.outcomes] == [
        (PipelineOutcomeKind.MERGED, original_id)
    ]
    assert len(updated.sessions) == 2
    assert updated.sessions[1].start_at is not None
    assert (
        timeutil.to_local(updated.sessions[1].start_at).strftime("%H:%M %d/%m/%Y")
        == "13:30 17/12/2026"
    )


CORRECT_LOCATION = "Hội trường II, cơ sở Nguyễn Văn Cừ"


def notifications_of(
    session_factory: sessionmaker[Session], uid: UUID
) -> list[tuple[NotificationType, str | None]]:
    """(type, link) of every delivered notification of `uid`, newest first."""
    with session_factory() as db:
        return [
            (n.type, n.payload.link)
            for n in notifications_service.list_notifications(db, uid, limit=50)
        ]


def test_step7_two_reports_the_submitter_corrects_the_planner_is_notified(
    pipeline_on_test_db: None,  # first: the clock is frozen before the student registers
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    active_test_regulation: None,
) -> None:
    """Spec step 7 (without the Google Calendar button, M7): a student plans the activity; two
    other accounts report a wrong location; the submitter gets a notification and a report page,
    accepts the correction; the planner receives a change notification with old -> new values.

    The submitter is `student`; planner and reporters are three other accounts."""
    submitter_uid = user_id(session_factory, "sv.e2e@example.com")
    raw_id = submit_text(student, csrf_for, COMPLETE_TEXT)
    with session_factory() as db:
        submission = ingestion_service.get_submission(db, submitter_uid, UUID(raw_id))
    activity_id = submission.outcomes[0].activity_id
    assert activity_id is not None

    # The planner: "Theo dõi hoạt động", then "planned".
    planner_uid = make_user("sv.planner@example.com")
    planner = login_as("sv.planner@example.com")
    tracked = planner.post(f"/tracker/track/{activity_id}", data={"csrf_token": csrf_for(planner)})
    assert tracked.status_code == 303, tracked.text
    with session_factory() as db:
        participation_id = db.scalar(
            select(Participation.id).where(
                Participation.user_id == planner_uid, Participation.activity_id == activity_id
            )
        )
    assert participation_id is not None
    planned = planner.post(
        f"/tracker/{participation_id}/transition",
        data={"csrf_token": csrf_for(planner), "to_status": ParticipationStatus.PLANNED.value},
    )
    assert planned.status_code == 303, planned.text

    # The submitter cannot report their own activity; one report alone opens nothing.
    own = student.post(
        f"/activities/{activity_id}/feedback",
        data={
            "csrf_token": csrf_for(student),
            "kind": FeedbackKind.WRONG.value,
            "field": ActivityField.LOCATION.value,
            "suggested_value": CORRECT_LOCATION,
        },
    )
    assert own.status_code == 403
    for number, email in enumerate(("sv.report1@example.com", "sv.report2@example.com")):
        make_user(email)
        reporter = login_as(email)
        reported = reporter.post(
            f"/activities/{activity_id}/feedback",
            data={
                "csrf_token": csrf_for(reporter),
                "kind": FeedbackKind.WRONG.value,
                "field": ActivityField.LOCATION.value,
                "suggested_value": CORRECT_LOCATION,
            },
        )
        assert reported.status_code == 200, reported.text
        with session_factory() as db:
            open_reports = [
                t
                for t in verification_service.list_open_tasks(db, submitter_uid)
                if t.type == VerificationTaskType.REPORT_RESOLUTION
            ]
        assert len(open_reports) == number  # the 2nd distinct reporter reaches the threshold

    task = open_reports[0]
    assert task.activity_id == activity_id
    received = notifications_of(session_factory, submitter_uid)
    assert (NotificationType.REPORT_RECEIVED, f"/reports/{task.id}") in received
    assert "Có người báo sai thông tin" in student.get("/notifications").text
    # Nobody else can open the submitter's report page.
    assert planner.get(f"/reports/{task.id}").status_code == 404

    page = student.get(f"/reports/{task.id}")
    assert page.status_code == 200 and CORRECT_LOCATION in page.text  # the suggestion is shown
    accepted = student.post(
        f"/reports/{task.id}",
        data={
            "csrf_token": csrf_for(student),
            "decision": "accept",
            "corrected_value": CORRECT_LOCATION,
        },
    )
    assert accepted.status_code == 303, accepted.text
    assert accepted.headers["location"] == f"/activities/{activity_id}"

    with session_factory() as db:
        activity = catalog_service.get_activity(db, activity_id, viewer_user_id=planner_uid)
        still_open = verification_service.list_open_tasks(db, submitter_uid)
    assert activity.location_text == CORRECT_LOCATION
    assert still_open == []

    changed = [n for n in notifications_of(session_factory, planner_uid)]
    assert (NotificationType.ACTIVITY_CHANGED, f"/activities/{activity_id}") in changed
    bell_page = planner.get("/notifications").text
    assert "Hội thảo Kỹ năng phỏng vấn E2E" in bell_page
    assert CORRECT_LOCATION in bell_page  # the new value is in the notice
    # The submitter made the change: no change notice to themself (TRK-04).
    assert NotificationType.ACTIVITY_CHANGED not in [
        kind for kind, _ in notifications_of(session_factory, submitter_uid)
    ]


def test_step7_planned_activity_offers_add_to_google_calendar(
    pipeline_on_test_db: None,  # first: the clock is frozen before the student registers
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    active_test_regulation: None,
) -> None:
    """Spec step 7, first part: a planned activity shows "Thêm vào Google Calendar", which opens a
    pre-filled event with title, UTC time, location, .ics download and no personal data."""
    uid = user_id(session_factory, "sv.e2e@example.com")
    raw_id = submit_text(student, csrf_for, COMPLETE_TEXT)
    with session_factory() as db:
        activity_id = (
            ingestion_service.get_submission(db, uid, UUID(raw_id)).outcomes[0].activity_id
        )
    student.post(f"/tracker/track/{activity_id}", data={"csrf_token": csrf_for(student)})
    with session_factory() as db:
        participation_id = db.scalar(
            select(Participation.id).where(
                Participation.user_id == uid, Participation.activity_id == activity_id
            )
        )
    student.post(
        f"/tracker/{participation_id}/transition",
        data={"csrf_token": csrf_for(student), "to_status": ParticipationStatus.PLANNED.value},
    )
    assert f"/tracker/{participation_id}/panel" in student.get("/tracker").text
    assert (
        f"/partials/add-to-calendar/{participation_id}"
        in student.get(f"/tracker/{participation_id}/panel").text
    )

    partial = student.get(
        f"/partials/add-to-calendar/{participation_id}", headers={"HX-Request": "true"}
    )
    assert partial.status_code == 200
    assert "Thêm vào Google Calendar" in partial.text
    match = re.search(
        r'href="(https://calendar\.google\.com/calendar/render\?[^"]+)"', partial.text
    )
    assert match is not None, partial.text
    gcal_url = match.group(1).replace("&amp;", "&")
    qs = parse_qs(urlsplit(gcal_url).query)
    assert qs["text"] == ["Hội thảo Kỹ năng phỏng vấn E2E"]
    assert qs["dates"] == ["20261210T010000Z/20261210T040000Z"]
    assert "Hội trường I" in qs["location"][0]
    assert "sv.e2e@example.com" not in partial.text
    assert "Sinh viên E2E" not in partial.text

    ics_resp = student.get(f"/activities/{activity_id}/calendar.ics")
    assert ics_resp.status_code == 200
    assert "text/calendar" in ics_resp.headers["content-type"]
    assert "Hội thảo Kỹ năng phỏng vấn E2E" in ics_resp.text


ATTEND_TEXT = (
    "Đoàn khoa tổ chức Buổi sinh hoạt công dân E2E lúc 08:00 đến 10:00 ngày 10/12/2026 tại Hội "
    "trường I, cơ sở Nguyễn Văn Cừ. Sinh viên tham dự điểm danh tại chỗ."
)
ATTEND_ANSWER = {
    **COMPLETE_ANSWER,
    "activities": [
        llm_activity(
            title="Buổi sinh hoạt công dân E2E",
            organizer="Đoàn khoa",
            format="offline",
            location_text="Hội trường I, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="2026-12-10T08:00",
            overall_end="2026-12-10T10:00",
            field_evidence={
                "title": "Buổi sinh hoạt công dân E2E",
                "overall_start": "lúc 08:00 đến 10:00 ngày 10/12/2026",
                "location_text": "Hội trường I, cơ sở Nguyễn Văn Cừ",
            },
        )
    ],
}
# TEST regulation rule C2.TEST1: feature test_attendance, role participant -> 2 points of C2.
ATTEND_TAGGER_ANSWER = {
    "evidence": ["Buổi sinh hoạt công dân E2E, sinh viên tham dự điểm danh tại chỗ"],
    "features": ["test_attendance"],
    "organizer_level": "faculty",
}


def test_step8_attended_estimate_then_official_result_confirms(
    pipeline_on_test_db: None,  # first: the clock is frozen before the student registers
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    freeze_now: Callable[..., datetime],
    active_test_regulation: None,
) -> None:
    """Spec step 8: planned -> the ĐRL estimate is only "Tiềm năng"; marked attended (after the
    start) -> "Dự kiến", still 0 confirmed; the official result is entered -> "Đã xác nhận" with
    the official points, and the estimate of that activity is no longer counted."""
    FakeLLM.register(
        LLMPurpose.EXTRACTION,
        lambda r: "Buổi sinh hoạt công dân E2E" in r.user_content,
        ATTEND_ANSWER,
    )
    FakeLLM.register(
        LLMPurpose.DRL_TAGGER,
        lambda r: "Buổi sinh hoạt công dân E2E" in r.user_content,
        ATTEND_TAGGER_ANSWER,
    )
    email = "sv.step8@example.com"
    uid = make_user(email)
    client = login_as(email)
    raw_id = submit_text(client, csrf_for, ATTEND_TEXT)
    with session_factory() as db:
        activity_id = (
            ingestion_service.get_submission(db, uid, UUID(raw_id)).outcomes[0].activity_id
        )
    assert activity_id is not None
    term_id = UUID(dashboard_term_id(client))

    def totals() -> tuple[float, tuple[float, float], tuple[float, float], float]:
        """(confirmed, expected min-max, potential min-max, C2 confirmed) of the dashboard."""
        with session_factory() as db:
            s = drl_service.get_score_summary(db, uid, term_id)
        c2 = next(c.confirmed for c in s.categories if c.code == "C2")
        return (
            s.total_confirmed,
            (s.total_expected_min, s.total_expected_max),
            (s.total_potential_min, s.total_potential_max),
            c2,
        )

    def move(to_status: ParticipationStatus, **extra: object) -> httpx.Response:
        return client.post(
            f"/tracker/{participation_id}/transition",
            headers={"HX-Request": "true"},  # errors are shown in place only for HTMX requests
            data={"csrf_token": csrf_for(client), "to_status": to_status.value, **extra},
        )

    client.post(f"/tracker/track/{activity_id}", data={"csrf_token": csrf_for(client)})
    with session_factory() as db:
        participation_id = db.scalar(
            select(Participation.id).where(
                Participation.user_id == uid, Participation.activity_id == activity_id
            )
        )
    assert participation_id is not None
    assert move(ParticipationStatus.PLANNED).status_code == 200
    assert totals() == (0, (0, 0), (2, 2), 0)  # planned: only the potential counts it

    early = move(ParticipationStatus.ATTENDED)
    assert early.status_code == 409
    assert "sau khi buổi hoạt động bắt đầu" in early.text

    # The activity day; the session cookie does not live that long, so log in again.
    freeze_now("2026-12-10T08:30:00+07:00")
    client = login_as(email)
    assert move(ParticipationStatus.ATTENDED).status_code == 200
    assert totals() == (0, (2, 2), (2, 2), 0)  # attended: an estimate, never "confirmed"
    dashboard = client.get("/dashboard").text
    assert "Đã xác nhận" in dashboard and "Dự kiến" in dashboard
    assert "data-score-gap" not in dashboard and "data-score-note" not in dashboard

    no_points = move(ParticipationStatus.CONFIRMED)
    assert no_points.status_code == 422  # the official result is required
    confirmed = move(ParticipationStatus.CONFIRMED, official_category="C2", official_points="3")
    assert confirmed.status_code == 200, confirmed.text
    with session_factory() as db:
        status = db.scalar(select(Participation.status).where(Participation.id == participation_id))
    assert status == ParticipationStatus.CONFIRMED
    assert totals() == (3, (3, 3), (3, 3), 3)  # the official 3 replaces the estimate 2
    assert "3 / 100" in client.get("/dashboard").text


def test_step5_facebook_url_is_refused_and_the_text_form_is_offered(
    student: TestClient, csrf_for: Callable[[TestClient], str]
) -> None:
    """Spec step 5: a Facebook URL is not read (NG-1); the student is asked to paste the text."""
    response = student.post(
        "/submit/url",
        data={"csrf_token": csrf_for(student), "url": "https://www.facebook.com/fit.hcmus/posts/1"},
    )
    assert response.status_code == 422
    assert 'name="text"' in response.text  # the paste-text form is on the page
    assert "facebook.com/fit.hcmus/posts/1" in response.text  # the URL is kept for the student


# --- step 6: recommendations + Google Calendar conflict (M7) -----------------------------------

SATURDAY_TEXT = (
    "Đoàn trường tổ chức Ngày hội Hiến máu Thứ Bảy E2E lúc 08:00 đến 10:30 ngày "
    "05/12/2026 tại sân trường cơ sở Nguyễn Văn Cừ."
)
SATURDAY_ANSWER = {
    "is_activity": True,
    "detection_reason": "Thông báo ngày hội hiến máu có ngày, giờ và địa điểm.",
    "activities": [
        llm_activity(
            title="Ngày hội Hiến máu Thứ Bảy E2E",
            summary="Hiến máu tình nguyện cuối tuần.",
            organizer="Đoàn trường",
            format="offline",
            location_text="Sân trường, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="2026-12-05T08:00",
            overall_end="2026-12-05T10:30",
            activity_tags=["blood_donation"],
            field_evidence={
                "title": "Ngày hội Hiến máu Thứ Bảy E2E",
                "overall_start": "lúc 08:00 đến 10:30 ngày 05/12/2026",
                "location_text": "Sân trường, cơ sở Nguyễn Văn Cừ",
            },
        )
    ],
}


def test_step1_google_calendar_connect(
    freeze_now: Callable[..., datetime],
    make_client: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
) -> None:
    """Spec step 1 (Google Calendar, M7): connect (fake) at /calendar/settings, month view on /calendar, disconnect clears rows."""
    freeze_now()
    client = make_client()
    register(client, csrf_for, "sv.cal.e2e@example.com")
    uid = user_id(session_factory, "sv.cal.e2e@example.com")
    connect_resp = client.post(
        "/calendar/connect", data={"csrf_token": csrf_for(client), "next": "/calendar/settings"}
    )
    assert connect_resp.status_code == 303
    assert "/calendar/oauth/callback" in connect_resp.headers["location"]
    callback_url = urlsplit(connect_resp.headers["location"])
    cb_resp = client.get(f"{callback_url.path}?{callback_url.query}")
    assert cb_resp.status_code == 303
    assert cb_resp.headers["location"].startswith("/calendar/settings")

    page = client.get("/calendar/settings")
    assert page.status_code == 200
    assert "Đang hoạt động" in page.text
    assert "Lịch Google" in page.text
    assert 'href="/calendar"' in page.text

    month_page = client.get("/calendar?month=2026-12")
    assert month_page.status_code == 200
    assert "Lịch hoạt động" in month_page.text
    assert "Tháng 12 / 2026" in month_page.text
    assert 'href="/calendar/settings?next=/calendar%3Fmonth%3D2026-12' in month_page.text

    with session_factory() as db:
        conn = db.get(CalendarConnection, uid)
        intervals = db.scalars(
            select(CalendarBusyInterval).where(CalendarBusyInterval.user_id == uid)
        ).all()
        assert conn is not None
        assert b"fake-refresh-token" not in conn.encrypted_refresh_token
        assert len(intervals) > 0

    disc = client.post("/calendar/disconnect", data={"csrf_token": csrf_for(client)})
    assert disc.status_code == 303
    assert disc.headers["location"] == "/calendar/settings?notice=disconnected"
    with session_factory() as db:
        assert db.get(CalendarConnection, uid) is None
        assert (
            db.scalars(
                select(CalendarBusyInterval).where(CalendarBusyInterval.user_id == uid)
            ).all()
            == []
        )


def test_calendar_month_view_flow(
    pipeline_on_test_db: None,  # first: the clock is frozen before the student registers
    student: TestClient,
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    active_test_regulation: None,
) -> None:
    """Plan 5 F7: tracked pill, month navigation, the "all" layer, the activity modal with its
    .ics download, then a (fake) Google connection that adds "Bận" pills to the month."""
    uid = user_id(session_factory, "sv.e2e@example.com")
    raw_id = submit_text(student, csrf_for, COMPLETE_TEXT)
    with session_factory() as db:
        activity_id = (
            ingestion_service.get_submission(db, uid, UUID(raw_id)).outcomes[0].activity_id
        )
    student.post(f"/tracker/track/{activity_id}", data={"csrf_token": csrf_for(student)})

    def pills(url: str, selector: str) -> list:
        response = student.get(url)
        assert response.status_code == 200, response.text
        return BeautifulSoup(response.text, "html.parser").select(selector)

    tracked = f'[data-date="2026-12-10"] [data-activity-id="{activity_id}"][data-layer="tracked"]'
    assert pills("/calendar?month=2026-12", tracked)
    assert not pills("/calendar?month=2027-01", f'[data-activity-id="{activity_id}"]')
    assert pills("/calendar?month=2026-12", tracked)
    assert pills("/calendar?month=2026-12&layers=all", '[data-layer="all"]')

    modal = student.get(f"/calendar/modal/activity/{activity_id}", headers={"HX-Request": "true"})
    assert modal.status_code == 200
    ics_url = f"/activities/{activity_id}/calendar.ics"
    assert ics_url in modal.text
    ics_resp = student.get(ics_url)
    assert ics_resp.status_code == 200
    assert "text/calendar" in ics_resp.headers["content-type"]

    assert not pills("/calendar?month=2026-12", '[data-layer="busy"]')
    connect_resp = student.post(
        "/calendar/connect", data={"csrf_token": csrf_for(student), "next": "/calendar/settings"}
    )
    assert connect_resp.status_code == 303
    callback_url = urlsplit(connect_resp.headers["location"])
    cb_resp = student.get(f"{callback_url.path}?{callback_url.query}")
    assert cb_resp.status_code == 303
    assert cb_resp.headers["location"].startswith("/calendar/settings?notice=")
    assert pills("/calendar?month=2026-12", '[data-layer="busy"]')


def test_step6_recommendations_with_calendar_conflict(
    pipeline_on_test_db: None,
    make_client: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
    session_factory: sessionmaker[Session],
    active_test_regulation: None,
) -> None:
    """Spec step 6 (S9): ranked recommendations with reasons, Google Calendar conflict flagged, hide persists."""
    FakeLLM.register(
        LLMPurpose.EXTRACTION,
        lambda r: "Hiến máu Thứ Bảy E2E" in r.user_content,
        SATURDAY_ANSWER,
    )

    client = make_client()
    register(client, csrf_for, "sv.rec.e2e@example.com")
    uid = user_id(session_factory, "sv.rec.e2e@example.com")

    # Complete onboarding so GET / shows home page cleanly too.
    token = csrf_for(client)
    assert (
        client.post(
            "/onboarding/1",
            data={
                "csrf_token": token,
                "faculty_code": "cntt",
                "preferred_campus_codes": ["nvc"],
                "interest_tags": ["career"],
            },
        ).status_code
        == 303
    )
    assert client.post("/onboarding/2", data={"csrf_token": token}).status_code == 303
    assert client.post("/onboarding/3", data={"csrf_token": token}).status_code == 303

    # Connect Google Calendar (fake fixture puts busy block every Saturday 07:00-12:00 VN).
    connect_resp = client.post(
        "/calendar/connect", data={"csrf_token": csrf_for(client), "next": "/calendar/settings"}
    )
    assert connect_resp.status_code == 303
    callback_url = urlsplit(connect_resp.headers["location"])
    assert client.get(f"{callback_url.path}?{callback_url.query}").status_code == 303

    # Publish one non-conflicting weekday activity and one Saturday-morning conflicting activity.
    raw_ok = submit_text(client, csrf_for, COMPLETE_TEXT)
    raw_conflict = submit_text(client, csrf_for, SATURDAY_TEXT)
    with session_factory() as db:
        ok_id = ingestion_service.get_submission(db, uid, UUID(raw_ok)).outcomes[0].activity_id
        conflict_id = (
            ingestion_service.get_submission(db, uid, UUID(raw_conflict)).outcomes[0].activity_id
        )
    assert ok_id is not None and conflict_id is not None

    cal_page = client.get("/calendar?month=2026-12")
    assert cal_page.status_code == 200
    assert "Tháng 12 / 2026" in cal_page.text
    assert "Bận" in cal_page.text
    assert "Ngày hội Hiến máu Thứ Bảy E2E" in cal_page.text

    day_page = client.get("/calendar/day/2026-12-05")
    assert day_page.status_code == 200
    assert "Lịch Google" in day_page.text
    assert "Ngày hội Hiến máu Thứ Bảy E2E" in day_page.text

    modal_page = client.get(f"/calendar/modal/activity/{conflict_id}")
    assert modal_page.status_code == 200
    assert "Trùng lịch" in modal_page.text
    assert f'action="/tracker/track/{conflict_id}"' in modal_page.text

    rec_page = client.get("/recommendations")
    assert rec_page.status_code == 200
    assert "Hoạt động gợi ý cho bạn" in rec_page.text
    assert "Hội thảo Kỹ năng phỏng vấn E2E" in rec_page.text
    assert "Ngày hội Hiến máu Thứ Bảy E2E" in rec_page.text
    assert "Trùng lịch" in rec_page.text
    assert "Lịch Google" in rec_page.text
    assert rec_page.text.index("Hội thảo Kỹ năng phỏng vấn E2E") < rec_page.text.index(
        "Ngày hội Hiến máu Thứ Bảy E2E"
    )

    partial = client.get(f"/partials/for-me/{conflict_id}", headers={"HX-Request": "true"})
    assert partial.status_code == 200
    assert "<html" not in partial.text
    assert "Điều kiện tham gia" in partial.text
    # The activity page has a separate schedule section for conflicts.
    conflict = client.get(f"/partials/conflict/{conflict_id}", headers={"HX-Request": "true"})
    assert conflict.status_code == 200
    assert "Trùng lịch" in conflict.text and "Lịch Google" in conflict.text

    hidden = client.post(
        "/recommendations/hide",
        data={"csrf_token": csrf_for(client), "activity_id": str(conflict_id)},
    )
    assert hidden.status_code == 303
    after_hide = client.get("/recommendations")
    assert after_hide.status_code == 200
    assert "Ngày hội Hiến máu Thứ Bảy E2E" not in after_hide.text

    home = client.get("/")
    assert home.status_code == 200
    assert "Trang chủ" in home.text
    assert "Hội thảo Kỹ năng phỏng vấn E2E" in home.text


def test_step8_required_pages_are_wired(student: TestClient) -> None:
    """Readiness check for the dashboard and catalogue required by step 8."""
    assert student.get("/dashboard").status_code == 200
    assert student.get("/activities").status_code == 200
