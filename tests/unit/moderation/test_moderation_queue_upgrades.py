"""Unit and route tests for /admin/moderation filters, view mode, media preview, and bulk actions."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.contracts.activity import ActivityDTO, EligibilityConstraints
from app.contracts.common import CurrentUser, Page
from app.contracts.enums import ActivityFormat, ActivityStatus, ConfidenceLevel
from app.core.deps import get_db, require_admin, require_user
from app.core.templating import templates
from app.modules.moderation import service as moderation_service
from app.modules.moderation import web as moderation_web
from app.modules.moderation.policy import ModerationPolicy
from app.modules.moderation.service import ModerationQueueItem


def _admin_user() -> CurrentUser:
    return CurrentUser(
        id=uuid4(),
        email="admin@campusquest.test",
        display_name="Admin",
    )


def _student_user() -> CurrentUser:
    return CurrentUser(
        id=uuid4(),
        email="sv@campusquest.test",
        display_name="Sinh viên",
    )


def _sample_activity(
    *,
    title: str = "Hội thảo AI",
    confidence: ConfidenceLevel = ConfidenceLevel.HIGH,
    missing: list[str] | None = None,
) -> ActivityDTO:
    now = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
    return ActivityDTO.model_construct(
        id=uuid4(),
        title=title,
        organizer="CLB ITFIT",
        summary="Chia sẻ chuyên đề",
        format=ActivityFormat.OFFLINE,
        location_text="Hội trường I",
        campus_code=None,
        online_platform=None,
        start_at=now,
        start_has_time=True,
        end_at=None,
        attendance_requirement=None,
        registration_url=None,
        registration_deadline=None,
        eligibility=EligibilityConstraints(),
        roles_offered=[],
        required_evidence=[],
        tags=[],
        explicit_drl=None,
        status=ActivityStatus.PENDING_REVIEW,
        confidence_level=confidence,
        missing_fields=missing or [],
        warnings=[],
        uncertain_fields=[],
        year_inferred=False,
        field_evidence={},
        field_sources={},
        confirmed_by=None,
        confirmed_at=None,
        canonical_url=None,
        created_by=None,
        source_urls=[],
        created_at=now,
        updated_at=now,
    )


def _make_client(*, admin: bool = True) -> TestClient:
    app = FastAPI()
    app.include_router(moderation_web.router)
    user = _admin_user() if admin else _student_user()
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[require_user] = lambda: user
    if admin:
        app.dependency_overrides[require_admin] = lambda: user
    else:
        from fastapi import HTTPException

        def _deny() -> CurrentUser:
            raise HTTPException(status_code=403)

        app.dependency_overrides[require_admin] = _deny
    templates.env.globals.setdefault("regulation_footer", lambda: None)
    return TestClient(app)


def test_moderation_filters_and_compact_view(monkeypatch):
    act_high = _sample_activity(title="Hội thảo Sẵn sàng", confidence=ConfidenceLevel.HIGH)
    act_low = _sample_activity(
        title="Bài cần rà kỹ",
        confidence=ConfidenceLevel.LOW,
        missing=["registration_url"],
    )
    media_id = uuid4()
    captured: dict[str, object] = {}

    def fake_page_queue(
        db,
        *,
        source_filter=None,
        confidence_filter=None,
        readiness_filter=None,
        title="",
        page=1,
        page_size=12,
        policy=None,
    ):
        captured.update(
            {
                "source": source_filter,
                "confidence": confidence_filter,
                "readiness": readiness_filter,
            }
        )
        now = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
        items = [
            ModerationQueueItem(
                activity=act_high,
                source_kind="facebook",
                raw_text="Thông báo gốc",
                raw_url="https://facebook.com/post/1",
                source_count=1,
                independent_source_count=1,
                submitter_email=None,
                submitted_at=now,
            ),
            ModerationQueueItem(
                activity=act_low,
                source_kind="text",
                raw_text="Văn bản gửi",
                raw_url=None,
                source_count=1,
                independent_source_count=1,
                submitter_email="sv@campusquest.test",
                submitted_at=now,
            ),
        ]
        return Page[ModerationQueueItem](items=items, total=2, page=1, page_size=12)

    monkeypatch.setattr(moderation_service, "_page_pending_queue", fake_page_queue)
    monkeypatch.setattr(
        moderation_service,
        "load_moderation_policy",
        lambda: ModerationPolicy(mode="admin_review"),
    )
    monkeypatch.setattr(
        moderation_service,
        "list_activity_media_ids",
        lambda db, ids: {act_high.id: [media_id]},
    )

    client = _make_client(admin=True)
    resp = client.get(
        "/admin/moderation",
        params={"confidence": "high", "readiness": "ready", "view": "compact"},
    )
    assert resp.status_code == 200
    assert captured == {"source": "all", "confidence": "high", "readiness": "ready"}
    soup = BeautifulSoup(resp.text, "html.parser")
    table = soup.select_one("table.cq-admin-compact-table")
    assert table is not None
    assert "Hội thảo Sẵn sàng" in table.get_text()
    assert f"/admin/moderation/media/{media_id}" in resp.text

    detail_resp = client.get("/admin/moderation", params={"view": "detail"})
    assert detail_resp.status_code == 200
    detail = BeautifulSoup(detail_resp.text, "html.parser")
    with_media = detail.select_one(f"#moderation-item-{act_high.id}")
    preview = with_media.select_one(".cq-admin-media-thumb-link")
    assert preview["href"] == f"/admin/moderation/media/{media_id}"
    assert len(preview.select("img")) == 1
    without_media = detail.select_one(f"#moderation-item-{act_low.id}")
    assert without_media.select_one(".cq-admin-no-media").get_text() == "Không có ảnh để xem trước."
    assert not without_media.select_one("img")


def test_moderation_media_preview_rbac_and_payload(monkeypatch):
    media_id = uuid4()
    monkeypatch.setattr(
        moderation_service,
        "get_moderation_media",
        lambda db, mid: (b"\x89PNG\r\n\x1a\n", "image/png") if mid == media_id else None,
    )

    student_client = _make_client(admin=False)
    assert student_client.get(f"/admin/moderation/media/{media_id}").status_code == 403

    admin_client = _make_client(admin=True)
    ok = admin_client.get(f"/admin/moderation/media/{media_id}")
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("image/png")
    assert ok.content.startswith(b"\x89PNG")

    missing = admin_client.get(f"/admin/moderation/media/{uuid4()}")
    assert missing.status_code == 404


def test_bulk_approve_and_bulk_reject(monkeypatch):
    id1, id2 = uuid4(), uuid4()
    approved: list[UUID] = []
    rejected: list[tuple[UUID, str]] = []

    monkeypatch.setattr(
        moderation_service,
        "approve_activity",
        lambda db, actor_id, aid, note_vi=None: approved.append(aid),
    )
    monkeypatch.setattr(
        moderation_service,
        "reject_activity",
        lambda db, actor_id, aid, reason_vi="": rejected.append((aid, reason_vi)),
    )
    sample_act = _sample_activity(title="Bài test bulk")
    versions = [sample_act.updated_at.isoformat()] * 2
    monkeypatch.setattr(moderation_web.admin_catalog, "lock_version", lambda *args: None)
    monkeypatch.setattr(
        moderation_service,
        "_page_pending_queue",
        lambda *a, **kw: Page[ModerationQueueItem](
            items=[
                ModerationQueueItem(
                    activity=sample_act,
                    source_kind="text",
                    raw_text="Gốc",
                    raw_url=None,
                    source_count=1,
                    independent_source_count=1,
                    submitter_email=None,
                    submitted_at=datetime(2026, 12, 8, 9, 0, tzinfo=UTC),
                )
            ],
            total=1,
            page=1,
            page_size=12,
        ),
    )
    monkeypatch.setattr(
        moderation_service,
        "load_moderation_policy",
        lambda: ModerationPolicy(mode="admin_review"),
    )
    monkeypatch.setattr(moderation_service, "list_activity_media_ids", lambda db, ids: {})

    client = _make_client(admin=True)
    page = client.get("/admin/moderation")
    assert page.status_code == 200
    soup = BeautifulSoup(page.text, "html.parser")
    csrf_input = soup.select_one('form#bulk-approve-form input[type="hidden"]')
    csrf_data = (
        {csrf_input["name"]: csrf_input["value"]}
        if csrf_input is not None and csrf_input.get("name")
        else {}
    )

    empty_resp = client.post(
        "/admin/moderation/bulk-approve",
        data={**csrf_data, "view": "compact"},
        follow_redirects=False,
    )
    assert empty_resp.status_code == 422

    ok_approve = client.post(
        "/admin/moderation/bulk-approve",
        data={
            **csrf_data,
            "activity_ids": [str(id1), str(id2)],
            "activity_versions": versions,
            "page_size": "24",
            "note_vi": "Duyệt nhanh",
            "view": "compact",
            "confidence": "high",
        },
        follow_redirects=False,
    )
    assert ok_approve.status_code == 303
    assert "done=bulk_approved" in ok_approve.headers["location"]
    assert "count=2" in ok_approve.headers["location"]
    assert "view=compact" in ok_approve.headers["location"]
    assert "page_size=24" in ok_approve.headers["location"]
    assert approved == sorted([id1, id2])

    bad_reject = client.post(
        "/admin/moderation/bulk-reject",
        data={
            **csrf_data,
            "activity_ids": [str(id1)],
            "activity_versions": versions[:1],
            "reason_preset": "other",
            "reason_vi": "ngắn",
        },
        follow_redirects=False,
    )
    assert bad_reject.status_code == 422

    ok_reject = client.post(
        "/admin/moderation/bulk-reject",
        data={
            **csrf_data,
            "activity_ids": [str(id1), str(id2)],
            "activity_versions": versions,
            "reason_preset": "duplicate",
        },
        follow_redirects=False,
    )
    assert ok_reject.status_code == 303
    assert "done=bulk_rejected" in ok_reject.headers["location"]
    assert "count=2" in ok_reject.headers["location"]
    assert len(rejected) == 2
