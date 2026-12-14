"""Regression tests for independent QA fixes (BUG 02, BUG 05, BUG 06) on PostgreSQL + HTTP routes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    FetchStatus,
    InputType,
    PipelineOutcomeKind,
    RawStatus,
    ValueSource,
)
from app.core.timeutil import now
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement
from app.modules.catalog import service as catalog_service
from app.modules.ingestion import web as ingestion_web
from app.modules.moderation import service as moderation_service

_WITHDRAWN_MSG = "Hoạt động này từng được công bố nhưng hiện không còn hiển thị trên CampusQuest."
_REJECTED_MSG = "Hoạt động này đã không được quản trị viên duyệt."


def _seed_pending_activity_with_raws(
    db: Session,
    *,
    creator_id: UUID,
    title: str,
    duplicate_submitter_id: UUID | None = None,
) -> tuple[UUID, UUID, UUID | None]:
    """Create a pending_review activity with creator's raw (and optional duplicate contributor's raw)."""
    ts = now()
    aid = uuid4()
    db.add(
        Activity(
            id=aid,
            title=title,
            status=ActivityStatus.PENDING_REVIEW.value,
            created_by=creator_id,
            start_at=ts + timedelta(days=5),
            start_has_time=True,
            end_at=ts + timedelta(days=5, hours=2),
            confidence_level="high",
            field_sources={f.value: ValueSource.USER.value for f in ActivityField},
        )
    )
    raw_a = uuid4()
    db.add(
        RawAnnouncement(
            id=raw_a,
            input_type=InputType.TEXT.value,
            submitted_by=creator_id,
            raw_text=f"Thông báo {title} với đầy đủ chi tiết thời gian và địa điểm tham gia.",
            reference_date=ts.date(),
            fetch_status=FetchStatus.NOT_APPLICABLE.value,
            status=RawStatus.DONE.value,
            outcome=[
                {
                    "kind": PipelineOutcomeKind.PENDING_REVIEW.value,
                    "activity_id": str(aid),
                    "message_vi": "Hoạt động đang chờ quản trị viên duyệt.",
                }
            ],
            created_at=ts,
        )
    )
    catalog_service.link_source(db, aid, raw_a, None)

    raw_b: UUID | None = None
    if duplicate_submitter_id is not None:
        raw_b = uuid4()
        db.add(
            RawAnnouncement(
                id=raw_b,
                input_type=InputType.TEXT.value,
                submitted_by=duplicate_submitter_id,
                raw_text=f"Thông báo trùng {title} với đầy đủ chi tiết thời gian và địa điểm.",
                reference_date=ts.date(),
                fetch_status=FetchStatus.NOT_APPLICABLE.value,
                status=RawStatus.DONE.value,
                outcome=[
                    {
                        "kind": PipelineOutcomeKind.PENDING_REVIEW.value,
                        "activity_id": None,
                        "message_vi": "Hoạt động tương tự đang chờ quản trị viên duyệt.",
                    }
                ],
                created_at=ts + timedelta(seconds=1),
            )
        )
        catalog_service.link_source(db, aid, raw_b, None)

    db.commit()
    return aid, raw_a, raw_b


def test_bug02_initial_reject_vs_withdrawn_after_publish_for_submitter_duplicate_and_direct_manual(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """BUG 02: distinguish initial reject ('Đã từ chối') from post-publish removal ('Đã ẩn hoặc gỡ')."""
    email_a = f"bug02-a-{uuid4().hex[:6]}@hcmus.edu.vn"
    email_b = f"bug02-b-{uuid4().hex[:6]}@hcmus.edu.vn"
    email_admin = f"bug02-admin-{uuid4().hex[:6]}@hcmus.edu.vn"
    user_a = make_user(email_a)
    user_b = make_user(email_b)
    admin_id = make_user(email_admin, role="admin")

    # 1. A & B submit duplicate -> admin rejects on FIRST review -> both see "Đã từ chối"
    with session_factory() as db:
        aid_rej, raw_a_rej, raw_b_rej = _seed_pending_activity_with_raws(
            db,
            creator_id=user_a,
            title="Hoạt động bị từ chối lần đầu",
            duplicate_submitter_id=user_b,
        )
        moderation_service.reject_activity(
            db, admin_id, aid_rej, reason_vi="Nội dung không đủ thông tin."
        )
        db.commit()

    client_a = login_as(email_a)
    client_b = login_as(email_b)

    for client, raw_id in ((client_a, raw_a_rej), (client_b, raw_b_rej)):
        assert raw_id is not None
        sub_list = client.get("/submissions").text
        assert "Đã từ chối" in sub_list
        assert f"/activities/{aid_rej}" not in sub_list
        detail = client.get(f"/submissions/{raw_id}").text
        assert "Đã từ chối" in detail
        assert f"/activities/{aid_rej}" not in detail

    # 2. A & B submit duplicate -> admin approves -> both see "Đã công bố" -> admin removes
    secret_reason = "LY_DO_NOI_BO_KHONG_DUOC_LO"
    with session_factory() as db:
        aid_pub, raw_a_pub, raw_b_pub = _seed_pending_activity_with_raws(
            db,
            creator_id=user_a,
            title="Cuộc thi sáng tác tranh bảo vệ rừng",
            duplicate_submitter_id=user_b,
        )
        moderation_service.approve_activity(db, admin_id, aid_pub)
        db.commit()

    assert "Đã công bố" in client_a.get("/submissions").text
    assert "Đã công bố" in client_b.get("/submissions").text

    with session_factory() as db:
        act = catalog_service.get_activity_for_admin(db, aid_pub)
        catalog_service.admin_catalog.remove_from_catalog(
            db, admin_id, aid_pub, expected_updated_at=act.updated_at, reason=secret_reason
        )
        db.commit()

    for client, raw_id in ((client_a, raw_a_pub), (client_b, raw_b_pub)):
        assert raw_id is not None
        sub_list = client.get("/submissions").text
        assert "Đã ẩn hoặc gỡ" in sub_list
        assert _WITHDRAWN_MSG in sub_list
        assert "Hoạt động hiện không khả dụng" not in sub_list
        assert secret_reason not in sub_list
        assert f"/activities/{aid_pub}" not in sub_list

        detail = client.get(f"/submissions/{raw_id}").text
        assert "Đã ẩn hoặc gỡ" in detail
        assert _WITHDRAWN_MSG in detail
        assert "Khám phá hoạt động khác" in detail
        assert 'href="/activities"' in detail
        assert secret_reason not in detail
        assert f"/activities/{aid_pub}" not in detail
        assert client.get(f"/activities/{aid_pub}").status_code == 404

    # 3. Direct manual activity (no raw) -> approved -> removed => "Đã ẩn hoặc gỡ" + CTA /activities
    with session_factory() as db:
        aid_manual = uuid4()
        ts = now()
        db.add(
            Activity(
                id=aid_manual,
                title="Hội thảo môi trường nhập tay",
                status=ActivityStatus.PENDING_REVIEW.value,
                created_by=user_a,
                start_at=ts + timedelta(days=6),
                start_has_time=True,
                end_at=ts + timedelta(days=6, hours=2),
                confidence_level="high",
                field_sources={f.value: ValueSource.USER.value for f in ActivityField},
            )
        )
        db.commit()
        moderation_service.approve_activity(db, admin_id, aid_manual)
        db.commit()
        act_m = catalog_service.get_activity_for_admin(db, aid_manual)
        catalog_service.admin_catalog.remove_from_catalog(
            db, admin_id, aid_manual, expected_updated_at=act_m.updated_at, reason=secret_reason
        )
        db.commit()

    soup_a = BeautifulSoup(client_a.get("/submissions").text, "html.parser")
    rows = soup_a.select(".post-row")
    manual_withdrawn_rows = [
        r
        for r in rows
        if _WITHDRAWN_MSG in r.get_text() and "Khám phá hoạt động khác" in r.get_text()
    ]
    assert len(manual_withdrawn_rows) == 1
    assert "Đã ẩn hoặc gỡ" in manual_withdrawn_rows[0].get_text()
    assert "Hội thảo môi trường nhập tay" not in str(soup_a)
    assert secret_reason not in str(soup_a)


def test_bug02_missing_revision_history_shows_consistent_neutral_withdrawn_for_all_roles(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """BUG 02 edge case: legacy rejected row without ActivityRevision -> neutral 'Đã ẩn hoặc gỡ' for A, B & direct manual."""
    from app.contracts.enums import RejectReason

    neutral_msg = "Hoạt động này hiện không còn hiển thị trên CampusQuest."
    email_a = f"bug02-leg-a-{uuid4().hex[:6]}@hcmus.edu.vn"
    email_b = f"bug02-leg-b-{uuid4().hex[:6]}@hcmus.edu.vn"
    user_a = make_user(email_a)
    user_b = make_user(email_b)
    ts = now()

    with session_factory() as db:
        # Legacy rejected activity with NO ActivityRevision rows at all
        aid_leg = uuid4()
        db.add(
            Activity(
                id=aid_leg,
                title="Bài cũ thiếu lịch sử chỉnh sửa",
                status=ActivityStatus.REJECTED.value,
                reject_reason=RejectReason.ADMIN_REJECTED.value,
                created_by=user_a,
                start_at=ts + timedelta(days=4),
                start_has_time=True,
                end_at=ts + timedelta(days=4, hours=2),
                confidence_level="high",
                field_sources={f.value: ValueSource.USER.value for f in ActivityField},
            )
        )
        raw_a = uuid4()
        raw_b = uuid4()
        db.add_all(
            [
                RawAnnouncement(
                    id=raw_a,
                    input_type=InputType.TEXT.value,
                    submitted_by=user_a,
                    raw_text="Thông báo bài cũ thiếu lịch sử chỉnh sửa của người A.",
                    reference_date=ts.date(),
                    fetch_status=FetchStatus.NOT_APPLICABLE.value,
                    status=RawStatus.DONE.value,
                    outcome=[
                        {
                            "kind": PipelineOutcomeKind.PENDING_REVIEW.value,
                            "activity_id": str(aid_leg),
                            "message_vi": "Hoạt động đang chờ quản trị viên duyệt.",
                        }
                    ],
                    created_at=ts,
                ),
                RawAnnouncement(
                    id=raw_b,
                    input_type=InputType.TEXT.value,
                    submitted_by=user_b,
                    raw_text="Thông báo bài cũ thiếu lịch sử chỉnh sửa của người B.",
                    reference_date=ts.date(),
                    fetch_status=FetchStatus.NOT_APPLICABLE.value,
                    status=RawStatus.DONE.value,
                    outcome=[
                        {
                            "kind": PipelineOutcomeKind.MERGED.value,
                            "activity_id": str(aid_leg),
                            "message_vi": "Hoạt động đã được gộp.",
                        }
                    ],
                    created_at=ts + timedelta(seconds=1),
                ),
            ]
        )
        # Also a direct manual legacy rejected row with NO ActivityRevision
        aid_manual_leg = uuid4()
        db.add(
            Activity(
                id=aid_manual_leg,
                title="Bài nhập tay cũ thiếu lịch sử",
                status=ActivityStatus.REJECTED.value,
                reject_reason=RejectReason.ADMIN_REJECTED.value,
                created_by=user_a,
                start_at=ts + timedelta(days=5),
                start_has_time=True,
                end_at=ts + timedelta(days=5, hours=2),
                confidence_level="high",
                field_sources={f.value: ValueSource.USER.value for f in ActivityField},
                created_at=ts + timedelta(seconds=2),
            )
        )
        db.commit()

    client_a = login_as(email_a)
    client_b = login_as(email_b)

    # Both A and B see consistent neutral "Đã ẩn hoặc gỡ" (never "Đã từ chối")
    for client, raw_id in ((client_a, raw_a), (client_b, raw_b)):
        sub_html = client.get("/submissions").text
        assert "Đã ẩn hoặc gỡ" in sub_html
        assert neutral_msg in sub_html
        assert "Đã từ chối" not in sub_html
        assert _WITHDRAWN_MSG not in sub_html

        det_html = client.get(f"/submissions/{raw_id}").text
        assert "Đã ẩn hoặc gỡ" in det_html
        assert neutral_msg in det_html
        assert "Đã từ chối" not in det_html
        assert "Khám phá hoạt động khác" in det_html

    # Direct manual legacy row for A also shows neutral message + CTA /activities
    soup_a = BeautifulSoup(client_a.get("/submissions").text, "html.parser")
    manual_rows = [
        r
        for r in soup_a.select(".post-row")
        if neutral_msg in r.get_text() and "Khám phá hoạt động khác" in r.get_text()
    ]
    assert len(manual_rows) == 1
    assert "Đã ẩn hoặc gỡ" in manual_rows[0].get_text()


def test_bug05_submissions_back_url_preserves_page_and_allowlist(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """BUG 05: /submissions links preserve back_url (with page) and reject unsafe back targets."""
    email = f"bug05-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    ts = now()
    created_ids: list[UUID] = []
    with session_factory() as db:
        for i in range(52):
            aid = uuid4()
            created_ids.append(aid)
            db.add(
                Activity(
                    id=aid,
                    title=f"Hoạt động nhập tay #{i}",
                    status=ActivityStatus.PUBLISHED.value,
                    created_by=uid,
                    start_at=ts + timedelta(days=3),
                    start_has_time=True,
                    end_at=ts + timedelta(days=3, hours=2),
                    confidence_level="high",
                    field_sources={f.value: ValueSource.USER.value for f in ActivityField},
                    created_at=ts + timedelta(seconds=i),
                )
            )
        db.commit()

    client = login_as(email)
    newest_id = created_ids[-1]
    oldest_id = created_ids[0]

    # Page 1 carries back=%2Fsubmissions on both title and "Xem hoạt động"
    p1 = BeautifulSoup(client.get("/submissions").text, "html.parser")
    p1_links = [str(a.get("href") or "") for a in p1.select(f'a[href^="/activities/{newest_id}"]')]
    assert len(p1_links) == 2
    assert all(href == f"/activities/{newest_id}?back=%2Fsubmissions" for href in p1_links)

    detail_p1 = BeautifulSoup(client.get(p1_links[0]).text, "html.parser")
    back_a1 = detail_p1.select_one(".cq-back-pill-item a")
    assert back_a1 is not None
    assert back_a1["href"] == "/submissions"
    assert back_a1.get_text(strip=True) == "Bài viết của tôi"

    # Page 2 carries back=%2Fsubmissions%3Fpage%3D2
    p2 = BeautifulSoup(client.get("/submissions?page=2").text, "html.parser")
    p2_links = [str(a.get("href") or "") for a in p2.select(f'a[href^="/activities/{oldest_id}"]')]
    assert len(p2_links) == 2
    assert all(
        href == f"/activities/{oldest_id}?back=%2Fsubmissions%3Fpage%3D2" for href in p2_links
    )

    detail_p2 = BeautifulSoup(client.get(p2_links[0]).text, "html.parser")
    back_a2 = detail_p2.select_one(".cq-back-pill-item a")
    assert back_a2 is not None
    assert back_a2["href"] == "/submissions?page=2"
    assert back_a2.get_text(strip=True) == "Bài viết của tôi"

    # Direct access & unsafe back params fall back to /activities
    for url in (
        f"/activities/{newest_id}",
        f"/activities/{newest_id}?back=//evil.example",
        f"/activities/{newest_id}?back=/submissions?page=201",
    ):
        d = BeautifulSoup(client.get(url).text, "html.parser")
        back = d.select_one(".cq-back-pill-item a")
        assert back is not None
        assert back["href"] == "/activities"


def test_bug06_submissions_pagination_stops_at_max_page(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BUG 06: max page hides 'Cũ hơn', keeps 'Mới hơn', explains limit; page 201 returns 422."""
    email = f"bug06-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    client = login_as(email)

    # Real bound: page 201 is rejected with 422
    assert client.get("/submissions?page=201").status_code == 422

    # Verify max-page navigation cap cleanly with _MAX_SUBMISSIONS_PAGE=2 and 101 items
    ts = now()
    with session_factory() as db:
        for i in range(101):
            db.add(
                RawAnnouncement(
                    id=uuid4(),
                    input_type=InputType.TEXT.value,
                    submitted_by=uid,
                    raw_text=f"Thông báo kiểm thử phân trang số {i} có đủ độ dài nội dung.",
                    reference_date=ts.date(),
                    fetch_status=FetchStatus.NOT_APPLICABLE.value,
                    status=RawStatus.DONE.value,
                    outcome=[],
                    created_at=ts + timedelta(seconds=i),
                )
            )
        db.commit()

    monkeypatch.setattr(ingestion_web, "_MAX_SUBMISSIONS_PAGE", 2)

    page1 = client.get("/submissions?page=1")
    assert page1.status_code == 200
    assert "/submissions?page=2" in page1.text
    assert "Cũ hơn" in page1.text

    page2 = client.get("/submissions?page=2")
    assert page2.status_code == 200
    assert "/submissions?page=1" in page2.text
    assert "/submissions?page=3" not in page2.text
    assert "Cũ hơn" not in page2.text
    assert "Chỉ hiển thị tối đa 2 trang lịch sử gần nhất." in page2.text
