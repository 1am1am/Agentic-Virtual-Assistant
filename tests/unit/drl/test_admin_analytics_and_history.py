"""Unit and route tests for admin analytics dashboard and ĐRL score history links."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app.contracts.activity import ActivityDTO, EligibilityConstraints
from app.contracts.common import CurrentUser
from app.contracts.drl import (
    CategoryDTO,
    CategoryScoreSummary,
    RegulationDTO,
    ScoreEntryDTO,
    ScoreSummary,
)
from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    ParticipantRole,
    ParticipationStatus,
    ScoreSource,
    ScoreStage,
    TermScope,
)
from app.contracts.tracker import ParticipationDTO
from app.core.deps import get_db, require_admin, require_user
from app.main import create_app
from app.modules.drl import web as drl_web


class _FakeAdminDb:
    def scalar(self, *_args, **_kwargs):
        return "user"

    def execute(self, *_args, **_kwargs):
        class _Res:
            def all(self):
                return []

        return _Res()

    def scalars(self, *_args, **_kwargs):
        class _Res:
            def all(self):
                return []

        return _Res()


def _make_reg() -> RegulationDTO:
    return RegulationDTO(
        id=uuid4(),
        code="HCMUS-2026",
        name="Quy chế 2026",
        is_test_fixture=False,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code="C1", name="Ý thức học tập", max_points=20.0, position=1),
            CategoryDTO(code="C3", name="Phong trào", max_points=20.0, position=3),
        ],
        features=[],
        rules=[],
    )


def test_admin_analytics_route_requires_admin_and_renders_funnel_and_drl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()
    fake_db = _FakeAdminDb()
    app.dependency_overrides[get_db] = lambda: fake_db
    client = TestClient(app)

    # Non-admin -> 403
    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, *_args):
            return None

    monkeypatch.setattr("app.core.deps.get_session_factory", lambda: lambda: _Ctx())
    regular_user = CurrentUser(id=uuid4(), email="sv@hcmus.edu.vn", display_name="SV")
    app.dependency_overrides[require_user] = lambda: regular_user
    assert client.get("/admin/analytics").status_code == 403

    # Admin -> 200 with funnel, 14-day trend, and C1-C5 breakdown
    admin_user = CurrentUser(id=uuid4(), email="admin@hcmus.edu.vn", display_name="Admin")
    app.dependency_overrides[require_admin] = lambda: admin_user

    today = date(2026, 12, 8)
    start_day = date(2026, 11, 25)
    monkeypatch.setattr(
        drl_web.ingestion_service,
        "get_ingestion_analytics",
        lambda db, days=14: {
            "total_posts": 12,
            "done_posts": 10,
            "failed_posts": 2,
            "daily_posts": {today: 5},
            "start_day": start_day,
        },
    )
    monkeypatch.setattr(
        drl_web.catalog_service,
        "get_catalog_analytics",
        lambda db, days=14: {
            "total_activities": 8,
            "published_total": 7,
            "pending_review_total": 1,
            "rejected_total": 4,
            "valid_total": 8,
            "daily_valid": {today: 3},
            "category_counts": {"C1": 2, "C3": 5},
            "start_day": start_day,
        },
    )
    monkeypatch.setattr(
        drl_web,
        "get_admin_drl_confirmation_stats",
        lambda db: {"confirmed_count": 9, "by_category": {"C3": 7, "C1": 2}},
    )
    monkeypatch.setattr(drl_web, "_get_active_regulation", lambda db: _make_reg())

    resp = client.get("/admin/analytics")
    assert resp.status_code == 200
    soup = BeautifulSoup(resp.text, "html.parser")
    text = soup.get_text(" ", strip=True)
    assert "Tổng bài đã thu thập" in text and "12" in text
    assert "Hoạt động hợp lệ" in text and "8 (67%)" in text
    assert "Bài bị lọc bỏ" in text and "4" in text
    assert "Lượt xác nhận điểm rèn luyện" in text and "9" in text
    assert "C3 · Phong trào" in text
    assert "5 hoạt động · 7 lượt xác nhận" in text
    assert len(soup.select(".cq-bar-group")) == 14


def test_drl_score_history_links_to_activities_and_marks_superseded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()
    fake_db = _FakeAdminDb()
    user = CurrentUser(id=uuid4(), email="sv@hcmus.edu.vn", display_name="SV")
    app.dependency_overrides[get_db] = lambda: fake_db
    app.dependency_overrides[require_user] = lambda: user
    client = TestClient(app)

    term_id = uuid4()
    act_id = uuid4()
    part_id = uuid4()
    now = datetime(2026, 12, 8, tzinfo=UTC)
    act = ActivityDTO(
        id=act_id,
        title="Ngày hội Hiến máu HCMUS",
        summary=None,
        organizer=None,
        format=ActivityFormat.OFFLINE,
        campus_code=None,
        start_at=now,
        start_has_time=True,
        end_at=None,
        registration_deadline=None,
        tags=[],
        status=ActivityStatus.PUBLISHED,
        overall_basis=None,
        location_text=None,
        online_platform=None,
        sessions=[],
        attendance_requirement=AttendanceRequirement.UNKNOWN,
        registration_url=None,
        eligibility=EligibilityConstraints(),
        roles_offered=[ParticipantRole.PARTICIPANT],
        required_evidence=None,
        explicit_drl=[],
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        year_inferred=False,
        field_evidence={},
        field_sources={},
        created_by=None,
        confirmed_by=None,
        confirmed_at=None,
        canonical_url=None,
        source_urls=[],
        created_at=now,
        updated_at=now,
    )
    participation = ParticipationDTO(
        id=part_id,
        activity=act,
        status=ParticipationStatus.CONFIRMED,
        role=ParticipantRole.PARTICIPANT,
        selected_session_ids=[],
        has_evidence=False,
        status_history=[],
        allowed_transitions=[],
        conflict=None,
        note=None,
        created_at=now,
        updated_at=now,
    )
    entries = [
        ScoreEntryDTO(
            id=uuid4(),
            term_id=term_id,
            category_code="C3",
            source_type=ScoreSource.SYSTEM_ESTIMATED,
            points=5.0,
            points_max=5.0,
            participation_id=part_id,
            superseded=True,
            note="Ước tính khi tham gia",
            stage=ScoreStage.ATTENDED,
        ),
        ScoreEntryDTO(
            id=uuid4(),
            term_id=term_id,
            category_code="C3",
            source_type=ScoreSource.OFFICIAL,
            points=5.0,
            points_max=None,
            participation_id=part_id,
            superseded=False,
            note=None,
            stage=None,
        ),
        ScoreEntryDTO(
            id=uuid4(),
            term_id=term_id,
            category_code="C1",
            source_type=ScoreSource.SELF_REPORTED,
            points=3.0,
            points_max=None,
            participation_id=None,
            superseded=False,
            note="Điểm học tập",
            stage=None,
        ),
    ]

    monkeypatch.setattr(drl_web, "_get_active_regulation", lambda db: _make_reg())
    monkeypatch.setattr(drl_web, "list_score_entries", lambda db, uid, tid: entries)
    monkeypatch.setattr(
        drl_web.tracker_service, "list_participations", lambda db, uid: [participation]
    )

    resp = client.get(f"/partials/score-form?term_id={term_id}")
    assert resp.status_code == 200
    soup = BeautifulSoup(resp.text, "html.parser")
    links = soup.select("a.cq-score-activity-link")
    assert len(links) == 2
    assert all(a["href"] == f"/activities/{act_id}" for a in links)
    assert all(a.get_text(strip=True) == "Ngày hội Hiến máu HCMUS" for a in links)
    assert len(soup.select("tr.is-superseded")) == 1
    body_text = soup.get_text(" ", strip=True)
    assert "Đã xác nhận" in body_text
    assert "Ước tính (Đã tham gia)" in body_text
    assert "(Đã thay thế)" in body_text
    assert "Nhập thủ công" in body_text

    summary = ScoreSummary(
        user_id=user.id,
        term_id=term_id,
        regulation_code="2025",
        categories=[
            CategoryScoreSummary(
                code="C1",
                name="Học tập",
                max_points=20.0,
                confirmed=0.0,
                current=3.0,
                expected_min=3.0,
                expected_max=3.0,
                potential_min=3.0,
                potential_max=3.0,
                target=15.0,
            ),
            CategoryScoreSummary(
                code="C3",
                name="Hoạt động xã hội",
                max_points=25.0,
                confirmed=5.0,
                current=5.0,
                expected_min=5.0,
                expected_max=5.0,
                potential_min=5.0,
                potential_max=5.0,
                target=20.0,
            ),
        ],
        total_confirmed=5.0,
        total_current=8.0,
        total_expected_min=8.0,
        total_expected_max=8.0,
        total_potential_min=8.0,
        total_potential_max=8.0,
        target_total=80.0,
        gap=72.0,
    )
    monkeypatch.setattr(drl_web, "get_score_summary", lambda db, uid, tid: summary)

    monkeypatch.setattr(drl_web.profile_service, "get_term_by_id", lambda db, tid: None)
    monkeypatch.setattr(drl_web, "_dashboard_years", lambda request, db, uid: ["2026-2027"])
    dash_resp = client.get(f"/dashboard?term_id={term_id}")
    assert dash_resp.status_code == 200
    dash_soup = BeautifulSoup(dash_resp.text, "html.parser")
    assert dash_soup.select_one('a[href="#score-history"]')
    assert dash_soup.select_one('#edit-score form[action="/scores"]')
    assert not dash_soup.select_one("#edit-score .cq-score-history-table")
    assert dash_soup.select_one('#score-history form[action$="/delete"]')
    assert not dash_soup.select_one('#score-history form[action="/scores"]')
    assert len(dash_soup.select("#score-history .cq-score-history-table")) == 1
    contrib_rows = dash_soup.select("tr.cq-cat-contrib-row")
    assert len(contrib_rows) == 2
    assert "Điểm học tập" in contrib_rows[0].get_text(" ", strip=True)
    assert contrib_rows[0].select_one('[data-tier-col="current"]').get_text(strip=True) == "+3"
    assert contrib_rows[0].select_one('[data-tier-col="confirmed"]').get_text(strip=True) == "—"
    c3_link = contrib_rows[1].select_one("a")
    assert c3_link is not None
    assert c3_link["href"] == f"/activities/{act_id}"
    assert c3_link.get_text(strip=True) == "Ngày hội Hiến máu HCMUS"
    assert contrib_rows[1].select_one('[data-tier-col="confirmed"]').get_text(strip=True) == "+5"


def test_drl_dashboard_score_history_paginates_and_preserves_full_contributors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /dashboard paginates score history (>15 rows) while keeping full category totals."""
    app = create_app()
    fake_db = _FakeAdminDb()
    user = CurrentUser(id=uuid4(), email="sv@hcmus.edu.vn", display_name="SV")
    app.dependency_overrides[get_db] = lambda: fake_db
    app.dependency_overrides[require_user] = lambda: user
    client = TestClient(app)

    term_id = uuid4()
    entries = [
        ScoreEntryDTO(
            id=uuid4(),
            term_id=term_id,
            category_code="C1" if idx % 2 == 0 else "C3",
            source_type=ScoreSource.SELF_REPORTED,
            points=1.0,
            points_max=None,
            participation_id=None,
            superseded=False,
            note=f"Mục điểm #{idx:02d}",
            stage=None,
        )
        for idx in range(50)
    ]
    summary = ScoreSummary(
        user_id=user.id,
        term_id=term_id,
        regulation_code="2025",
        categories=[
            CategoryScoreSummary(
                code="C1",
                name="Học tập",
                max_points=20.0,
                confirmed=0.0,
                current=20.0,
                expected_min=20.0,
                expected_max=20.0,
                potential_min=20.0,
                potential_max=20.0,
                target=20.0,
            ),
            CategoryScoreSummary(
                code="C3",
                name="Hoạt động xã hội",
                max_points=25.0,
                confirmed=0.0,
                current=25.0,
                expected_min=25.0,
                expected_max=25.0,
                potential_min=25.0,
                potential_max=25.0,
                target=25.0,
            ),
        ],
        total_confirmed=0.0,
        total_current=45.0,
        total_expected_min=45.0,
        total_expected_max=45.0,
        total_potential_min=45.0,
        total_potential_max=45.0,
        target_total=80.0,
        gap=35.0,
    )

    monkeypatch.setattr(drl_web, "_get_active_regulation", lambda db: _make_reg())
    monkeypatch.setattr(drl_web, "list_score_entries", lambda db, uid, tid: entries)
    monkeypatch.setattr(drl_web, "get_score_summary", lambda db, uid, tid: summary)
    monkeypatch.setattr(drl_web.profile_service, "get_term_by_id", lambda db, tid: None)
    monkeypatch.setattr(drl_web, "_dashboard_years", lambda request, db, uid: ["2026-2027"])

    resp = client.get(f"/dashboard?term_id={term_id}&history_page=2")
    assert resp.status_code == 200
    soup = BeautifulSoup(resp.text, "html.parser")
    drawer = soup.select_one("#score-history")
    assert drawer is not None and "is-open" in drawer.get("class", [])
    assert "Lịch sử điểm (50)" in soup.get_text(" ", strip=True)
    assert len(drawer.select(".cq-score-history-table tbody tr")) == 15
    assert "Mục điểm #34" in drawer.get_text()
    assert "Mục điểm #49" not in drawer.get_text()
    assert len(soup.select("tr.cq-cat-contrib-row")) == 50

    pager = drawer.select_one("nav.pagination")
    assert pager is not None
    assert pager.select_one(".pagination-meta").get_text(strip=True) == "Trang 2 / 4"
    jump = pager.select_one("form.pagination-jump")
    assert jump is not None and jump["action"] == "/dashboard#score-history"
    assert jump.select_one('input[name="history_page"]')["placeholder"] == "…"
    assert jump.select_one('input[name="term_id"]')["value"] == str(term_id)
