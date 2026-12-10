"""Test the M6 router against the production app factory and PostgreSQL."""

from datetime import date, timedelta
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from bs4 import BeautifulSoup

from app.contracts.activity import ActivityEdit, ActivitySearchQuery
from app.contracts.enums import ActivityStatus, RevisionReason
from app.contracts.events import RegulationActivated
from app.core import timeutil
from app.models.catalog import Activity
from app.modules.catalog import service
from app.modules.drl import handlers as drl_handlers
from app.modules.tracker import handlers as tracker_handlers


def test_catalogue_wiring_saves_an_activity_and_protects_pending(
    make_client, make_user, login_as, session_factory, monkeypatch
):
    monkeypatch.setattr(drl_handlers, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(tracker_handlers, "session_factory", session_factory)
    owner_id = make_user("catalogue-owner@example.test")
    owner = login_as("catalogue-owner@example.test")
    other = login_as("catalogue-other@example.test")
    start = timeutil.now() + timedelta(days=1)
    with session_factory.begin() as db:
        published = service.create_manual_activity(
            db,
            owner_id,
            None,
            ActivityEdit(
                title="Hội thảo catalogue",
                start_at=start,
                start_has_time=True,
                location_text="Phòng C",
            ),
        )
        assert published.status == ActivityStatus.PUBLISHED
        service.apply_user_changes(
            db,
            owner_id,
            published.activity_id,
            ActivityEdit(location_text="Phòng A"),
            RevisionReason.SUBMITTER_EDIT,
        )
        pending = Activity(
            title="Hoạt động cần xác nhận",
            status="pending_confirmation",
            confidence_level="high",
            created_by=owner_id,
        )
        db.add(pending)
        db.flush()
        pending_id = pending.id

    # Guests may browse (2026-12-08): published only, personal panels replaced by a login prompt.
    guest = make_client()
    guest_list = guest.get("/activities", params={"text": "hoi thao"})
    assert guest_list.status_code == 200 and "Hội thảo catalogue" in guest_list.text
    assert "Hoạt động cần xác nhận" not in guest_list.text
    guest_detail = guest.get(f"/activities/{published.activity_id}")
    assert guest_detail.status_code == 200 and "Phòng A" in guest_detail.text
    assert "Đăng nhập để theo dõi và kiểm tra trùng lịch." in guest_detail.text
    assert "/partials/feedback/" not in guest_detail.text
    assert "/partials/track-button/" not in guest_detail.text
    assert guest.get(f"/activities/{pending_id}").status_code == 404
    assert guest.get(f"/partials/revisions/{published.activity_id}").status_code == 303
    page = owner.get("/activities", params={"date_from": "", "date_to": "", "text": "hoi thao"})
    assert page.status_code == 200 and "Hội thảo catalogue" in page.text
    assert "Hoạt động cần xác nhận" not in page.text
    detail = other.get(f"/activities/{published.activity_id}")
    assert detail.status_code == 200 and "Phòng A" in detail.text
    history = other.get(
        f"/partials/revisions/{published.activity_id}", headers={"HX-Request": "true"}
    )
    assert history.status_code == 200 and "Phòng C" in history.text
    pending_detail = owner.get(f"/activities/{pending_id}")
    assert pending_detail.status_code == 200
    assert "Lịch sử chỉ hiển thị sau khi hoạt động được công bố." in pending_detail.text
    assert f'hx-get="/partials/revisions/{pending_id}"' not in pending_detail.text
    assert other.get(f"/activities/{pending_id}").status_code == 404
    assert owner.get(f"/partials/revisions/{pending_id}").status_code == 404
    assert owner.get(f"/activities/{uuid4()}").status_code == 404


def test_reversed_catalogue_dates_mark_only_the_start_field(login_as):
    client = login_as("catalogue-owner@example.test")
    params = {
        "date_from": "2026-12-10",
        "date_to": "2026-12-05",
        "text": "hoi thao",
        "formats": "offline",
    }

    invalid = client.get("/activities", params=params)
    assert invalid.status_code == 422
    assert 'id="catalog-filter-form"' in invalid.text
    assert 'name="date_from" value="2026-12-10" aria-invalid="true"' in invalid.text
    assert 'name="date_to" value="2026-12-05"' in invalid.text
    assert 'name="text" value="hoi thao"' in invalid.text
    assert 'name="formats" value="offline" checked' in invalid.text
    assert 'aria-label="Danh sách kết quả"' not in invalid.text
    assert "date_from &gt; date_to" not in invalid.text

    corrected = client.get("/activities", params={**params, "date_to": params["date_from"]})
    assert corrected.status_code == 200
    assert 'name="date_from" value="2026-12-10" aria-invalid="true"' not in corrected.text
    assert 'aria-label="Danh sách kết quả"' in corrected.text


def test_catalogue_date_overlap_and_past_toggle(make_client, session_factory, freeze_now):
    now = freeze_now("2026-12-10T02:00:00+00:00")
    # December 10 in Vietnam begins at 17:00 UTC on December 9.
    lower = now - timedelta(hours=9)
    upper = lower + timedelta(days=1)
    with session_factory.begin() as db:
        records = {
            "Ongoing": (lower - timedelta(days=10), upper + timedelta(days=20), "published"),
            "Only start": (lower, None, "published"),
            "Ended at opening": (lower - timedelta(hours=1), lower, "published"),
            "Ended during date": (
                lower + timedelta(hours=1),
                lower + timedelta(hours=2),
                "published",
            ),
            "Starts next day": (upper, None, "published"),
            "Before date without an end": (lower - timedelta(days=1), None, "published"),
            "No start": (None, upper, "published"),
            "Pending": (lower, upper, "pending_review"),
            "Private": (lower, upper, "pending_confirmation"),
            "Rejected": (lower, upper, "rejected"),
        }
        ids = {}
        for title, (start, end, status) in records.items():
            activity = Activity(
                title=f"Overlap {title}",
                status=status,
                confidence_level="high",
                start_at=start,
                end_at=end,
                start_has_time=start is not None,
            )
            db.add(activity)
            db.flush()
            ids[title] = str(activity.id)

    client = make_client()
    filters = {
        "date_from": "2026-12-10",
        "date_to": "2026-12-10",
        "text": "Overlap",
        "status": "all",
        "page_size": "1",
    }

    def results(url, *, params=None):
        response = client.get(url, params=params)
        assert response.status_code == 200, response.text[:500]
        return BeautifulSoup(response.text, "html.parser")

    def row_ids(page):
        return [item["data-activity-id"] for item in page.select(".activity-card")]

    upcoming = results("/activities", params=filters)
    assert row_ids(upcoming) == [ids["Ongoing"]]
    assert upcoming.select_one(".results-count").get_text(strip=True) == "2 hoạt động"
    assert row_ids(results("/activities", params=filters | {"page": 2})) == [ids["Only start"]]
    page_two = results("/activities", params=filters | {"page": 2})
    toggle = page_two.find("a", string="Xem cả hoạt động đã diễn ra")["href"]
    assert parse_qs(urlsplit(toggle).query) == {
        key: [value] for key, value in (filters | {"page": "1", "include_past": "true"}).items()
    }
    history = results(toggle)
    assert history.select_one(".results-count").get_text(strip=True) == "3 hoạt động"
    found = row_ids(history)
    for page in (2, 3):
        found += row_ids(
            results("/activities", params=filters | {"page": page, "include_past": True})
        )
    assert found == [ids["Ongoing"], ids["Only start"], ids["Ended during date"]]
    assert (
        results(history.find("a", string="Ẩn hoạt động đã diễn ra")["href"])
        .select_one(".results-count")
        .get_text(strip=True)
        == "2 hoạt động"
    )

    # Calendar and other consumers of the public service still filter by start date.
    with session_factory() as db:
        start_only = service.search_activities(
            db, ActivitySearchQuery(date_from=date(2026, 12, 10), date_to=date(2026, 12, 10))
        )
    assert [str(item.id) for item in start_only.items] == [ids["Only start"]]


def test_regulation_recheck_reaches_published_activity_without_end(
    app, session_factory, monkeypatch
):
    now = timeutil.now()
    monkeypatch.setattr(drl_handlers, "now", lambda: now)
    monkeypatch.setattr(drl_handlers, "get_session_factory", lambda: session_factory)
    evaluate = Mock()
    monkeypatch.setattr(drl_handlers, "evaluate_activity", evaluate)

    with session_factory.begin() as db:
        unknown_id, active_id = uuid4(), uuid4()
        db.add_all(
            [
                Activity(
                    id=activity_id,
                    title=title,
                    start_at=now + delta,
                    start_has_time=True,
                    end_at=end,
                    status=status.value,
                    confidence_level="high",
                )
                for activity_id, title, delta, end, status in (
                    (unknown_id, "Unknown end", -timedelta(days=1), None, ActivityStatus.PUBLISHED),
                    (
                        active_id,
                        "Known end",
                        timedelta(0),
                        now + timedelta(days=1),
                        ActivityStatus.PUBLISHED,
                    ),
                    (uuid4(), "Ended now", -timedelta(days=1), now, ActivityStatus.PUBLISHED),
                    (uuid4(), "Cancelled", timedelta(days=1), None, ActivityStatus.CANCELLED),
                )
            ]
        )

    with session_factory() as db:
        activities = service.list_recommendable_activities(db, now)
    assert [(item.id, item.end_at) for item in activities] == [
        (unknown_id, None),
        (active_id, now + timedelta(days=1)),
    ]
    drl_handlers.on_regulation_activated(RegulationActivated(regulation_version_id=uuid4()))
    assert [entry.args[1] for entry in evaluate.call_args_list] == [unknown_id, active_id]
    assert [entry.kwargs for entry in evaluate.call_args_list] == [{"force": True}, {"force": True}]


def test_catalogue_handles_vietnam_pg_session_timezone(
    make_user, login_as, session_factory, monkeypatch
):
    from datetime import UTC, datetime

    from sqlalchemy import text

    from app.contracts.activity import ActivitySearchQuery

    monkeypatch.setattr(drl_handlers, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(tracker_handlers, "session_factory", session_factory)
    owner_id = make_user("vn-tz-owner@example.test")
    owner = login_as("vn-tz-owner@example.test")
    # 2026-12-10 00:00 Asia/Ho_Chi_Minh == 2026-12-09 17:00 UTC (date-only rule)
    vn_midnight_utc = datetime(2026, 12, 9, 17, 0, tzinfo=UTC)
    with session_factory.begin() as db:
        db.execute(text("SET LOCAL TIME ZONE 'Asia/Ho_Chi_Minh'"))
        created = service.create_manual_activity(
            db,
            owner_id,
            None,
            ActivityEdit(
                title="Hội thảo múi giờ Việt Nam",
                start_at=vn_midnight_utc,
                start_has_time=False,
                location_text="Phòng B201",
            ),
        )
        aid = created.activity_id
        service.apply_user_changes(
            db,
            owner_id,
            aid,
            ActivityEdit(location_text="Phòng B202"),
            RevisionReason.SUBMITTER_EDIT,
        )

    with session_factory() as db:
        db.execute(text("SET LOCAL TIME ZONE 'Asia/Ho_Chi_Minh'"))
        dto = service.get_activity(db, aid, viewer_user_id=owner_id)
        assert dto.start_at == vn_midnight_utc
        assert dto.start_at is not None and dto.start_at.utcoffset() == timedelta(0)
        assert [a.id for a in service.get_activities(db, [aid])] == [aid]
        page = service.search_activities(db, ActivitySearchQuery(text="múi giờ", include_past=True))
        assert [item.id for item in page.items] == [aid]
        recs = service.list_recommendable_activities(db, timeutil.now())
        assert any(item.id == aid for item in recs)
        revs = service.list_revisions(db, aid)
        assert len(revs) == 1
        assert revs[0].created_at.utcoffset() == timedelta(0)

    resp = owner.get(f"/activities/{aid}")
    assert resp.status_code == 200
    assert "Hội thảo múi giờ Việt Nam" in resp.text


def test_different_source_session_change_emits_conflict_and_roundtrips_with_m9(
    app, make_user, session_factory, monkeypatch
):
    from datetime import UTC, datetime

    from app.contracts.enums import (
        ActivityField,
        AttendanceRequirement,
        ConfidenceLevel,
        DuplicateDecision,
        RawStatus,
    )
    from app.contracts.extraction import (
        EligibilityConstraints,
        NormalizedActivity,
        NormalizedSession,
    )
    from app.models.ingestion import RawAnnouncement
    from app.modules.verification.forms import build_conflict_resolution_edit

    monkeypatch.setattr(drl_handlers, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(tracker_handlers, "session_factory", session_factory)
    user_id = make_user("sessions-conflict@example.test")

    day1_0800 = datetime(2026, 12, 12, 1, 0, tzinfo=UTC)
    day1_0830 = datetime(2026, 12, 12, 1, 30, tzinfo=UTC)
    day1_1000 = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
    day2_0800 = datetime(2026, 12, 13, 1, 0, tzinfo=UTC)
    day2_1000 = datetime(2026, 12, 13, 3, 0, tzinfo=UTC)

    base_activity = NormalizedActivity(
        title="Workshop Kỹ năng Dữ liệu 2026",
        summary="Chuỗi hai buổi thực hành phân tích dữ liệu.",
        organizer="CLB Dữ liệu",
        format=None,
        location_text="Phòng A204",
        campus_code=None,
        online_platform=None,
        start_at=day1_0800,
        start_has_time=True,
        end_at=day2_1000,
        sessions=[
            NormalizedSession(
                label="Buổi 1",
                start_at=day1_0800,
                start_has_time=True,
                end_at=day1_1000,
                location_text="Phòng A204",
                campus_code=None,
            ),
            NormalizedSession(
                label="Buổi 2",
                start_at=day2_0800,
                start_has_time=True,
                end_at=day2_1000,
                location_text="Phòng A204",
                campus_code=None,
            ),
        ],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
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
        needs_user_confirmation=False,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        field_evidence={},
    )
    updated_activity = base_activity.model_copy(
        update={
            "sessions": [
                NormalizedSession(
                    label="Buổi 1",
                    start_at=day1_0830,
                    start_has_time=True,
                    end_at=day1_1000,
                    location_text="Phòng A204",
                    campus_code=None,
                ),
                NormalizedSession(
                    label="Buổi 2",
                    start_at=day2_0800,
                    start_has_time=True,
                    end_at=day2_1000,
                    location_text="Phòng A204",
                    campus_code=None,
                ),
            ]
        }
    )

    from datetime import date

    with session_factory.begin() as db:
        raw1 = RawAnnouncement(
            id=uuid4(),
            input_type="url",
            submitted_by=user_id,
            url="https://source-a.example/workshop",
            raw_text="Workshop 2 buổi nguồn A",
            content_hash=uuid4().hex,
            reference_date=date(2026, 12, 1),
            fetch_status="ok",
            status=RawStatus.RECEIVED.value,
            outcome=[],
        )
        raw2 = RawAnnouncement(
            id=uuid4(),
            input_type="url",
            submitted_by=user_id,
            url="https://source-b.example/workshop",
            raw_text="Workshop 2 buổi nguồn B",
            content_hash=uuid4().hex,
            reference_date=date(2026, 12, 2),
            fetch_status="ok",
            status=RawStatus.RECEIVED.value,
            outcome=[],
        )
        db.add_all([raw1, raw2])
        db.flush()

        first = service.upsert_from_extraction(
            db, raw1.id, base_activity, user_id, raw1.url, batch_activity_count=1
        )
        assert first.created is True
        assert first.status == ActivityStatus.PUBLISHED

        second = service.upsert_from_extraction(
            db, raw2.id, updated_activity, user_id, raw2.url, batch_activity_count=1
        )
        assert second.decision == DuplicateDecision.SAME
        assert second.created is False
        assert second.activity_id == first.activity_id
        assert [c.field for c in second.conflicts] == [ActivityField.SESSIONS]
        assert second.needs_user_confirmation is True

        # Existing schedule stays intact before user chooses
        before_choice = service.get_activity(db, first.activity_id, viewer_user_id=user_id)
        assert before_choice.sessions[0].start_at == day1_0800
        assert len(before_choice.source_urls) == 2

        # M9 conflict builder parses the returned SESSIONS FieldConflict and M6 applies it
        edit = build_conflict_resolution_edit(second.conflicts, {ActivityField.SESSIONS: "new"})
        assert edit.sessions is not None and len(edit.sessions) == 2
        rev = service.apply_user_changes(
            db, user_id, first.activity_id, edit, RevisionReason.CONFLICT_RESOLUTION
        )
        assert rev is not None
        after_choice = service.get_activity(db, first.activity_id, viewer_user_id=user_id)
        assert after_choice.sessions[0].start_at == day1_0830
        assert after_choice.sessions[1].start_at == day2_0800


def test_detail_page_renders_only_safe_submission_back_link(
    make_user, login_as, session_factory, monkeypatch
):
    monkeypatch.setattr(drl_handlers, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(tracker_handlers, "session_factory", session_factory)
    owner_id = make_user("backlink-owner@example.test")
    owner = login_as("backlink-owner@example.test")
    with session_factory.begin() as db:
        created = service.create_manual_activity(
            db,
            owner_id,
            None,
            ActivityEdit(
                title="Hội thảo kiểm back link",
                start_at=timeutil.now() + timedelta(days=2),
                start_has_time=True,
            ),
        )
        aid = created.activity_id

    raw_id = uuid4()
    valid = owner.get(f"/activities/{aid}", params={"back": f"/submissions/{raw_id}"})
    assert valid.status_code == 200
    assert f'href="/submissions/{raw_id}"' in valid.text
    assert "Quay lại kết quả gửi thông báo" in valid.text

    for hostile in (
        "https://evil.example/phish",
        "//evil.example/submissions/1",
        "/admin",
        "/submissions",
        "/submissions/../admin",
    ):
        resp = owner.get(f"/activities/{aid}", params={"back": hostile})
        assert resp.status_code == 200
        assert "Quay lại kết quả gửi thông báo" not in resp.text


def test_different_source_format_equivalent_and_reordered_sessions_merge_without_conflict(
    app, make_user, session_factory, monkeypatch
):
    from datetime import UTC, datetime

    from app.contracts.enums import (
        AttendanceRequirement,
        ConfidenceLevel,
        DuplicateDecision,
        RawStatus,
    )
    from app.contracts.extraction import (
        EligibilityConstraints,
        NormalizedActivity,
        NormalizedSession,
    )
    from app.models.ingestion import RawAnnouncement

    monkeypatch.setattr(drl_handlers, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(tracker_handlers, "session_factory", session_factory)
    user_id = make_user("sessions-fmt@example.test")

    d1_start = datetime(2026, 12, 12, 2, 0, tzinfo=UTC)
    d1_end = datetime(2026, 12, 12, 3, 30, tzinfo=UTC)
    d2_start = datetime(2026, 12, 13, 2, 0, tzinfo=UTC)
    d2_end = datetime(2026, 12, 13, 3, 30, tzinfo=UTC)

    act_a = NormalizedActivity(
        title="Chuỗi chuyên đề Thực hành Dữ liệu 2026",
        summary="Chuỗi hai chuyên đề phân tích dữ liệu.",
        organizer="CLB Dữ liệu",
        format=None,
        location_text="Phòng A204",
        campus_code="nvc",
        online_platform=None,
        start_at=d1_start,
        start_has_time=True,
        end_at=d2_end,
        sessions=[
            NormalizedSession(
                label="Chuyên đề 1 — Làm sạch dữ liệu",
                start_at=d1_start,
                start_has_time=True,
                end_at=d1_end,
                location_text="Phòng A204",
                campus_code="nvc",
            ),
            NormalizedSession(
                label="Chuyên đề 2 — Vẽ biểu đồ",
                start_at=d2_start,
                start_has_time=True,
                end_at=d2_end,
                location_text="Phòng A204",
                campus_code="nvc",
            ),
        ],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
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
    )
    # Different source: reversed order + colon separator instead of em-dash
    act_b = act_a.model_copy(
        update={
            "sessions": [
                NormalizedSession(
                    label="Chuyên đề 2: Vẽ biểu đồ",
                    start_at=d2_start,
                    start_has_time=True,
                    end_at=d2_end,
                    location_text="Phòng A204",
                    campus_code="nvc",
                ),
                NormalizedSession(
                    label="Chuyên đề 1: Làm sạch dữ liệu",
                    start_at=d1_start,
                    start_has_time=True,
                    end_at=d1_end,
                    location_text="Phòng A204",
                    campus_code="nvc",
                ),
            ]
        }
    )

    with session_factory.begin() as db:
        raw_a = RawAnnouncement(
            id=uuid4(),
            input_type="text",
            submitted_by=user_id,
            raw_text="Bài A chuỗi chuyên đề",
            reference_date=timeutil.now().date(),
            fetch_status="not_applicable",
            status=RawStatus.DONE.value,
            outcome=[],
        )
        raw_b = RawAnnouncement(
            id=uuid4(),
            input_type="text",
            submitted_by=user_id,
            raw_text="Bài B chuỗi chuyên đề",
            reference_date=timeutil.now().date(),
            fetch_status="not_applicable",
            status=RawStatus.DONE.value,
            outcome=[],
        )
        db.add_all([raw_a, raw_b])
        db.flush()

        first = service.upsert_from_extraction(
            db, raw_a.id, act_a, user_id, None, batch_activity_count=1
        )
        before_sessions = service.get_activity(
            db, first.activity_id, viewer_user_id=user_id
        ).sessions
        second = service.upsert_from_extraction(
            db, raw_b.id, act_b, user_id, None, batch_activity_count=1
        )
        after_sessions = service.get_activity(
            db, first.activity_id, viewer_user_id=user_id
        ).sessions

        assert second.decision == DuplicateDecision.SAME
        assert second.activity_id == first.activity_id
        assert second.conflicts == []
        assert second.needs_user_confirmation is False
        assert [s.id for s in after_sessions] == [s.id for s in before_sessions]
        assert [s.label for s in after_sessions] == [s.label for s in before_sessions]


def test_submission_result_hides_refetch_button_without_source_url_and_links_back(
    app, make_user, login_as, session_factory, monkeypatch
):
    from app.contracts.enums import PipelineOutcomeKind, RawStatus
    from app.models.ingestion import RawAnnouncement

    monkeypatch.setattr(drl_handlers, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(tracker_handlers, "session_factory", session_factory)
    user_id = make_user("refetch-btn@example.test")
    client = login_as("refetch-btn@example.test")

    with session_factory.begin() as db:
        text_only = service.create_manual_activity(
            db,
            user_id,
            None,
            ActivityEdit(
                title="Hoạt động không có URL nguồn",
                start_at=timeutil.now() + timedelta(days=3),
                start_has_time=True,
            ),
        )
        raw_text_only = RawAnnouncement(
            id=uuid4(),
            input_type="text",
            submitted_by=user_id,
            raw_text="Dán lại hoạt động không URL",
            reference_date=timeutil.now().date(),
            fetch_status="not_applicable",
            status=RawStatus.DONE.value,
            outcome=[
                {
                    "kind": PipelineOutcomeKind.REUSED_PREVIOUS.value,
                    "activity_id": str(text_only.activity_id),
                    "message_vi": "Đã tái sử dụng kết quả trước đó.",
                }
            ],
        )
        db.add(raw_text_only)

        with_url = service.create_manual_activity(
            db,
            user_id,
            None,
            ActivityEdit(
                title="Hoạt động có URL nguồn",
                start_at=timeutil.now() + timedelta(days=4),
                start_has_time=True,
            ),
        )
        raw_src = RawAnnouncement(
            id=uuid4(),
            input_type="url",
            submitted_by=user_id,
            url="https://fit.hcmus.edu.vn/su-kien-co-url",
            raw_text="Thông báo từ trang khoa",
            reference_date=timeutil.now().date(),
            fetch_status="ok",
            status=RawStatus.DONE.value,
            outcome=[],
        )
        db.add(raw_src)
        db.flush()
        service.link_source(
            db, with_url.activity_id, raw_src.id, "https://fit.hcmus.edu.vn/su-kien-co-url"
        )
        raw_with_url = RawAnnouncement(
            id=uuid4(),
            input_type="url",
            submitted_by=user_id,
            url="https://fit.hcmus.edu.vn/su-kien-co-url",
            raw_text="Thông báo từ trang khoa",
            reference_date=timeutil.now().date(),
            fetch_status="ok",
            status=RawStatus.DONE.value,
            outcome=[
                {
                    "kind": PipelineOutcomeKind.MERGED.value,
                    "activity_id": str(with_url.activity_id),
                    "message_vi": "Đã gộp vào hoạt động có sẵn.",
                }
            ],
        )
        db.add(raw_with_url)
        raw_text_id = raw_text_only.id
        raw_url_id = raw_with_url.id
        text_aid = text_only.activity_id
        url_aid = with_url.activity_id

    resp_no_url = client.get(f"/submissions/{raw_text_id}")
    assert resp_no_url.status_code == 200
    assert f"/activities/{text_aid}?back=/submissions/{raw_text_id}" in resp_no_url.text
    assert "Kiểm tra cập nhật" not in resp_no_url.text

    resp_has_url = client.get(f"/submissions/{raw_url_id}")
    assert resp_has_url.status_code == 200
    assert f"/activities/{url_aid}?back=/submissions/{raw_url_id}" in resp_has_url.text
    assert "Kiểm tra cập nhật" in resp_has_url.text


def test_catalog_pending_visibility_and_inactive_actions(
    make_user, login_as, csrf_for, session_factory, monkeypatch
):
    from app.modules.ingestion import service as ingestion_service

    owner_id = make_user("catalog-state-owner@example.test")
    make_user("catalog-state-admin@example.test", role="admin")
    owner = login_as("catalog-state-owner@example.test")
    admin = login_as("catalog-state-admin@example.test")
    other = login_as("catalog-state-other@example.test")
    with session_factory.begin() as db:
        activities = {
            status: Activity(
                title=f"Catalogue {status.value}",
                status=status.value,
                confidence_level="high",
                canonical_url="https://example.test/announcement",
                created_by=owner_id,
            )
            for status in (
                ActivityStatus.PENDING_REVIEW,
                ActivityStatus.PENDING_CONFIRMATION,
                ActivityStatus.CANCELLED,
            )
        }
        db.add_all(activities.values())
        db.flush()
        ids = {status: activity.id for status, activity in activities.items()}

    review = ids[ActivityStatus.PENDING_REVIEW]
    pending = ids[ActivityStatus.PENDING_CONFIRMATION]
    cancelled = ids[ActivityStatus.CANCELLED]
    assert admin.get(f"/activities/{review}").status_code == 200
    assert admin.get(f"/activities/{pending}").status_code == 404
    assert other.get(f"/activities/{review}").status_code == 404
    for activity_id in ids.values():
        response = owner.get(f"/activities/{activity_id}")
        assert response.status_code == 200
        assert f"/partials/track-button/{activity_id}" not in response.text

    csrf = csrf_for(owner)
    for request in (
        owner.get(f"/activities/{pending}/edit"),
        owner.post(f"/activities/{pending}/edit", data={"csrf_token": csrf, "title": "Sai"}),
    ):
        assert request.status_code == 303
        assert request.headers["location"] == f"/confirm/{pending}"

    assert owner.get(f"/activities/{cancelled}/edit").status_code == 409
    response = owner.post(
        f"/activities/{cancelled}/edit", data={"csrf_token": csrf, "title": "Sai"}
    )
    assert response.status_code == 409
    submit_source = Mock()
    monkeypatch.setattr(ingestion_service, "_submit_fetched_url", submit_source)
    response = owner.post(f"/activities/{cancelled}/refetch", data={"csrf_token": csrf})
    assert response.status_code == 409
    submit_source.assert_not_called()
    with session_factory() as db:
        assert db.get(Activity, pending).title == "Catalogue pending_confirmation"
        assert db.get(Activity, cancelled).title == "Catalogue cancelled"
