"""Regression tests for QA fixes (#64, #66, #46) against real PostgreSQL and HTTP routes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.activity import ActivityEdit, SessionEdit
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    FetchStatus,
    InputType,
    PipelineOutcomeKind,
    RawStatus,
    RevisionReason,
    ValueSource,
)
from app.contracts.ingestion import FetchResult, PipelineOutcome
from app.core.errors import ValidationError
from app.core.timeutil import now, to_local
from app.models.catalog import Activity, ActivitySession
from app.models.ingestion import RawAnnouncement
from app.models.tracker import Participation
from app.modules.catalog import service as catalog_service
from app.modules.catalog.upsert import _CandidateChronologyError
from app.modules.ingestion import service as ingestion_service
from app.modules.tracker import service as tracker_service


def _csrf_in_form(html: str, action_prefix: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for form in soup.find_all("form"):
        action = str(form.get("action") or "")
        if action.startswith(action_prefix):
            field = form.find("input", {"name": "csrf_token"})
            if field and field.get("value"):
                return str(field["value"])
    raise AssertionError(f"CSRF token not found in form with action starting with {action_prefix}")


def _seed_published_activity(
    db: Session,
    *,
    owner: UUID,
    title: str,
    start_at: datetime,
    end_at: datetime | None,
    canonical_url: str | None = None,
    status: str = ActivityStatus.PUBLISHED.value,
) -> UUID:
    aid = uuid4()
    db.add(
        Activity(
            id=aid,
            title=title,
            status=status,
            created_by=owner,
            start_at=start_at,
            start_has_time=True,
            end_at=end_at,
            canonical_url=canonical_url,
            confidence_level="high",
            field_sources={f.value: ValueSource.USER.value for f in ActivityField},
        )
    )
    db.commit()
    return aid


def test_edit_rejects_inverted_schedule_and_renders_accessible_end_error(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """#64: Submitter edit rejects end_at < start_at (partial, full, session) without mutating."""
    owner_id = make_user("qa64-owner@example.test")
    app_client = login_as("qa64-owner@example.test")
    base_start = (now() + timedelta(days=10)).replace(hour=2, minute=0, second=0, microsecond=0)
    base_end = base_start + timedelta(hours=2)

    with session_factory() as db:
        aid = _seed_published_activity(
            db,
            owner=owner_id,
            title="Hội thảo kiểm thử ngày ngược",
            start_at=base_start,
            end_at=base_end,
        )

    # 1. Partial edit (only end_at moved before start_at) rejected cleanly with no revision.
    with session_factory() as db:
        with pytest.raises(ValidationError) as exc:
            catalog_service.apply_user_changes(
                db,
                owner_id,
                aid,
                ActivityEdit(end_at=base_start - timedelta(hours=1)),
                RevisionReason.SUBMITTER_EDIT,
            )
        assert "end" in exc.value.details
        db.rollback()

    # 2. Partial edit (only start_at moved after existing end_at) also rejected cleanly.
    with session_factory() as db:
        with pytest.raises(ValidationError) as exc:
            catalog_service.apply_user_changes(
                db,
                owner_id,
                aid,
                ActivityEdit(start_at=base_end + timedelta(hours=1), start_has_time=True),
                RevisionReason.SUBMITTER_EDIT,
            )
        assert "end" in exc.value.details
        db.rollback()

    # 3. Session with inverted end_at rejected with ActivityField.SESSIONS.
    with session_factory() as db:
        with pytest.raises(ValidationError) as exc:
            catalog_service.apply_user_changes(
                db,
                owner_id,
                aid,
                ActivityEdit(
                    sessions=[
                        SessionEdit(
                            label="Buổi 1",
                            start_at=base_start,
                            start_has_time=True,
                            end_at=base_start - timedelta(minutes=15),
                        )
                    ]
                ),
                RevisionReason.SUBMITTER_EDIT,
            )
        assert "sessions" in exc.value.details
        db.rollback()

    # 4. Overnight (end next day) and clearing optional end_at are both allowed.
    with session_factory.begin() as db:
        rev_overnight = catalog_service.apply_user_changes(
            db,
            owner_id,
            aid,
            ActivityEdit(end_at=base_start + timedelta(days=1, hours=1)),
            RevisionReason.SUBMITTER_EDIT,
        )
        assert rev_overnight is not None
    with session_factory.begin() as db:
        rev_clear = catalog_service.apply_user_changes(
            db,
            owner_id,
            aid,
            ActivityEdit(end_at=None),
            RevisionReason.SUBMITTER_EDIT,
        )
        assert rev_clear is not None
        assert db.get(Activity, aid).end_at is None

    # 5. HTTP POST /activities/{id}/edit returns 422 with aria-invalid & aria-describedby on #field-end-at.
    edit_page = app_client.get(f"/activities/{aid}/edit")
    assert edit_page.status_code == 200
    csrf = _csrf_in_form(edit_page.text, f"/activities/{aid}/edit")
    start_vn = to_local(base_start)
    bad_end_vn = start_vn - timedelta(days=1, hours=1)
    resp = app_client.post(
        f"/activities/{aid}/edit",
        data={
            "csrf_token": csrf,
            "title": "Hội thảo kiểm thử ngày ngược",
            "start_at": start_vn.strftime("%Y-%m-%dT%H:%M"),
            "end_at": bad_end_vn.strftime("%Y-%m-%dT%H:%M"),
        },
    )
    assert resp.status_code == 422
    soup = BeautifulSoup(resp.text, "html.parser")
    end_input = soup.find("input", {"id": "field-end-at"})
    assert end_input is not None
    assert end_input.get("aria-invalid") == "true"
    assert end_input.get("aria-describedby") == "field-end-at-error"
    end_err = soup.find("small", {"id": "field-end-at-error"})
    assert end_err is not None
    assert "Thời gian kết thúc không được trước thời gian bắt đầu." in end_err.get_text()


def test_corrupt_chronology_candidate_isolated_without_breaking_unrelated_create(
    app: object,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
) -> None:
    """#64: Pre-existing inverted-date candidate does not crash unrelated creation or hide valid matches."""
    del app
    owner_id = make_user("qa64-dedup@example.test")
    base_start = (now() + timedelta(days=12)).replace(hour=2, minute=0, second=0, microsecond=0)
    bad_end = base_start - timedelta(days=1)

    with session_factory() as db:
        # Pre-existing corrupt parent row (inverted dates)
        _seed_published_activity(
            db,
            owner=owner_id,
            title="Hoạt động lỗi ngày cũ A",
            start_at=base_start,
            end_at=bad_end,
            canonical_url="https://example.test/corrupt-a",
        )
        # Pre-existing corrupt session row on another activity
        bad_sess_aid = _seed_published_activity(
            db,
            owner=owner_id,
            title="Hoạt động lỗi buổi cũ B",
            start_at=base_start,
            end_at=base_start + timedelta(hours=2),
        )
        db.add(
            ActivitySession(
                id=uuid4(),
                activity_id=bad_sess_aid,
                position=0,
                label="Buổi hỏng",
                start_at=base_start,
                start_has_time=True,
                end_at=bad_end,
            )
        )
        db.commit()

    # Creating an unrelated valid activity in the same date window must succeed (no 500).
    with session_factory.begin() as db:
        outcome = catalog_service.create_manual_activity(
            db,
            owner_id,
            None,
            ActivityEdit(
                title="Ngày hội Khoa học Dữ liệu hợp lệ",
                start_at=base_start + timedelta(hours=3),
                start_has_time=True,
                end_at=base_start + timedelta(hours=5),
            ),
        )
        assert outcome.created is True
        assert outcome.activity_id is not None

    # Same canonical_url as the corrupt row must NOT silently drop the candidate and create a duplicate.
    from app.contracts.enums import AttendanceRequirement, ConfidenceLevel
    from app.contracts.extraction import EligibilityConstraints, NormalizedActivity

    with session_factory() as db:
        raw_id = uuid4()
        db.add(
            RawAnnouncement(
                id=raw_id,
                input_type=InputType.URL.value,
                submitted_by=owner_id,
                url="https://example.test/corrupt-a",
                raw_text="Thông báo cập nhật cùng URL",
                reference_date=to_local(now()).date(),
                fetch_status=FetchStatus.OK.value,
                status=RawStatus.RECEIVED.value,
                outcome=[],
            )
        )
        db.flush()
        with pytest.raises(_CandidateChronologyError):
            catalog_service.upsert_from_extraction(
                db,
                raw_id,
                NormalizedActivity(
                    title="Hoạt động lỗi ngày cũ A",
                    summary=None,
                    organizer=None,
                    format=None,
                    location_text=None,
                    campus_code=None,
                    online_platform=None,
                    start_at=base_start,
                    start_has_time=True,
                    end_at=base_start + timedelta(hours=2),
                    sessions=[],
                    attendance_requirement=AttendanceRequirement.UNKNOWN,
                    registration_url=None,
                    registration_deadline=None,
                    eligibility=EligibilityConstraints(),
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
                    needs_user_confirmation=False,
                    field_evidence={},
                ),
                owner_id,
                "https://example.test/corrupt-a",
            )
        db.rollback()


def test_tracker_hides_unpublished_activity_title_and_restores_on_republish(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """#66: Tracker never leaks pending_review/rejected titles via admin read."""
    user_b = make_user("qa66-author-b@example.test")
    base_start = (now() + timedelta(days=15)).replace(hour=2, minute=0, second=0, microsecond=0)
    with session_factory() as db:
        aid = _seed_published_activity(
            db,
            owner=user_b,
            title="Hoạt động công khai ban đầu",
            start_at=base_start,
            end_at=base_start + timedelta(hours=2),
        )

    user_a = make_user("qa66-follower-a@example.test")
    client_a = login_as("qa66-follower-a@example.test")
    with session_factory.begin() as db:
        tracker_service.track(db, user_a, aid)

    # Move activity to pending_review and rename to a secret unpublished title.
    secret_title = "TIÊU_ĐỀ_NỘI_BỘ_KHÔNG_ĐƯỢC_LỘ_66"
    with session_factory.begin() as db:
        act = db.get(Activity, aid)
        assert act is not None
        act.status = ActivityStatus.PENDING_REVIEW.value
        act.title = secret_title

    # Student A opens /tracker: zero leak, safe generic count, no contradictory empty state.
    resp = client_a.get("/tracker")
    assert resp.status_code == 200
    assert secret_title not in resp.text
    assert str(aid) not in resp.text
    assert "Hoạt động đang tạm ẩn hoặc đã gỡ" in resp.text
    assert "Một hoạt động bạn theo dõi hiện không khả dụng." in resp.text
    assert "Bạn chưa theo dõi hoạt động nào" not in resp.text

    # Student A opening /activities/{aid} gets 404.
    assert client_a.get(f"/activities/{aid}").status_code == 404

    # Creator B can still read their own pending activity.
    client_b = login_as("qa66-author-b@example.test")
    assert client_b.get(f"/activities/{aid}").status_code == 200

    # Republish -> Student A sees the activity again, no duplicate, no hidden banner.
    with session_factory.begin() as db:
        act = db.get(Activity, aid)
        assert act is not None
        act.status = ActivityStatus.PUBLISHED.value
    resp_after = client_a.get("/tracker")
    assert resp_after.status_code == 200
    assert secret_title in resp_after.text
    assert "Hoạt động đang tạm ẩn hoặc đã gỡ" not in resp_after.text
    with session_factory() as db:
        count = db.scalar(
            select(func.count())
            .select_from(Participation)
            .where(Participation.user_id == user_a, Participation.activity_id == aid)
        )
        assert count == 1


def test_failed_url_submission_shows_retry_button_only_for_fetch_failed(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#46: Retry URL button appears only for owner's fetch_status=failed URL and re-fetches in place."""
    owner_id = make_user("qa46-owner@example.test")
    app_client = login_as("qa46-owner@example.test")

    def _seed_raw(fetch_status: FetchStatus, input_type: InputType = InputType.URL) -> UUID:
        raw_id = uuid4()
        with session_factory() as db:
            db.add(
                RawAnnouncement(
                    id=raw_id,
                    input_type=input_type.value,
                    submitted_by=owner_id,
                    url="https://example.test/temporary-outage"
                    if input_type == InputType.URL
                    else None,
                    raw_text=None,
                    reference_date=to_local(now()).date(),
                    fetch_status=fetch_status.value,
                    fetch_error="Không thể kết nối máy chủ nguồn.",
                    status=RawStatus.FAILED.value,
                    outcome=[
                        PipelineOutcome(
                            kind=PipelineOutcomeKind.FAILED,
                            message_vi="Không thể kết nối máy chủ nguồn.",
                        ).model_dump(mode="json")
                    ],
                )
            )
            db.commit()
        return raw_id

    failed_id = _seed_raw(FetchStatus.FAILED)
    blocked_id = _seed_raw(FetchStatus.BLOCKED)
    unsupported_id = _seed_raw(FetchStatus.UNSUPPORTED)
    text_id = _seed_raw(FetchStatus.NOT_APPLICABLE, input_type=InputType.TEXT)

    # Full page + partial for fetch_status=FAILED show separate Thử tải lại form + paste/manual options.
    for path in (f"/submissions/{failed_id}", f"/partials/submission-status/{failed_id}"):
        res = app_client.get(path)
        assert res.status_code == 200
        assert "Thử tải lại" in res.text
        assert f'action="/submissions/{failed_id}/retry"' in res.text
        assert 'action="/submit/text"' in res.text
        assert f"/activities/new?from={failed_id}" in res.text

    # BLOCKED, UNSUPPORTED, and TEXT must NOT show Thử tải lại.
    for rid in (blocked_id, unsupported_id, text_id):
        res = app_client.get(f"/partials/submission-status/{rid}")
        assert res.status_code == 200
        assert "Thử tải lại" not in res.text

    # Retry URL: fail -> fail keeps same raw_id and failed state.
    page = app_client.get(f"/submissions/{failed_id}")
    csrf = _csrf_in_form(page.text, f"/submissions/{failed_id}/retry")
    monkeypatch.setattr(
        ingestion_service,
        "fetch_url",
        lambda url: FetchResult(
            status=FetchStatus.FAILED,
            text=None,
            final_url=url,
            published_date=None,
            error_code="timeout",
            error_vi="Máy chủ nguồn vẫn tạm gián đoạn.",
        ),
    )
    r_fail = app_client.post(
        f"/submissions/{failed_id}/retry",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r_fail.status_code in (302, 303)
    assert r_fail.headers["location"] == f"/submissions/{failed_id}"
    with session_factory() as db:
        row = db.get(RawAnnouncement, failed_id)
        assert row is not None
        assert row.status == RawStatus.FAILED.value
        assert row.fetch_status == FetchStatus.FAILED.value

    # Retry URL: fail -> ok updates raw_text, sets fetch_status=ok, queues pipeline on same raw_id.
    queued: list[UUID] = []
    monkeypatch.setattr(
        ingestion_service,
        "fetch_url",
        lambda url: FetchResult(
            status=FetchStatus.OK,
            text="Thông báo Ngày hội Nghiên cứu Khoa học HCMUS 2026 tổ chức tại cơ sở Nguyễn Văn Cừ.",
            final_url="https://example.test/temporary-outage",
            published_date=None,
            error_code=None,
            error_vi=None,
        ),
    )
    monkeypatch.setattr(
        ingestion_service, "process_raw_announcement", lambda rid: queued.append(rid)
    )
    r_ok = app_client.post(
        f"/submissions/{failed_id}/retry",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r_ok.status_code in (302, 303)
    assert r_ok.headers["location"] == f"/submissions/{failed_id}"
    assert queued == [failed_id]
    with session_factory() as db:
        row = db.get(RawAnnouncement, failed_id)
        assert row is not None
        assert row.fetch_status == FetchStatus.OK.value
        assert row.status == RawStatus.RECEIVED.value
        assert row.raw_text and "Nghiên cứu Khoa học" in row.raw_text
