"""PostgreSQL integration tests for integrated Plan 4A (M6 Catalog + M9 Moderation/Pipeline/UI)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.activity import ActivityEdit
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    FeedbackKind,
    NotificationType,
    PipelineOutcomeKind,
    RejectReason,
    RevisionReason,
)
from app.contracts.events import ActivityPublished
from app.contracts.extraction import NormalizedActivity
from app.core import events as core_events
from app.models.catalog import Activity, ActivityRevision
from app.models.ingestion import RawAnnouncement
from app.models.notifications import Notification
from app.models.platform import User
from app.modules.catalog import service as catalog_service
from app.modules.ingestion import service as ingestion_service
from app.modules.verification import service as verification_service


def _sample_edit(
    title: str = "Hội thảo AI cho sinh viên KHTN",
    *,
    organizer: str = "CLB AI HCMUS",
    location_text: str = "Hội trường I, 227 Nguyễn Văn Cừ",
    start_at: datetime | None = None,
) -> ActivityEdit:
    # Relative to now: a fixed date makes the activity "already started" and hides it from /activities.
    start = start_at or (datetime.now(UTC) + timedelta(days=10)).replace(second=0, microsecond=0)
    return ActivityEdit(
        title=title,
        summary="Buổi chia sẻ thực chiến về AI và ứng dụng cho sinh viên.",
        organizer=organizer,
        format=ActivityFormat.OFFLINE,
        location_text=location_text,
        start_at=start,
        start_has_time=True,
        end_at=start + timedelta(hours=2, minutes=30),
    )


def _sample_extraction(
    title: str = "Workshop Git & CI cho sinh viên",
    *,
    summary: str = "Thực hành Git, PR và CI/CD trong dự án nhóm.",
    organizer: str = "Đoàn khoa CNTT",
    location_text: str = "Phòng I.23, 227 Nguyễn Văn Cừ",
    start_at: datetime | None = None,
) -> NormalizedActivity:
    start = start_at or (datetime.now(UTC) + timedelta(days=13)).replace(second=0, microsecond=0)
    return NormalizedActivity(
        title=title,
        summary=summary,
        organizer=organizer,
        format=ActivityFormat.OFFLINE,
        location_text=location_text,
        campus_code="NVC",
        online_platform=None,
        start_at=start,
        start_has_time=True,
        end_at=start + timedelta(hours=2, minutes=30),
        sessions=[],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url=None,
        registration_deadline=None,
        eligibility={},  # type: ignore[arg-type]
        roles_offered=[],
        required_evidence=None,
        tags=[],
        explicit_drl=[],
        is_past_event=False,
        is_cancellation_notice=False,
        year_inferred=False,
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        field_evidence={},
        needs_user_confirmation=False,
    )


def _create_raw(db: Session, user_id: UUID, text: str, *, content_hash: str | None = None) -> UUID:
    row = RawAnnouncement(
        id=uuid4(),
        input_type="text",
        submitted_by=user_id,
        url=None,
        raw_text=text,
        content_hash=content_hash or uuid4().hex,
        reference_date=datetime(2026, 12, 5, tzinfo=UTC).date(),
        extraction_prompt_version="v1",
        fetch_status="not_applicable",
        status="done",
        outcome=[],
    )
    db.add(row)
    db.flush()
    return row.id


def test_admin_review_privacy_approve_reject_and_no_premature_publish_event(
    monkeypatch: pytest.MonkeyPatch,
    app,
    session_factory: sessionmaker[Session],
    make_user,
    login_as,
    csrf_for,
) -> None:
    monkeypatch.setenv("MODERATION_MODE", "admin_review")

    make_user("admin-int@hcmus.edu.vn", role="admin")
    sv1_id = make_user("sv1-int@hcmus.edu.vn")
    make_user("sv2-int@hcmus.edu.vn")

    published_events: list[ActivityPublished] = []
    core_events.subscribe(ActivityPublished, lambda ev: published_events.append(ev))

    # 1. Submitter creates a manual activity -> PENDING_REVIEW, NO ActivityPublished event emitted!
    with session_factory() as db:
        raw_id = _create_raw(db, sv1_id, "Thông báo hội thảo AI tại Hội trường I")
        outcome = catalog_service.create_manual_activity(
            db, sv1_id, raw_id, _sample_edit("Hội thảo AI mùa đông 2026")
        )
        db.commit()
        activity_id = outcome.activity_id
        assert outcome.status == ActivityStatus.PENDING_REVIEW

    assert not any(ev.activity_id == activity_id for ev in published_events)

    sv1_client: TestClient = login_as("sv1-int@hcmus.edu.vn")
    sv2_client: TestClient = login_as("sv2-int@hcmus.edu.vn")
    admin_client: TestClient = login_as("admin-int@hcmus.edu.vn")

    # 2. Privacy: submitter sees own pending_review (200); other student gets 404 & hidden in /activities
    resp_owner = sv1_client.get(f"/activities/{activity_id}")
    assert resp_owner.status_code == 200
    assert "Chờ duyệt" in resp_owner.text

    assert sv2_client.get(f"/activities/{activity_id}").status_code == 404
    assert "Hội thảo AI mùa đông 2026" not in sv2_client.get("/activities").text

    # 3. RBAC: non-admin cannot access /admin/moderation
    assert sv1_client.get("/admin/moderation").status_code == 403
    assert sv2_client.get("/admin/moderation").status_code == 403

    # 4. The queue shows the source text without the submitter's account email.
    queue_resp = admin_client.get("/admin/moderation")
    assert queue_resp.status_code == 200
    assert "Hội thảo AI mùa đông 2026" in queue_resp.text
    assert "Thông báo hội thảo AI tại Hội trường I" in queue_resp.text
    assert "sv1-int@hcmus.edu.vn" not in queue_resp.text

    # 5. Admin approves -> becomes PUBLISHED, ActivityPublished fires NOW, submitter notified with MODERATION_DECISION
    approve_resp = admin_client.post(
        f"/admin/moderation/{activity_id}/approve",
        data={"csrf_token": csrf_for(admin_client), "note_vi": "Đã xác minh từ CLB"},
        follow_redirects=False,
    )
    assert approve_resp.status_code == 303
    assert "done=approved" in approve_resp.headers["location"]

    assert any(ev.activity_id == activity_id for ev in published_events)
    assert sv2_client.get(f"/activities/{activity_id}").status_code == 200
    assert "Hội thảo AI mùa đông 2026" in sv2_client.get("/activities").text

    with session_factory() as db:
        row = db.get(Activity, activity_id)
        assert row is not None and row.status == ActivityStatus.PUBLISHED.value
        revs = db.scalars(
            select(ActivityRevision).where(ActivityRevision.activity_id == activity_id)
        ).all()
        assert any(r.reason == RevisionReason.ADMIN_MODERATION.value for r in revs)
        notifs = db.scalars(
            select(Notification).where(
                Notification.user_id == sv1_id,
                Notification.type == NotificationType.MODERATION_DECISION.value,
                Notification.activity_id == activity_id,
            )
        ).all()
        assert len(notifs) == 1

    # 6. Reject flow: blank reason -> 422; valid reason -> REJECTED + ADMIN_REJECTED + notification
    with session_factory() as db:
        out2 = catalog_service.create_manual_activity(
            db,
            sv1_id,
            None,
            _sample_edit(
                "Quảng cáo khóa học ngoài trường",
                organizer="Trung tâm XYZ",
                location_text="Online Zoom",
                start_at=datetime(2026, 12, 28, 12, 0, tzinfo=UTC),
            ),
        )
        db.commit()
        bad_id = out2.activity_id
        assert out2.status == ActivityStatus.PENDING_REVIEW

    blank_reject = admin_client.post(
        f"/admin/moderation/{bad_id}/reject",
        data={"csrf_token": csrf_for(admin_client), "reason_vi": "   "},
        follow_redirects=False,
    )
    assert blank_reject.status_code == 422

    ok_reject = admin_client.post(
        f"/admin/moderation/{bad_id}/reject",
        data={
            "csrf_token": csrf_for(admin_client),
            "reason_vi": "Không phải hoạt động sinh viên HCMUS.",
        },
        follow_redirects=False,
    )
    assert ok_reject.status_code == 303
    assert "done=rejected" in ok_reject.headers["location"]

    with session_factory() as db:
        bad_row = db.get(Activity, bad_id)
        assert bad_row is not None
        assert bad_row.status == ActivityStatus.REJECTED.value
        assert bad_row.reject_reason == RejectReason.ADMIN_REJECTED.value
        notifs = db.scalars(
            select(Notification).where(
                Notification.user_id == sv1_id,
                Notification.activity_id == bad_id,
                Notification.type == NotificationType.MODERATION_DECISION.value,
            )
        ).all()
        assert len(notifs) == 1
        assert "Không phải hoạt động sinh viên HCMUS." in notifs[0].message_vi


def test_duplicate_of_already_published_activity_stays_published_in_admin_review(
    monkeypatch: pytest.MonkeyPatch,
    app,
    session_factory: sessionmaker[Session],
    make_user,
    login_as,
    csrf_for,
) -> None:
    """Regression test for the M9 bug: re-submitting a duplicate of an approved PUBLISHED activity
    (either reworded via extraction OR verbatim via reused_previous) must NEVER demote it back to PENDING_REVIEW."""
    monkeypatch.setenv("MODERATION_MODE", "admin_review")

    make_user("admin-dup@hcmus.edu.vn", role="admin")
    sv1_id = make_user("sv1-dup@hcmus.edu.vn")
    sv2_id = make_user("sv2-dup@hcmus.edu.vn")
    sv3_id = make_user("sv3-dup@hcmus.edu.vn")

    # 1. SV1 submits via extraction -> enters PENDING_REVIEW
    act1 = _sample_extraction(
        "Ngày hội Nghiên cứu Khoa học KHTN 2026",
        summary="Trưng bày đề tài và giao lưu nghiên cứu khoa học sinh viên.",
    )
    with session_factory() as db:
        raw1 = _create_raw(db, sv1_id, "Ngày hội Nghiên cứu Khoa học KHTN 2026 tại Hội trường I")
        out1 = catalog_service.upsert_from_extraction(
            db, raw1, act1, sv1_id, "https://fit.hcmus.edu.vn/nckh-2026", batch_activity_count=1
        )
        db.commit()
        aid = out1.activity_id
        assert out1.created is True
        assert out1.status == ActivityStatus.PENDING_REVIEW

    # 2. Admin approves -> PUBLISHED
    admin_client = login_as("admin-dup@hcmus.edu.vn")
    resp = admin_client.post(
        f"/admin/moderation/{aid}/approve",
        data={"csrf_token": csrf_for(admin_client)},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    # 3. SV2 submits a reworded duplicate of the SAME activity -> MUST stay PUBLISHED!
    act2_reworded = _sample_extraction(
        "Ngày hội Nghiên cứu Khoa học KHTN 2026",
        summary="Chương trình giới thiệu đề tài NCKH cho sinh viên toàn trường.",
    )
    with session_factory() as db:
        raw2 = _create_raw(db, sv2_id, "Mọi người nhớ đi Ngày hội NCKH KHTN 2026 nhé!")
        out2 = catalog_service.upsert_from_extraction(
            db,
            raw2,
            act2_reworded,
            sv2_id,
            "https://fit.hcmus.edu.vn/nckh-2026",
            batch_activity_count=1,
        )
        db.commit()
        assert out2.activity_id == aid
        assert out2.created is False
        assert out2.status == ActivityStatus.PUBLISHED

    # Verify still visible publicly to SV3
    sv3_client = login_as("sv3-dup@hcmus.edu.vn")
    assert sv3_client.get(f"/activities/{aid}").status_code == 200
    assert "Ngày hội Nghiên cứu Khoa học KHTN 2026" in sv3_client.get("/activities").text

    # 4. SV3 submits verbatim identical text -> reused_previous MUST ALSO keep it PUBLISHED!
    with session_factory() as db:
        raw_orig = db.get(RawAnnouncement, raw1)
        assert raw_orig is not None
        raw_orig.extraction_prompt_version = "v1"
        raw_orig.outcome = [
            {
                "kind": PipelineOutcomeKind.PENDING_REVIEW.value,
                "activity_id": str(aid),
                "message_vi": "ok",
            }
        ]
        db.commit()

    with session_factory() as db:
        # Force prompt version match to hit _create_reused_previous_submission
        from app.modules.extraction import service as extraction_service

        orig = db.get(RawAnnouncement, raw1)
        assert orig is not None
        orig.extraction_prompt_version = extraction_service.current_prompt_version()
        from app.modules.ingestion.content import normalize_and_validate_text

        norm_text, norm_hash = normalize_and_validate_text(
            "Ngày hội Nghiên cứu Khoa học KHTN 2026 tại Hội trường I — thông báo chính thức cho sinh viên."
        )
        orig.raw_text = norm_text
        orig.content_hash = norm_hash
        db.commit()

        sub = ingestion_service.submit_text(db, sv3_id, norm_text)
        assert sub.outcomes[0].kind == PipelineOutcomeKind.REUSED_PREVIOUS
        assert sub.outcomes[0].activity_id == aid
        row = db.get(Activity, aid)
        assert row is not None and row.status == ActivityStatus.PUBLISHED.value


def test_reused_previous_never_leaks_foreign_pending_review_link(
    monkeypatch: pytest.MonkeyPatch,
    app,
    session_factory: sessionmaker[Session],
    make_user,
) -> None:
    """When SV2 pastes verbatim text matching SV1's PENDING_REVIEW submission in admin_review mode,
    SV2 must NOT receive SV1's pending activity_id (which would 404 and leak existence)."""
    monkeypatch.setenv("MODERATION_MODE", "admin_review")

    sv1_id = make_user("sv1-reuse@hcmus.edu.vn")
    sv2_id = make_user("sv2-reuse@hcmus.edu.vn")

    from app.modules.extraction import service as extraction_service
    from app.modules.ingestion.content import normalize_and_validate_text

    norm_text, norm_hash = normalize_and_validate_text(
        "Thông báo Seminar An toàn Thông tin KHTN 2026 tổ chức tại phòng E.204 vào sáng thứ Bảy."
    )

    with session_factory() as db:
        raw1 = _create_raw(db, sv1_id, norm_text, content_hash=norm_hash)
        out1 = catalog_service.create_manual_activity(
            db, sv1_id, raw1, _sample_edit("Seminar An toàn Thông tin KHTN 2026")
        )
        raw_row = db.get(RawAnnouncement, raw1)
        assert raw_row is not None
        raw_row.extraction_prompt_version = extraction_service.current_prompt_version()
        raw_row.outcome = [
            {
                "kind": PipelineOutcomeKind.PENDING_REVIEW.value,
                "activity_id": str(out1.activity_id),
                "message_vi": "Đang chờ duyệt",
            }
        ]
        db.commit()
        assert out1.status == ActivityStatus.PENDING_REVIEW

    # SV2 submits the exact same text -> outcome must be PENDING_REVIEW with activity_id=None!
    with session_factory() as db:
        sub2 = ingestion_service.submit_text(db, sv2_id, norm_text)
        assert len(sub2.outcomes) == 1
        assert sub2.outcomes[0].kind == PipelineOutcomeKind.PENDING_REVIEW
        assert sub2.outcomes[0].activity_id is None


def test_hybrid_mode_auto_approves_after_two_independent_eligible_sources(
    monkeypatch: pytest.MonkeyPatch,
    app,
    session_factory: sessionmaker[Session],
    make_user,
) -> None:
    monkeypatch.setenv("MODERATION_MODE", "hybrid")

    old_created = datetime.now(UTC) - timedelta(hours=48)
    new_created = datetime.now(UTC) - timedelta(hours=2)

    u1 = make_user("old1-hyb@hcmus.edu.vn")
    u2 = make_user("old2-hyb@hcmus.edu.vn")
    u_fresh = make_user("fresh-hyb@hcmus.edu.vn")

    with session_factory() as db:
        for uid, ts in ((u1, old_created), (u2, old_created), (u_fresh, new_created)):
            user_row = db.get(User, uid)
            assert user_row is not None
            user_row.created_at = ts
        db.commit()

    act = _sample_extraction("Workshop Git & CI 2026")

    # 1st eligible user -> PENDING_REVIEW
    with session_factory() as db:
        raw1 = _create_raw(db, u1, "Workshop Git & CI 2026")
        out1 = catalog_service.upsert_from_extraction(
            db, raw1, act, u1, "https://fit.hcmus.edu.vn/git-ci", batch_activity_count=1
        )
        db.commit()
        assert out1.created is True
        assert out1.status == ActivityStatus.PENDING_REVIEW

    # Fresh account (< 24h) submits same -> NOT counted, stays PENDING_REVIEW
    with session_factory() as db:
        raw_fresh = _create_raw(db, u_fresh, "Workshop Git & CI 2026 (bản 2)")
        out_fresh = catalog_service.upsert_from_extraction(
            db, raw_fresh, act, u_fresh, "https://fit.hcmus.edu.vn/git-ci", batch_activity_count=1
        )
        db.commit()
        assert out_fresh.activity_id == out1.activity_id
        assert out_fresh.created is False
        assert out_fresh.status == ActivityStatus.PENDING_REVIEW

    # 2nd eligible user (>= 24h) submits same -> auto-promoted to PUBLISHED
    with session_factory() as db:
        raw2 = _create_raw(db, u2, "Workshop Git & CI 2026 (xác nhận độc lập)")
        out2 = catalog_service.upsert_from_extraction(
            db, raw2, act, u2, "https://fit.hcmus.edu.vn/git-ci", batch_activity_count=1
        )
        db.commit()
        assert out2.activity_id == out1.activity_id
        assert out2.created is False
        assert out2.status == ActivityStatus.PUBLISHED


def test_report_escalation_hides_published_activity_and_keeps_feedback_response_ok(
    monkeypatch: pytest.MonkeyPatch,
    app,
    session_factory: sessionmaker[Session],
    make_user,
) -> None:
    monkeypatch.setenv("MODERATION_MODE", "open")
    submitter = make_user("sub-esc@hcmus.edu.vn")
    r1 = make_user("rep1-esc@hcmus.edu.vn")
    r2 = make_user("rep2-esc@hcmus.edu.vn")

    with session_factory() as db:
        out = catalog_service.create_manual_activity(
            db, submitter, None, _sample_edit("Ngày hội việc làm KHTN 2026")
        )
        db.commit()
        aid = out.activity_id
        assert out.status == ActivityStatus.PUBLISHED

    monkeypatch.setenv("MODERATION_MODE", "admin_review")

    with session_factory() as db:
        summary1 = verification_service.submit_feedback(
            db, r1, aid, FeedbackKind.WRONG, ActivityField.LOCATION, "Phòng F.102"
        )
        db.commit()
        assert summary1 is not None
        row = db.get(Activity, aid)
        assert row is not None and row.status == ActivityStatus.PUBLISHED.value

    # 2nd reporter -> returns FeedbackSummary cleanly (no 404) AND hides activity back to PENDING_REVIEW
    with session_factory() as db:
        summary2 = verification_service.submit_feedback(
            db, r2, aid, FeedbackKind.WRONG, ActivityField.LOCATION, "Phòng F.102"
        )
        db.commit()
        assert summary2 is not None
        row = db.get(Activity, aid)
        assert row is not None and row.status == ActivityStatus.PENDING_REVIEW.value


def test_all_contributors_notified_and_submissions_page_synced_on_approve_and_reject(
    monkeypatch: pytest.MonkeyPatch,
    app,
    session_factory: sessionmaker[Session],
    make_user,
    login_as,
    csrf_for,
) -> None:
    monkeypatch.setenv("MODERATION_MODE", "admin_review")
    user_a = make_user("contrib-a@hcmus.edu.vn")
    user_b = make_user("contrib-b@hcmus.edu.vn")
    admin_uid = make_user("contrib-admin@hcmus.edu.vn")
    with session_factory() as db:
        adm = db.get(User, admin_uid)
        assert adm is not None
        adm.role = "admin"
        db.commit()

    # --- Case 1: A and B submit same pending activity; Admin APPROVES -> both notified & B sees live link ---
    text_a = (
        "THÔNG BÁO (bản A): Ngày hội Robotics HCMUS 2026 diễn ra ngày 22/12/2026 "
        "tại Hội trường I cơ sở Nguyễn Văn Cừ, cộng 4 điểm rèn luyện."
    )
    text_b = (
        "THÔNG BÁO (bản B): Bạn nào đi Ngày hội Robotics HCMUS 2026 ngày 22/12/2026 "
        "tại Hội trường I cơ sở Nguyễn Văn Cừ thì đăng ký nhé."
    )
    with session_factory() as db:
        raw_a = RawAnnouncement(
            id=uuid4(),
            input_type="text",
            submitted_by=user_a,
            raw_text=text_a,
            reference_date=datetime(2026, 12, 5, tzinfo=UTC).date(),
            fetch_status="not_applicable",
            status="done",
            outcome=[],
            created_at=datetime.now(UTC),
        )
        db.add(raw_a)
        db.flush()
        out_a = catalog_service.upsert_from_extraction(
            db,
            raw_a.id,
            _sample_extraction("Ngày hội Robotics HCMUS 2026"),
            user_a,
            None,
        )
        assert out_a.status == ActivityStatus.PENDING_REVIEW
        aid_approve = out_a.activity_id
        raw_a.outcome = [
            {
                "kind": PipelineOutcomeKind.PENDING_REVIEW.value,
                "activity_id": str(aid_approve),
                "message_vi": "Hoạt động đang chờ quản trị viên duyệt.",
            }
        ]

        raw_b = RawAnnouncement(
            id=uuid4(),
            input_type="text",
            submitted_by=user_b,
            raw_text=text_b,
            reference_date=datetime(2026, 12, 5, tzinfo=UTC).date(),
            fetch_status="not_applicable",
            status="done",
            outcome=[],
            created_at=datetime.now(UTC),
        )
        db.add(raw_b)
        db.flush()
        out_b = catalog_service.upsert_from_extraction(
            db,
            raw_b.id,
            _sample_extraction("Ngày hội Robotics HCMUS 2026"),
            user_b,
            None,
        )
        assert out_b.activity_id == aid_approve
        assert out_b.status == ActivityStatus.PENDING_REVIEW
        raw_b.outcome = [
            {
                "kind": PipelineOutcomeKind.PENDING_REVIEW.value,
                "activity_id": None,
                "message_vi": "Bài đăng đang chờ quản trị viên duyệt trước khi công khai.",
            }
        ]
        db.commit()

    client_a = login_as("contrib-a@hcmus.edu.vn")
    client_b = login_as("contrib-b@hcmus.edu.vn")
    admin_client = login_as("contrib-admin@hcmus.edu.vn")

    # Before approval: A sees A's text + link; B sees B's text + "Chờ duyệt" badge + NO link to A's activity
    subs_a_before = client_a.get("/submissions")
    assert subs_a_before.status_code == 200
    assert "bản A" in subs_a_before.text
    assert f"/activities/{aid_approve}" in subs_a_before.text

    subs_b_before = client_b.get("/submissions")
    assert subs_b_before.status_code == 200
    assert "bản B" in subs_b_before.text
    assert "bản A" not in subs_b_before.text
    assert "Chờ duyệt" in subs_b_before.text
    assert f"/activities/{aid_approve}" not in subs_b_before.text

    # Admin approves
    resp_ok = admin_client.post(
        f"/admin/moderation/{aid_approve}/approve",
        data={"csrf_token": csrf_for(admin_client), "note_vi": "Đã xác minh."},
        follow_redirects=False,
    )
    assert resp_ok.status_code == 303

    # BOTH A and B received MODERATION_DECISION notifications
    with session_factory() as db:
        notifs_a = list(
            db.scalars(
                select(Notification).where(
                    Notification.user_id == user_a,
                    Notification.activity_id == aid_approve,
                    Notification.type == NotificationType.MODERATION_DECISION.value,
                )
            ).all()
        )
        notifs_b = list(
            db.scalars(
                select(Notification).where(
                    Notification.user_id == user_b,
                    Notification.activity_id == aid_approve,
                    Notification.type == NotificationType.MODERATION_DECISION.value,
                )
            ).all()
        )
        assert len(notifs_a) == 1
        assert len(notifs_b) == 1

    # After approval: B's /submissions now shows clickable link to the public activity!
    subs_b_after = client_b.get("/submissions")
    assert subs_b_after.status_code == 200
    assert "bản B" in subs_b_after.text
    assert f"/activities/{aid_approve}" in subs_b_after.text

    # --- Case 2: A and B submit same pending activity; Admin REJECTS -> both notified & B sees reason ---
    with session_factory() as db:
        raw_a2 = RawAnnouncement(
            id=uuid4(),
            input_type="text",
            submitted_by=user_a,
            raw_text="Thông báo sự kiện không hợp lệ (bản A2) sẽ bị từ chối.",
            reference_date=datetime(2026, 12, 5, tzinfo=UTC).date(),
            fetch_status="not_applicable",
            status="done",
            outcome=[],
            created_at=datetime.now(UTC),
        )
        raw_a_id = raw_a2.id
        db.add(raw_a2)
        db.flush()
        out_a2 = catalog_service.upsert_from_extraction(
            db,
            raw_a2.id,
            _sample_extraction(
                "Sự kiện quảng cáo ngoài trường 2026",
                start_at=datetime(2026, 12, 25, 2, 0, tzinfo=UTC),
            ),
            user_a,
            None,
        )
        aid_reject = out_a2.activity_id
        raw_a2.outcome = [
            {
                "kind": PipelineOutcomeKind.PENDING_REVIEW.value,
                "activity_id": str(aid_reject),
                "message_vi": "Hoạt động đang chờ quản trị viên duyệt.",
            }
        ]

        raw_b2 = RawAnnouncement(
            id=uuid4(),
            input_type="text",
            submitted_by=user_b,
            raw_text="Thông báo sự kiện không hợp lệ (bản B2) gửi lại.",
            reference_date=datetime(2026, 12, 5, tzinfo=UTC).date(),
            fetch_status="not_applicable",
            status="done",
            outcome=[],
            created_at=datetime.now(UTC),
        )
        raw_b_id = raw_b2.id
        db.add(raw_b2)
        db.flush()
        out_b2 = catalog_service.upsert_from_extraction(
            db,
            raw_b2.id,
            _sample_extraction(
                "Sự kiện quảng cáo ngoài trường 2026",
                start_at=datetime(2026, 12, 25, 2, 0, tzinfo=UTC),
            ),
            user_b,
            None,
        )
        assert out_b2.activity_id == aid_reject
        raw_b2.outcome = [
            {
                "kind": PipelineOutcomeKind.PENDING_REVIEW.value,
                "activity_id": None,
                "message_vi": "Bài đăng đang chờ quản trị viên duyệt trước khi công khai.",
            }
        ]
        db.commit()

    resp_rej = admin_client.post(
        f"/admin/moderation/{aid_reject}/reject",
        data={
            "csrf_token": csrf_for(admin_client),
            "reason_preset": "not_student_activity",
            "reason_vi": "",
        },
        follow_redirects=False,
    )
    assert resp_rej.status_code == 303

    # BOTH A and B received rejection notification
    with session_factory() as db:
        rej_a = list(
            db.scalars(
                select(Notification).where(
                    Notification.user_id == user_a,
                    Notification.activity_id == aid_reject,
                    Notification.type == NotificationType.MODERATION_DECISION.value,
                )
            ).all()
        )
        rej_b = list(
            db.scalars(
                select(Notification).where(
                    Notification.user_id == user_b,
                    Notification.activity_id == aid_reject,
                    Notification.type == NotificationType.MODERATION_DECISION.value,
                )
            ).all()
        )
        assert len(rej_a) == 1
        assert len(rej_b) == 1
        assert "Không phải hoạt động dành cho sinh viên" in rej_b[0].message_vi

    # B's /submissions shows rejection reason and NO link to A's rejected activity
    subs_b_rej = client_b.get("/submissions")
    assert subs_b_rej.status_code == 200
    assert "bản B2" in subs_b_rej.text
    assert "Không phải hoạt động dành cho sinh viên" in subs_b_rej.text
    assert f"/activities/{aid_reject}" not in subs_b_rej.text
    for client, raw_id in ((client_a, raw_a_id), (client_b, raw_b_id)):
        html = BeautifulSoup(client.get("/submissions").text, "html.parser")
        row = html.select_one(f'a.post-action[href="/submissions/{raw_id}"]').find_parent("article")
        assert row.select_one(".post-state").get_text(strip=True) == "Đã từ chối"
        assert "chờ" not in row.get_text().casefold()
        assert str(aid_reject) not in str(row)
        for url in (f"/submissions/{raw_id}", f"/partials/submission-status/{raw_id}"):
            result = client.get(url)
            assert result.status_code == 200 and "Đã từ chối" in result.text
            assert str(aid_reject) not in result.text
