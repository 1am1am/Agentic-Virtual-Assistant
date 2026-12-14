"""Render, XSS, route and authorization tests for M9 web pages and partials (T9.1, T9.5–T9.8).

Owner: M9 | Layer: L5 (test)
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §9; Frontend_and_User_Interface.md §9
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from app.contracts.activity import ActivityDTO, FieldConflict
from app.contracts.common import CurrentUser, Suggestion, UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    FetchStatus,
    PipelineOutcomeKind,
    RawStatus,
    TaskStatus,
    UncertaintyCode,
    ValueSource,
    VerificationTaskType,
)
from app.contracts.extraction import EligibilityConstraints
from app.contracts.ingestion import PipelineOutcome, SubmissionDTO
from app.contracts.verification import ConfirmationView
from app.core.middleware import RequestContextMiddleware, register_error_handlers
from app.core.security import SessionData
from app.models.ingestion import RawAnnouncement
from app.models.verification import VerificationTask
from app.modules.ingestion import web as ingestion_web
from app.modules.verification import web as verification_web
from tests.unit.verification.test_tasks_forms_feedback_jobs import (
    FakeVerificationSession,
)

_TEMPLATES_ROOT = Path(__file__).resolve().parents[3] / "app" / "web" / "templates"


class CombinedFakeSession(FakeVerificationSession):
    def __init__(self) -> None:
        super().__init__()
        self.raws: list[RawAnnouncement] = []

    def begin_nested(self) -> Any:
        from tests.unit.ingestion.test_pipeline_and_service import FakeNestedTx

        return FakeNestedTx(self)  # type: ignore[arg-type]

    def add(self, obj: Any) -> None:
        if isinstance(obj, RawAnnouncement) and obj not in self.raws:
            self.raws.append(obj)
        else:
            super().add(obj)

    def scalars(self, stmt: Any) -> Any:
        sql_str = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        if "FROM raw_announcements" in sql_str:
            rows = list(self.raws)
            for k, v in params.items():
                if "id" in k and isinstance(v, UUID):
                    rows = [r for r in rows if r.id == v]
                elif "content_hash" in k:
                    rows = [r for r in rows if r.content_hash == v]
                elif "status" in k:
                    rows = [r for r in rows if r.status == v]
                elif "extraction_prompt_version" in k:
                    rows = [r for r in rows if r.extraction_prompt_version == v]
            from tests.unit.ingestion.test_pipeline_and_service import FakeScalarResult

            return FakeScalarResult(rows)
        return super().scalars(stmt)


def _build_test_app(
    session: CombinedFakeSession,
    current_user: CurrentUser,
) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)

    def test_user(request: Request) -> CurrentUser:
        request.state.session = SessionData(csrf="test-form-csrf", user_id=current_user.id)
        return current_user

    app.include_router(ingestion_web.router)
    app.include_router(verification_web.router)
    app.dependency_overrides[ingestion_web.get_db_dep] = lambda: session
    app.dependency_overrides[ingestion_web.require_user_dep] = test_user
    app.dependency_overrides[verification_web.get_db_dep] = lambda: session
    app.dependency_overrides[verification_web.require_user_dep] = test_user
    return app


@pytest.mark.parametrize("path", ["/confirm", "/reports", "/partials/feedback", "/submissions"])
@pytest.mark.parametrize("htmx", [False, True])
def test_missing_m9_resource_uses_shared_error_page(
    path: str, htmx: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.errors import NotFoundError

    def missing(*args: object, **kwargs: object) -> None:
        raise NotFoundError("Không tìm thấy nội dung.")

    monkeypatch.setattr(verification_web.verification_service, "get_confirmation_view", missing)
    monkeypatch.setattr(verification_web.verification_service, "get_feedback_summary", missing)
    user = CurrentUser(id=uuid4(), email="viewer@example.test", display_name="Viewer")
    client = TestClient(_build_test_app(CombinedFakeSession(), user))
    response = client.get(f"{path}/{uuid4()}", headers={"HX-Request": "true"} if htmx else {})
    assert response.status_code == 404
    html = BeautifulSoup(response.text, "html.parser")
    assert "Mã yêu cầu:" in html.get_text()
    if htmx:
        assert html.select_one(".error-message")
        assert html.find("nav") is None
    else:
        assert html.find("nav")
        assert html.find("a", string="Về trang chủ")


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_closed_confirmation_uses_shared_error_page(
    method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.errors import TaskClosedError

    def closed(*args: object, **kwargs: object) -> None:
        raise TaskClosedError("Yêu cầu kiểm thử đã đóng.")

    monkeypatch.setattr(verification_web.verification_service, "get_confirmation_view", closed)
    user = CurrentUser(id=uuid4(), email="owner@example.test", display_name="Owner")
    client = TestClient(_build_test_app(CombinedFakeSession(), user))
    response = client.request(method, f"/confirm/{uuid4()}")
    assert response.status_code == 409
    assert "Yêu cầu kiểm thử đã đóng." in response.text
    assert "Mã yêu cầu:" in response.text
    assert BeautifulSoup(response.text, "html.parser").find("nav")


def test_no_m9_template_uses_unsafe_jinja_filter() -> None:
    """Security rule (AGENTS.md §5, Frontend §5): never use `|safe` on any M9 template."""
    m9_template_files = [
        *(_TEMPLATES_ROOT / "ingestion").glob("*.html"),
        *(_TEMPLATES_ROOT / "verification").glob("*.html"),
        _TEMPLATES_ROOT / "components" / "activity_form.html",
        _TEMPLATES_ROOT / "components" / "feedback_panel.html",
        _TEMPLATES_ROOT / "components" / "open_tasks.html",
    ]
    assert (
        len(m9_template_files) == 15
    )  # + ingestion/{sources,submissions}.html, verification/{_diff,closed}.html
    for path in m9_template_files:
        content = path.read_text(encoding="utf-8")
        assert "|safe" not in content and "| safe" not in content, f"Unsafe filter in {path}"


def test_every_m9_post_form_carries_csrf_field_and_no_fake_user_fallback() -> None:
    """Every POST form in M9 templates carries a CSRF field, and M9 routers use shared templates + real auth deps."""
    import re

    from app.core.deps import get_db, require_user
    from app.core.templating import templates

    assert ingestion_web.templates is templates
    assert verification_web.templates is templates
    assert ingestion_web.require_user_dep is require_user
    assert verification_web.require_user_dep is require_user
    assert ingestion_web.get_db_dep is get_db
    assert verification_web.get_db_dep is get_db
    assert not hasattr(ingestion_web, "_fallback_require_user")
    assert not hasattr(verification_web, "_fallback_require_user")

    m9_template_files = [
        *(_TEMPLATES_ROOT / "ingestion").glob("*.html"),
        *(_TEMPLATES_ROOT / "verification").glob("*.html"),
        _TEMPLATES_ROOT / "components" / "activity_form.html",
        _TEMPLATES_ROOT / "components" / "feedback_panel.html",
        _TEMPLATES_ROOT / "components" / "open_tasks.html",
    ]
    form_pattern = re.compile(
        r"<form\b[^>]*method=[\"']post[\"'][^>]*>(.*?)</form>", re.DOTALL | re.IGNORECASE
    )
    total_post_forms = 0
    for path in m9_template_files:
        content = path.read_text(encoding="utf-8")
        for match in form_pattern.finditer(content):
            total_post_forms += 1
            body = match.group(1)
            assert "csrf_token" in body, f"POST form in {path.name} is missing csrf_token input"
    assert total_post_forms == 15  # shared form plus pasting text and retrying failed URL (#46)


def test_m9_submit_smoke_with_shared_templates_and_csrf_protection() -> None:
    """Smoke test: GET /submit renders shared base.html + csrf_token, POST /submit/text passes csrf_protect."""
    import re

    from app.config import Settings
    from app.core.deps import csrf_protect, require_user
    from app.core.middleware import register_error_handlers
    from app.core.security import issue_session

    session = CombinedFakeSession()
    user = CurrentUser(id=uuid4(), email="sv@hcmus.edu.vn", display_name="SV")
    settings = Settings(
        _env_file=None,
        secret_key="test-secret-key-at-least-16-chars",  # type: ignore[arg-type]
    )

    app = FastAPI(dependencies=[Depends(csrf_protect)])
    app.state.settings = settings
    register_error_handlers(app)
    app.include_router(ingestion_web.router, dependencies=[Depends(require_user)])
    app.include_router(verification_web.router, dependencies=[Depends(require_user)])
    app.dependency_overrides[ingestion_web.get_db_dep] = lambda: session
    app.dependency_overrides[require_user] = lambda: user

    @app.get("/_init_session")
    def _init_session() -> HTMLResponse:
        resp = HTMLResponse("ok")
        issue_session(resp, settings, user_id=user.id)
        return resp

    client = TestClient(app, base_url="http://localhost:8000")
    assert client.get("/_init_session").status_code == 200

    get_resp = client.get("/submit")
    assert get_resp.status_code == 200
    token_match = re.search(r'name="csrf_token"\s+value="([^"]+)"', get_resp.text)
    assert token_match is not None and len(token_match.group(1)) >= 32
    assert 'href="/submissions" aria-current="page"' in get_resp.text
    assert "Gửi thông báo hoạt động" in get_resp.text

    # POST without CSRF token -> rejected with 422 by csrf_protect
    bad_post = client.post(
        "/submit/text",
        data={"text": "Thông báo hội thảo Khoa CNTT ngày 28/11/2026 tại Hội trường I."},
        follow_redirects=False,
    )
    assert bad_post.status_code == 422

    # POST with the extracted CSRF token -> succeeds (303 redirect to /submissions/{id})
    good_post = client.post(
        "/submit/text",
        data={
            "csrf_token": token_match.group(1),
            "text": "Thông báo hội thảo Khoa CNTT ngày 28/11/2026 tại Hội trường I.",
        },
        follow_redirects=False,
    )
    assert good_post.status_code == 303
    assert good_post.headers["location"].startswith("/submissions/")


def test_submit_and_status_polling_routes_and_unsupported_domain_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ingestion_web._catalog_service, "submission_posts", lambda *args, **kwargs: []
    )
    session = CombinedFakeSession()
    user = CurrentUser(id=uuid4(), email="sv@hcmus.edu.vn", display_name="SV")
    app = _build_test_app(session, user)
    client = TestClient(app)

    # GET /submit
    resp = client.get("/submit")
    assert resp.status_code == 200
    assert "Dán nội dung" in resp.text
    assert "Đường dẫn" in resp.text

    assert 'name="source_url"' in resp.text and 'name="text"' in resp.text
    assert 'class="submit-tabs"' not in resp.text
    empty = client.post("/submit/text", data={"source_url": "", "text": "  "})
    assert empty.status_code == 422
    assert "Hãy nhập đường dẫn" in empty.text
    link = "https://www.facebook.com/VNUHCM.US/posts/999"
    fallback = client.post("/submit/text", data={"source_url": link, "text": " "})
    assert fallback.status_code == 422 and link in fallback.text
    assert "không hỗ trợ đọc tự động" in fallback.text
    both = client.post(
        "/submit/text",
        data={"source_url": link, "text": "Hội thảo Khoa CNTT ngày 28/11/2026 tại Hội trường I."},
        follow_redirects=False,
    )
    assert both.status_code == 303 and both.headers["location"].startswith("/submissions/")

    # POST /submit/text too short -> 422
    resp_short = client.post("/submit/text", data={"text": "Ngắn"})
    assert resp_short.status_code == 422
    assert "quá ngắn" in resp_short.text

    # POST /submit/url with Facebook unsupported domain -> 422 + message + pre-filled URL
    resp_fb = client.post(
        "/submit/url",
        data={"url": "https://www.facebook.com/VNUHCM.US/posts/999"},
    )
    assert resp_fb.status_code == 422
    assert "không hỗ trợ đọc tự động" in resp_fb.text
    assert "https://www.facebook.com/VNUHCM.US/posts/999" in resp_fb.text

    failed_links = [r for r in session.raws if r.fetch_status == FetchStatus.UNSUPPORTED]
    assert len(failed_links) == 2
    history = client.get("/submissions")
    assert "Cần bổ sung nội dung" in history.text
    assert "1 lần gửi trước" in history.text
    for failed in failed_links:
        assert f'href="/submissions/{failed.id}"' in history.text
    recovery = client.get(f"/submissions/{failed_links[0].id}")
    assert "Bổ sung nội dung" in recovery.text
    assert 'name="source_url"' in recovery.text and link in recovery.text
    assert 'name="text"' in recovery.text and 'action="/submit/text"' in recovery.text
    assert f"/submissions/{failed_links[0].id}/retry" not in recovery.text

    # Status partial while processing has hx-trigger="every 2s"; once done, drops trigger
    raw_id = uuid4()
    sub_processing = SubmissionDTO(
        raw_announcement_id=raw_id,
        status=RawStatus.PROCESSING,
        fetch_status=FetchStatus.NOT_APPLICABLE,
        fetch_error_vi=None,
        outcomes=[],
    )
    html_proc = ingestion_web.render_template(
        "ingestion/status_partial.html", {"submission": sub_processing}
    ).body.decode("utf-8")
    assert 'hx-trigger="every 2s"' in html_proc

    sub_done = SubmissionDTO(
        raw_announcement_id=raw_id,
        status=RawStatus.DONE,
        fetch_status=FetchStatus.NOT_APPLICABLE,
        fetch_error_vi=None,
        outcomes=[
            PipelineOutcome(
                kind=PipelineOutcomeKind.NEEDS_CONFIRMATION,
                activity_id=uuid4(),
                message_vi="Cần kiểm tra",
            )
        ],
    )
    html_done = ingestion_web.render_template(
        "ingestion/status_partial.html", {"submission": sub_done}
    ).body.decode("utf-8")
    assert 'hx-trigger="every 2s"' not in html_done
    assert "Kiểm tra thông tin" in html_done


def test_confirmation_report_and_xss_escaping_and_authz_404(
    monkeypatch: Any,
) -> None:
    session = CombinedFakeSession()
    submitter = CurrentUser(id=uuid4(), email="sub@hcmus.edu.vn", display_name="Sub")
    other_user = CurrentUser(id=uuid4(), email="other@hcmus.edu.vn", display_name="Other")
    activity_id = uuid4()
    raw_id = uuid4()
    now = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)

    xss_title = "<script>alert(1)</script> Hội thảo AI"
    uf = [
        UncertainField(
            field=ActivityField.START,
            code=UncertaintyCode.YEAR_INFERRED,
            message_vi="Năm được suy đoán là 2026",
        )
    ]
    pending_act = ActivityDTO(
        id=activity_id,
        title=xss_title,
        summary="Mô tả",
        organizer="Khoa CNTT",
        format=ActivityFormat.OFFLINE,
        campus_code="CS1",
        start_at=now + timedelta(days=3),
        start_has_time=True,
        end_at=now + timedelta(days=3, hours=2),
        registration_deadline=None,
        tags=[],
        status=ActivityStatus.PENDING_CONFIRMATION,
        overall_basis=None,
        location_text="Hội trường I",
        online_platform=None,
        sessions=[],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url=None,
        eligibility=EligibilityConstraints(),
        roles_offered=[],
        required_evidence=None,
        explicit_drl=[],
        confidence_level=ConfidenceLevel.MEDIUM,
        missing_fields=[],
        warnings=[],
        uncertain_fields=uf,
        year_inferred=True,
        field_evidence={},
        field_sources={ActivityField.TITLE: ValueSource.AI},
        created_by=submitter.id,
        confirmed_by=None,
        confirmed_at=None,
        canonical_url=None,
        source_urls=[],
        created_at=now,
        updated_at=now,
    )

    session.add(
        RawAnnouncement(
            id=raw_id,
            input_type="text",
            submitted_by=submitter.id,
            url=None,
            raw_text="Văn bản gốc <script>alert(2)</script> thông báo hội thảo.",
            content_hash="h1",
            reference_date=date(2026, 11, 19),
            extraction_prompt_version="extraction/v1",
            fetch_status=FetchStatus.NOT_APPLICABLE.value,
            fetch_error=None,
            status=RawStatus.DONE.value,
            outcome=[],
        )
    )
    task = VerificationTask(
        id=uuid4(),
        type=VerificationTaskType.UNCERTAIN_FIELDS.value,
        user_id=submitter.id,
        activity_id=activity_id,
        candidate_activity_id=None,
        raw_announcement_id=raw_id,
        payload={"uncertain_fields": [u.model_dump(mode="json") for u in uf]},
        status=TaskStatus.OPEN.value,
        answer=None,
        answered_at=None,
        created_at=now,
        expires_at=now + timedelta(days=14),
    )
    session.add(task)

    report_task = VerificationTask(
        id=uuid4(),
        type=VerificationTaskType.REPORT_RESOLUTION.value,
        user_id=submitter.id,
        activity_id=activity_id,
        candidate_activity_id=None,
        raw_announcement_id=None,
        payload={
            "report_field": ActivityField.LOCATION.value,
            "suggestions": [
                Suggestion(value="Phòng I.24 <script>alert(3)</script>", users=2).model_dump(
                    mode="json"
                )
            ],
        },
        status=TaskStatus.OPEN.value,
        answer=None,
        answered_at=None,
        created_at=now,
        expires_at=now + timedelta(days=14),
    )
    session.add(report_task)

    monkeypatch.setattr(
        verification_web._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: pending_act,
    )
    monkeypatch.setattr(
        verification_web._catalog_service,
        "publish_activity",
        lambda _db, _actor, _aid, _edit, _conf: pending_act.model_copy(
            update={"status": ActivityStatus.PUBLISHED}
        ),
    )

    # 1. Submitter views confirmation screen -> 200, XSS payload escaped!
    sub_client = TestClient(_build_test_app(session, submitter))
    resp_confirm = sub_client.get(f"/confirm/{activity_id}")
    assert resp_confirm.status_code == 200
    assert "<script>alert(1)</script>" not in resp_confirm.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp_confirm.text
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in resp_confirm.text
    assert "Cần kiểm tra" in resp_confirm.text

    # 2. Submitter submits confirmation WITHOUT confirming highlighted `start` -> 422
    resp_unconfirmed = sub_client.post(
        f"/confirm/{activity_id}",
        data={"is_activity": "true", "title": xss_title},
        follow_redirects=False,
    )
    assert resp_unconfirmed.status_code == 422
    assert "Vui lòng kiểm tra các mục được tô sáng" in resp_unconfirmed.text

    # 3. Submitter views `/partials/open-tasks` and `/reports/{task_id}` -> 200, XSS escaped
    resp_open = sub_client.get("/partials/open-tasks")
    assert resp_open.status_code == 200
    assert "Bạn có 2 hoạt động cần kiểm tra" in resp_open.text

    resp_rep = sub_client.get(f"/reports/{report_task.id}")
    assert resp_rep.status_code == 200
    assert "<script>alert(3)</script>" not in resp_rep.text
    assert "&lt;script&gt;alert(3)&lt;/script&gt;" in resp_rep.text

    # 4. Another user views submitter's confirmation or report page -> 404 (Authz rule M09 §9)
    other_client = TestClient(_build_test_app(session, other_user))
    assert other_client.get(f"/confirm/{activity_id}").status_code == 404
    assert other_client.get(f"/reports/{report_task.id}").status_code == 404
    assert other_client.get(f"/submissions/{raw_id}").status_code == 404


@pytest.mark.parametrize(
    ("start_iso", "has_time", "expected"),
    [
        ("2026-12-11T02:00:00Z", True, "11/12/2026 · 09:00–12:00"),
        ("2026-12-10T17:00:00Z", False, "11/12/2026 · Chưa rõ giờ"),
        (None, False, "Chưa rõ thời gian"),
    ],
)
def test_duplicate_comparison_shows_both_schedules(
    fixture_activities: dict[str, ActivityDTO],
    start_iso: str | None,
    has_time: bool,
    expected: str,
) -> None:
    original = fixture_activities["single_offline"].model_copy(
        update={
            "start_at": datetime(2026, 12, 10, 1, tzinfo=UTC),
            "end_at": datetime(2026, 12, 10, 4, tzinfo=UTC),
        }
    )
    start_at = datetime.fromisoformat(start_iso) if start_iso else None
    submitted = original.model_copy(
        update={
            "id": uuid4(),
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "start_at": start_at,
            "start_has_time": has_time,
            "end_at": start_at + timedelta(hours=3) if start_at and has_time else None,
        }
    )
    view = ConfirmationView(
        activity=submitted, source_text=None, source_url=None, tasks=[], candidate=original
    )
    page = verification_web.render_template("verification/confirm.html", {"view": view})
    box = BeautifulSoup(page.body, "html.parser").select_one(".duplicate-comparison-box")
    assert box is not None
    comparison = box.select_one(".duplicate-side-by-side")
    assert comparison is not None
    existing_card = comparison.select_one(".candidate-card")
    submitted_card = comparison.select_one(".pending-card")
    assert existing_card is not None and submitted_card is not None
    # Identical title is shown once above the comparison cards (Fix D)
    shared_title = box.select_one(".dup-shared-title")
    assert shared_title is not None and shared_title.get_text(strip=True) == original.title
    assert original.title not in existing_card.get_text(" ", strip=True)
    assert original.title not in submitted_card.get_text(" ", strip=True)
    assert "10/12/2026 · 08:00–11:00" in existing_card.get_text(" ", strip=True)
    assert expected in submitted_card.get_text(" ", strip=True)
    if not has_time:
        assert "00:00" not in submitted_card.get_text(" ", strip=True)


def test_conflict_template_renders_existing_vs_new_options() -> None:
    now = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)
    aid = uuid4()
    uid = uuid4()
    act = ActivityDTO(
        id=aid,
        title="Hội thảo AI",
        summary=None,
        organizer="Khoa CNTT",
        format=ActivityFormat.OFFLINE,
        campus_code="CS1",
        start_at=now,
        start_has_time=True,
        end_at=now + timedelta(hours=2),
        registration_deadline=None,
        tags=[],
        status=ActivityStatus.PUBLISHED,
        overall_basis=None,
        location_text="Phòng I.23",
        online_platform=None,
        sessions=[],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url=None,
        eligibility=EligibilityConstraints(),
        roles_offered=[],
        required_evidence=None,
        explicit_drl=[],
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        year_inferred=False,
        field_evidence={},
        field_sources={},
        created_by=uid,
        confirmed_by=uid,
        confirmed_at=now,
        canonical_url=None,
        source_urls=[],
        created_at=now,
        updated_at=now,
    )
    from app.contracts.verification import (
        VerificationPayload,
        VerificationTaskDTO,
    )

    view = ConfirmationView(
        activity=act,
        source_text="Thông báo đổi sang Hội trường I",
        source_url=None,
        tasks=[
            VerificationTaskDTO(
                id=uuid4(),
                type=VerificationTaskType.CONFLICTING_UPDATE,
                user_id=uid,
                activity_id=aid,
                candidate_activity_id=None,
                raw_announcement_id=None,
                payload=VerificationPayload(
                    conflicts=[
                        FieldConflict(
                            field=ActivityField.LOCATION,
                            existing="Phòng I.23",
                            new="Hội trường I",
                            existing_source=ValueSource.USER,
                            existing_display_vi="Phòng I.23",
                            new_display_vi="Hội trường I",
                        )
                    ],
                    cancellation=False,
                ),
                status=TaskStatus.OPEN,
                created_at=now,
                expires_at=now + timedelta(days=14),
            )
        ],
        candidate=None,
    )
    html = ingestion_web.render_template(
        "verification/conflict.html",
        {
            "view": view,
            "field_labels": {ActivityField.LOCATION: "Địa điểm"},
            "form_values": {"choice_location": "new"},
            "field_errors": {"location": "Kiểm tra lại địa điểm."},
        },
    ).body.decode("utf-8")
    assert "Phòng I.23" in html
    assert "Hội trường I" in html
    form = BeautifulSoup(html, "html.parser")
    assert form.select_one('input[name="choice_location"][value="new"][checked]')
    assert (
        "Kiểm tra lại địa điểm." in form.select_one('[data-conflict-field="location"]').get_text()
    )


def test_submitter_edit_form_submit_label_and_single_field_edit_vn_time(
    fixture_activities: dict[str, ActivityDTO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.verification.forms import build_single_field_edit

    user = CurrentUser(id=uuid4(), email="sub@hcmus.edu.vn", display_name="Sub")
    activity = fixture_activities["single_offline"].model_copy(
        update={
            "id": uuid4(),
            "created_by": user.id,
            "start_at": datetime(2026, 12, 8, 17, 0, tzinfo=UTC),
            "start_has_time": False,
        }
    )
    monkeypatch.setattr(
        verification_web._catalog_service,
        "get_activity",
        lambda _db, _aid, *, viewer_user_id=None: activity,
    )
    client = TestClient(_build_test_app(CombinedFakeSession(), user))

    edit_page = client.get(f"/activities/{activity.id}/edit")
    assert edit_page.status_code == 200
    soup = BeautifulSoup(edit_page.text, "html.parser")
    form_el = soup.select_one("form.activity-edit-form")
    assert form_el is not None
    assert form_el.get("action") == f"/activities/{activity.id}/edit"
    assert "Lưu thay đổi" in form_el.get_text(" ", strip=True)
    assert form_el.select_one('input[name="start_at"]')["value"] == "2026-12-09"

    # build_single_field_edit parses Vietnam local time and date-only consistently
    edit_timed = build_single_field_edit(ActivityField.START, "2026-12-07T09:00")
    assert edit_timed.start_at == datetime(2026, 12, 7, 2, 0, tzinfo=UTC)
    assert edit_timed.start_has_time is True

    edit_date_only = build_single_field_edit(ActivityField.START, "2026-12-09")
    assert edit_date_only.start_at == datetime(2026, 12, 8, 17, 0, tzinfo=UTC)
    assert edit_date_only.start_has_time is False


def test_two_step_duplicate_flow_branches_diff_and_separate_reject_action(
    fixture_activities: dict[str, ActivityDTO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task 1 & 2: Step 1 asks Cùng/Khác first (no edit form), highlights diff + legend, separates reject,
    and routes each branch (same/no-diff, same/conflict+uncertain, different/uncertain, different/complete)."""
    now = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    owner = CurrentUser(id=uuid4(), email="m9.two.step@example.test", display_name="Owner")
    candidate_id = uuid4()
    pending_id = uuid4()

    candidate = fixture_activities["single_offline"].model_copy(
        update={
            "id": candidate_id,
            "title": "Hội thảo Kỹ năng phỏng vấn",
            "summary": "Mô tả chi tiết hoạt động ngoại khóa HCMUS. " * 12,
            "status": ActivityStatus.PUBLISHED,
            "start_at": datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
            "end_at": datetime(2026, 12, 10, 4, 0, tzinfo=UTC),
        }
    )
    uncertain_start = UncertainField(
        field=ActivityField.START,
        code=UncertaintyCode.YEAR_INFERRED,
        message_vi="Năm suy đoán 2026",
    )
    pending = candidate.model_copy(
        update={
            "id": pending_id,
            "created_by": owner.id,
            "title": "Hội thảo Kỹ năng phỏng vấn kiểm tự động",
            "summary": ("Mô tả chi tiết hoạt động ngoại khóa HCMUS. " * 12) + "Thêm phần hỏi đáp.",
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "start_at": datetime(2026, 12, 11, 1, 0, tzinfo=UTC),
            "end_at": datetime(2026, 12, 11, 4, 0, tzinfo=UTC),
            "uncertain_fields": [uncertain_start],
        }
    )

    session = CombinedFakeSession()
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.POSSIBLE_DUPLICATE.value,
            user_id=owner.id,
            activity_id=pending_id,
            candidate_activity_id=candidate_id,
            raw_announcement_id=None,
            payload={},
            status=TaskStatus.OPEN.value,
            answer=None,
            answered_at=None,
            created_at=now,
            expires_at=now + timedelta(days=14),
        )
    )
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.UNCERTAIN_FIELDS.value,
            user_id=owner.id,
            activity_id=pending_id,
            candidate_activity_id=None,
            raw_announcement_id=None,
            payload={"uncertain_fields": [uncertain_start.model_dump(mode="json")]},
            status=TaskStatus.OPEN.value,
            answer=None,
            answered_at=None,
            created_at=now,
            expires_at=now + timedelta(days=14),
        )
    )

    activities: dict[UUID, ActivityDTO] = {candidate_id: candidate, pending_id: pending}
    merge_calls: list[dict[ActivityField, str]] = []
    publish_calls: list[UUID] = []
    reject_calls: list[UUID] = []
    active_conflicts: list[FieldConflict] = [
        FieldConflict(
            field=ActivityField.START,
            existing={"start_at": candidate.start_at.isoformat(), "start_has_time": True},
            new={"start_at": pending.start_at.isoformat(), "start_has_time": True},
            existing_source=ValueSource.AI,
            existing_display_vi="08:00 10/12/2026",
            new_display_vi="08:00 11/12/2026",
        ),
        FieldConflict(
            field=ActivityField.TITLE,
            existing=candidate.title,
            new=pending.title,
            existing_source=ValueSource.AI,
            existing_display_vi=candidate.title,
            new_display_vi=pending.title,
        ),
    ]

    monkeypatch.setattr(
        verification_web._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: activities[aid],
    )
    monkeypatch.setattr(
        verification_web.verification_service._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: activities[aid],
    )
    monkeypatch.setattr(
        verification_web.verification_service._catalog_service,
        "compare_for_merge",
        lambda _db, _actor, _from, _into: list(active_conflicts),
    )
    monkeypatch.setattr(
        verification_web.verification_service._catalog_service,
        "merge_into",
        lambda _db, _actor, _from, _into, choices: merge_calls.append(dict(choices)),
    )
    monkeypatch.setattr(
        verification_web.verification_service._catalog_service,
        "publish_activity",
        lambda _db, _actor, aid, _edit, _conf: (
            publish_calls.append(aid)
            or pending.model_copy(update={"status": ActivityStatus.PUBLISHED})
        ),
    )
    monkeypatch.setattr(
        verification_web.verification_service._catalog_service,
        "reject_activity",
        lambda _db, _actor, aid, _reason: reject_calls.append(aid),
    )

    client = TestClient(_build_test_app(session, owner), follow_redirects=False)

    # Step 1: GET /confirm/{pending_id} shows Cùng/Khác + diff + legend, NO extracted edit form, separate reject form
    step1 = client.get(f"/confirm/{pending_id}")
    assert step1.status_code == 200
    soup1 = BeautifulSoup(step1.text, "html.parser")
    assert soup1.select_one(".duplicate-comparison-box") is not None
    assert soup1.select_one(".extracted-fields-panel") is None
    assert "Hoạt động đã có" in step1.text
    assert "Thông báo vừa gửi" in step1.text
    assert (
        "Phần được tô và gạch chân là chữ khác nhau giữa hai bản. Đây là nội dung trong thông báo."
        in step1.text
    )
    assert "Xem toàn văn hai bản" in step1.text
    highlighted_marks = [el.get_text() for el in soup1.select(".cq-diff-mark")]
    assert any("kiểm tự động" in text for text in highlighted_marks)
    assert (
        soup1.select_one("form.confirmation-main-form button[type='submit']").get_text(strip=True)
        == "Tiếp tục"
    )
    # Reject is in its OWN separate form outside confirmation-main-form
    reject_form = soup1.select_one("form.reject-draft-form")
    assert reject_form is not None
    assert reject_form.find_parent("form") is None
    assert reject_form.select_one('input[name="is_activity"][value="false"]') is not None

    # Step 1 -> choose "same" with conflicts -> redirects to ?choice=same (does NOT merge yet!)
    go_same = client.post(
        f"/confirm/{pending_id}",
        data={"confirm_step": "duplicate", "duplicate_choice": "same", "is_activity": "true"},
    )
    assert go_same.status_code == 303
    assert go_same.headers["location"] == f"/confirm/{pending_id}?choice=same"
    assert merge_calls == []

    # Step 2a: GET ?choice=same shows ONLY conflicting fields with diff, legend, and uncertain new-value checkbox
    step2_same = client.get(f"/confirm/{pending_id}?choice=same")
    assert step2_same.status_code == 200
    assert "Giữ giá trị hiện tại" in step2_same.text
    assert "Lấy giá trị mới" in step2_same.text
    assert (
        "Phần được tô và gạch chân là chữ khác nhau giữa hai bản. Đây là nội dung trong thông báo."
        in step2_same.text
    )
    assert "Giá trị mới còn chưa rõ" in step2_same.text
    assert 'name="confirmed_fields" value="start"' in step2_same.text

    # Step 2a: picking "new" for uncertain START without checking confirmed_fields -> 422!
    blocked_merge = client.post(
        f"/confirm/{pending_id}",
        data={
            "confirm_step": "merge_conflicts",
            "duplicate_choice": "same",
            "choice_start": "new",
            "choice_title": "existing",
        },
    )
    assert blocked_merge.status_code == 422
    assert "Vui lòng xác nhận các giá trị mới còn chưa rõ" in blocked_merge.text
    assert merge_calls == []

    # Step 1 -> choose "different" when uncertain fields exist -> redirects to ?choice=different
    go_diff = client.post(
        f"/confirm/{pending_id}",
        data={"confirm_step": "duplicate", "duplicate_choice": "different", "is_activity": "true"},
    )
    assert go_diff.status_code == 303
    assert go_diff.headers["location"] == f"/confirm/{pending_id}?choice=different"
    assert publish_calls == []

    step2_diff = client.get(f"/confirm/{pending_id}?choice=different")
    assert step2_diff.status_code == 200
    soup2_diff = BeautifulSoup(step2_diff.text, "html.parser")
    assert soup2_diff.select_one(".extracted-fields-panel") is not None
    assert soup2_diff.select_one('input[name="duplicate_choice"][value="different"]') is not None

    # Step 2a: picking "new" for uncertain START WITH confirmed_fields -> merges with choices!
    ok_merge = client.post(
        f"/confirm/{pending_id}",
        data={
            "confirm_step": "merge_conflicts",
            "duplicate_choice": "same",
            "choice_start": "new",
            "choice_title": "existing",
            "confirmed_fields": ["start"],
        },
    )
    assert ok_merge.status_code == 303
    assert ok_merge.headers["location"] == f"/activities/{candidate_id}"
    assert merge_calls == [{ActivityField.START: "new", ActivityField.TITLE: "existing"}]


def test_closed_and_expired_links_show_status_to_owner_and_404_to_other_user(
    fixture_activities: dict[str, ActivityDTO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task 3: Re-opening or re-submitting a closed/expired confirmation shows Đã xử lý / Đã hết hạn to owner,
    and returns 404 to any other user."""
    from app.core.errors import NotFoundError

    now = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    owner = CurrentUser(id=uuid4(), email="owner.closed@example.test", display_name="Owner")
    other = CurrentUser(id=uuid4(), email="other.closed@example.test", display_name="Other")
    merged_id = uuid4()
    expired_id = uuid4()
    target_id = uuid4()
    target = fixture_activities["single_offline"].model_copy(
        update={"id": target_id, "title": "Hoạt động đích đã gộp"}
    )

    session = CombinedFakeSession()
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.POSSIBLE_DUPLICATE.value,
            user_id=owner.id,
            activity_id=merged_id,
            candidate_activity_id=target_id,
            raw_announcement_id=None,
            payload={},
            status=TaskStatus.ANSWERED.value,
            answer={"is_activity": True, "duplicate_choice": "same"},
            answered_at=now,
            created_at=now,
            expires_at=now + timedelta(days=14),
        )
    )
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.UNCERTAIN_FIELDS.value,
            user_id=owner.id,
            activity_id=expired_id,
            candidate_activity_id=None,
            raw_announcement_id=None,
            payload={},
            status=TaskStatus.EXPIRED.value,
            answer=None,
            answered_at=None,
            created_at=now,
            expires_at=now + timedelta(days=14),
        )
    )

    def _get_activity(_db: Any, aid: UUID, *, viewer_user_id: UUID | None = None) -> ActivityDTO:
        if aid == target_id:
            return target
        raise NotFoundError("Không tìm thấy hoạt động.")

    monkeypatch.setattr(
        verification_web.verification_service._catalog_service, "get_activity", _get_activity
    )

    owner_client = TestClient(_build_test_app(session, owner), follow_redirects=False)
    other_client = TestClient(_build_test_app(session, other), follow_redirects=False)

    # Owner revisiting merged draft link (even though draft is REJECTED -> catalog 404) sees "Đã xử lý" + target link
    revisit_get = owner_client.get(f"/confirm/{merged_id}")
    assert revisit_get.status_code == 200
    assert "Đã xử lý" in revisit_get.text
    assert f"/activities/{target_id}" in revisit_get.text
    assert "Hoạt động đích đã gộp" in revisit_get.text

    # Owner re-submitting old form only sees closed state (200, no crash, no mutation)
    revisit_post = owner_client.post(
        f"/confirm/{merged_id}",
        data={"confirm_step": "duplicate", "duplicate_choice": "different"},
    )
    assert revisit_post.status_code == 200
    assert "Đã xử lý" in revisit_post.text

    # Owner revisiting expired task sees "Đã hết hạn"
    expired_get = owner_client.get(f"/confirm/{expired_id}")
    assert expired_get.status_code == 200
    assert "Đã hết hạn" in expired_get.text

    # Another user gets 404 on both GET and POST for closed & expired tasks
    assert other_client.get(f"/confirm/{merged_id}").status_code == 404
    assert (
        other_client.post(f"/confirm/{merged_id}", data={"is_activity": "true"}).status_code == 404
    )
    assert other_client.get(f"/confirm/{expired_id}").status_code == 404


def test_confirmation_redirects_to_submission_and_syncs_multi_activity_status(
    fixture_activities: dict[str, ActivityDTO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Flow 4b: confirming/merging redirects to `/submissions/{raw_id}` with updated outcomes."""
    now = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    owner = CurrentUser(id=uuid4(), email="owner.sync@example.test", display_name="Owner")
    raw_id = uuid4()
    pending_publish_id = uuid4()
    pending_merge_id = uuid4()
    target_id = uuid4()

    target = fixture_activities["single_offline"].model_copy(
        update={"id": target_id, "title": "Hoạt động gốc", "status": ActivityStatus.PUBLISHED}
    )
    pending_publish = target.model_copy(
        update={
            "id": pending_publish_id,
            "created_by": owner.id,
            "title": "Hoạt động 1 chờ xác nhận",
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "uncertain_fields": [],
        }
    )
    pending_merge = target.model_copy(
        update={
            "id": pending_merge_id,
            "created_by": owner.id,
            "title": "Hoạt động 2 nghi trùng",
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "uncertain_fields": [],
        }
    )

    session = CombinedFakeSession()
    session.add(
        RawAnnouncement(
            id=raw_id,
            input_type="text",
            submitted_by=owner.id,
            url=None,
            raw_text="Thông báo có 2 hoạt động cần kiểm tra.",
            content_hash="h-sync",
            reference_date=date(2026, 11, 20),
            extraction_prompt_version="extraction/v3",
            fetch_status=FetchStatus.NOT_APPLICABLE.value,
            fetch_error=None,
            status=RawStatus.DONE.value,
            outcome=[
                PipelineOutcome(
                    kind=PipelineOutcomeKind.NEEDS_CONFIRMATION,
                    activity_id=pending_publish_id,
                    message_vi="Hoạt động 1 cần kiểm tra.",
                ).model_dump(mode="json"),
                PipelineOutcome(
                    kind=PipelineOutcomeKind.NEEDS_CONFIRMATION,
                    activity_id=pending_merge_id,
                    message_vi="Hoạt động 2 nghi trùng.",
                ).model_dump(mode="json"),
            ],
            created_at=now,
        )
    )
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.UNCERTAIN_FIELDS.value,
            user_id=owner.id,
            activity_id=pending_publish_id,
            candidate_activity_id=None,
            raw_announcement_id=raw_id,
            payload={},
            status=TaskStatus.OPEN.value,
            answer=None,
            answered_at=None,
            created_at=now,
            expires_at=now + timedelta(days=14),
        )
    )
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.POSSIBLE_DUPLICATE.value,
            user_id=owner.id,
            activity_id=pending_merge_id,
            candidate_activity_id=target_id,
            raw_announcement_id=raw_id,
            payload={},
            status=TaskStatus.OPEN.value,
            answer=None,
            answered_at=None,
            created_at=now,
            expires_at=now + timedelta(days=14),
        )
    )

    activities: dict[UUID, ActivityDTO] = {
        target_id: target,
        pending_publish_id: pending_publish,
        pending_merge_id: pending_merge,
    }
    monkeypatch.setattr(
        verification_web._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: activities[aid],
    )
    monkeypatch.setattr(
        verification_web.verification_service._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: activities[aid],
    )
    monkeypatch.setattr(
        ingestion_web._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: activities[aid],
    )
    monkeypatch.setattr(
        verification_web.verification_service._catalog_service,
        "compare_for_merge",
        lambda _db, _actor, _from, _into: [],
    )
    monkeypatch.setattr(
        verification_web.verification_service._catalog_service,
        "publish_activity",
        lambda _db, _actor, aid, _edit, _conf: (
            activities.__setitem__(
                aid, activities[aid].model_copy(update={"status": ActivityStatus.PUBLISHED})
            )
            or activities[aid]
        ),
    )
    monkeypatch.setattr(
        verification_web.verification_service._catalog_service,
        "merge_into",
        lambda _db, _actor, _from, _into, _choices: None,
    )

    client = TestClient(_build_test_app(session, owner), follow_redirects=False)

    monkeypatch.setattr(
        ingestion_web._catalog_service,
        "submission_posts",
        lambda db, user, *, linked_ids: [activities[aid] for aid in linked_ids],
    )
    # 1. Confirm activity 1 -> redirects to /submissions/{raw_id}, activity 1 published, activity 2 still pending
    res1 = client.post(
        f"/confirm/{pending_publish_id}",
        data={"is_activity": "true", "title": pending_publish.title},
    )
    assert res1.status_code == 303
    assert res1.headers["location"] == f"/submissions/{raw_id}"

    page1 = client.get(f"/submissions/{raw_id}")
    assert page1.status_code == 200
    assert "Đã công bố hoạt động" in page1.text
    assert f"/activities/{pending_publish_id}?back=/submissions/{raw_id}" in page1.text
    assert f'href="/confirm/{pending_publish_id}"' not in page1.text
    assert f'href="/confirm/{pending_merge_id}"' in page1.text

    # 2. Confirm activity 2 as "same" (no conflicts) -> merges and redirects back to /submissions/{raw_id}
    res2 = client.post(
        f"/confirm/{pending_merge_id}",
        data={"is_activity": "true", "confirm_step": "duplicate", "duplicate_choice": "same"},
    )
    assert res2.status_code == 303
    assert res2.headers["location"] == f"/submissions/{raw_id}"

    page2 = client.get(f"/submissions/{raw_id}")
    assert page2.status_code == 200
    assert "Cần kiểm tra thông tin" not in page2.text
    assert f'href="/confirm/{pending_merge_id}"' not in page2.text
    assert f"/activities/{target_id}?back=/submissions/{raw_id}" in page2.text
    assert "Xem hoạt động đã có" in page2.text


def test_get_submission_reconciles_stale_needs_confirmation_from_closed_tasks(
    fixture_activities: dict[str, ActivityDTO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defensive read-side sync: stale `needs_confirmation` outcomes reflect already-closed tasks."""
    now = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    owner = CurrentUser(id=uuid4(), email="owner.stale@example.test", display_name="Owner")
    raw_id = uuid4()
    merged_draft_id = uuid4()
    target_id = uuid4()
    expired_draft_id = uuid4()

    target = fixture_activities["single_offline"].model_copy(
        update={"id": target_id, "status": ActivityStatus.PUBLISHED}
    )

    session = CombinedFakeSession()
    session.add(
        RawAnnouncement(
            id=raw_id,
            input_type="text",
            submitted_by=owner.id,
            url=None,
            raw_text="Thông báo cũ chưa được ghi đè outcome.",
            content_hash="h-stale",
            reference_date=date(2026, 11, 20),
            extraction_prompt_version="extraction/v3",
            fetch_status=FetchStatus.NOT_APPLICABLE.value,
            fetch_error=None,
            status=RawStatus.DONE.value,
            outcome=[
                PipelineOutcome(
                    kind=PipelineOutcomeKind.NEEDS_CONFIRMATION,
                    activity_id=merged_draft_id,
                    message_vi="Cũ: nghi trùng.",
                ).model_dump(mode="json"),
                PipelineOutcome(
                    kind=PipelineOutcomeKind.NEEDS_CONFIRMATION,
                    activity_id=expired_draft_id,
                    message_vi="Cũ: chưa rõ ngày.",
                ).model_dump(mode="json"),
            ],
            created_at=now,
        )
    )
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.POSSIBLE_DUPLICATE.value,
            user_id=owner.id,
            activity_id=merged_draft_id,
            candidate_activity_id=target_id,
            raw_announcement_id=raw_id,
            payload={},
            status=TaskStatus.ANSWERED.value,
            answer={"is_activity": True, "duplicate_choice": "same"},
            answered_at=now,
            created_at=now,
            expires_at=now + timedelta(days=14),
        )
    )
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.UNCERTAIN_FIELDS.value,
            user_id=owner.id,
            activity_id=expired_draft_id,
            candidate_activity_id=None,
            raw_announcement_id=raw_id,
            payload={},
            status=TaskStatus.EXPIRED.value,
            answer=None,
            answered_at=None,
            created_at=now,
            expires_at=now + timedelta(days=14),
        )
    )

    monkeypatch.setattr(
        ingestion_web.ingestion_service._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: target,
    )

    monkeypatch.setattr(
        ingestion_web._catalog_service,
        "submission_posts",
        lambda db, user, *, linked_ids: [target] if target_id in linked_ids else [],
    )
    dto = ingestion_web.ingestion_service.get_submission(session, owner.id, raw_id)
    assert [(o.kind, o.activity_id) for o in dto.outcomes] == [
        (PipelineOutcomeKind.MERGED, target_id),
        (PipelineOutcomeKind.FAILED, None),
    ]


def _summary(activity_id: UUID) -> Any:
    from app.contracts.verification import FeedbackSummary

    return FeedbackSummary(
        activity_id=activity_id,
        correct_count=0,
        reports=[],
        show_banner=False,
        viewer_reported_fields=[ActivityField.TITLE],
        viewer_said_correct=False,
        viewer_is_submitter=False,
    )


@pytest.mark.parametrize("hidden", [True, False])
def test_report_that_hides_the_post_answers_without_a_reload_trigger(
    monkeypatch: pytest.MonkeyPatch, hidden: bool
) -> None:
    """Bug #42: after the report that hides the post, the panel must not reload itself (404)."""
    from app.core.errors import NotFoundError as CoreNotFoundError

    user = CurrentUser(id=uuid4(), email="rep@hcmus.edu.vn", display_name="Rep")
    activity_id = uuid4()
    monkeypatch.setattr(
        verification_web.verification_service,
        "submit_feedback",
        lambda *_a, **_k: _summary(activity_id),
    )

    def summary_after(*_a: Any, **_k: Any) -> Any:
        if hidden:
            raise CoreNotFoundError("Không tìm thấy hoạt động.")
        return _summary(activity_id)

    monkeypatch.setattr(
        verification_web.verification_service, "get_feedback_summary", summary_after
    )
    client = TestClient(_build_test_app(CombinedFakeSession(), user))

    response = client.post(
        f"/activities/{activity_id}/feedback",
        data={"kind": "wrong", "field": "title", "suggested_value": "Tên đúng"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    panel = soup.select_one(f"#feedback-panel-{activity_id}")
    assert panel is not None
    if hidden:
        assert "HX-Trigger" not in response.headers
        assert panel.get("hx-get") is None and panel.get("hx-trigger") is None
        assert "tạm ẩn để quản trị viên kiểm tra" in panel.get_text(" ", strip=True)
        assert panel.select_one("form") is None
    else:
        assert response.headers.get("HX-Trigger") == "feedbackSent"
        assert panel.get("hx-get") == f"/partials/feedback/{activity_id}"


def test_report_corrections_for_drl_and_eligibility_are_applied() -> None:
    """Bug #43: both fields are reportable, so accepting a correction must build an edit."""
    from app.modules.verification.forms import build_single_field_edit

    drl = build_single_field_edit(ActivityField.EXPLICIT_DRL, "Cộng 3 đến 5 điểm")
    assert drl.explicit_drl is not None and len(drl.explicit_drl) == 1
    claim = drl.explicit_drl[0]
    assert (claim.points_min, claim.points_max, claim.points_text) == (
        3.0,
        5.0,
        "Cộng 3 đến 5 điểm",
    )
    assert build_single_field_edit(ActivityField.EXPLICIT_DRL, "Không có").explicit_drl == []

    elig = build_single_field_edit(ActivityField.ELIGIBILITY, "Sinh viên năm 1 khoa CNTT")
    assert elig.eligibility == EligibilityConstraints(other_conditions="Sinh viên năm 1 khoa CNTT")
    everyone = build_single_field_edit(ActivityField.ELIGIBILITY, "Tất cả sinh viên")
    assert everyone.eligibility == EligibilityConstraints(open_to_all_students=True)

    # Every reportable field can now be applied (the vocabulary and the builder agree).
    import yaml

    vocab = Path(__file__).resolve().parents[3] / "data" / "vocab" / "report_fields.yaml"
    sample = {
        "start": "2026-12-20T08:00",
        "registration_deadline": "2026-12-18",
        "format": "offline",
        "registration_url": "https://forms.gle/abc",
    }
    for key in yaml.safe_load(vocab.read_text(encoding="utf-8"))["fields"]:
        build_single_field_edit(ActivityField(key), sample.get(key, "Giá trị đúng"))


def test_tasks_page_paginates_and_uses_compact_pager(monkeypatch: pytest.MonkeyPatch) -> None:
    """GET /tasks limits each page to TASKS_PAGE_SIZE and renders the compact jump pager."""
    from types import SimpleNamespace

    from app.contracts.verification import VerificationPayload, VerificationTaskDTO

    user = CurrentUser(id=uuid4(), email="sv@hcmus.edu.vn", display_name="SV")
    now_dt = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    tasks: list[VerificationTaskDTO] = []
    titles: dict[UUID, str] = {}
    for idx in range(65):
        aid = uuid4()
        titles[aid] = f"Hoạt động chờ xác nhận #{idx:02d}"
        tasks.append(
            VerificationTaskDTO(
                id=uuid4(),
                type=VerificationTaskType.UNCERTAIN_FIELDS,
                user_id=user.id,
                activity_id=aid,
                candidate_activity_id=None,
                raw_announcement_id=None,
                status=TaskStatus.OPEN,
                payload=VerificationPayload(),
                expires_at=now_dt + timedelta(hours=24),
                created_at=now_dt + timedelta(minutes=idx),
            )
        )

    queried_batches: list[list[UUID]] = []

    def fake_get_activities(_db: object, ids: list[UUID]) -> list[Any]:
        queried_batches.append(list(ids))
        return [SimpleNamespace(id=aid, title=titles[aid]) for aid in ids]

    monkeypatch.setattr(
        verification_web.verification_service, "list_open_tasks", lambda _db, _u: tasks
    )
    monkeypatch.setattr(verification_web._catalog_service, "get_activities", fake_get_activities)

    client = TestClient(_build_test_app(CombinedFakeSession(), user))

    p1 = client.get("/tasks")
    assert p1.status_code == 200
    s1 = BeautifulSoup(p1.text, "html.parser")
    assert len(s1.select("article.task-card")) == 20
    assert len(queried_batches[-1]) == 20
    assert "Hoạt động chờ xác nhận #00" in p1.text
    assert "Hoạt động chờ xác nhận #20" not in p1.text
    pager = s1.select_one("nav.pagination")
    assert pager is not None
    assert pager.select_one('form.pagination-jump input[name="page"]')["placeholder"] == "…"
    assert [a["aria-label"] for a in pager.select("a") if not a.get("rel")] == ["Trang 4"]
    assert pager.select_one(".pagination-meta").get_text(strip=True) == "Trang 1 / 4"

    p4 = client.get("/tasks?page=4")
    assert p4.status_code == 200
    s4 = BeautifulSoup(p4.text, "html.parser")
    assert len(s4.select("article.task-card")) == 5
    assert "Hoạt động chờ xác nhận #64" in p4.text
    assert s4.select_one("nav.pagination .pagination-meta").get_text(strip=True) == "Trang 4 / 4"
