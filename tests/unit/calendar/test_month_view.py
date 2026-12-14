"""Unit and route tests for Plan 5 month-view calendar (/calendar, day list, modal, settings)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.contracts.activity import ActivityDTO, ActivitySummaryDTO
from app.contracts.common import CurrentUser, Interval, Page, PointRange
from app.contracts.drl import AwardOptionDTO, EvaluationDTO, UsefulGain
from app.contracts.enums import (
    ActivityStatus,
    ConfidenceLevel,
    ConflictStatus,
    DRLBasis,
    EligibilityStatus,
    IntervalKind,
    OrganizerLevel,
    OverallBasis,
    ParticipantRole,
    ParticipationStatus,
)
from app.contracts.profile import ConflictResult
from app.contracts.recommendation import (
    EligibilityResult,
    RankComponents,
    RecommendationItem,
    RecommendationList,
)
from app.contracts.tracker import ParticipationDTO
from app.core.deps import csrf_protect, get_db, require_user
from app.core.errors import CalendarUnavailableError, NotFoundError
from app.core.templating import templates
from app.main import create_app
from app.modules.calendar import month_view
from app.modules.calendar import web as calendar_web
from tests.unit.calendar.conftest import CalEnv, make_activity, make_session, vn


def _summary(activity: ActivityDTO) -> ActivitySummaryDTO:
    return ActivitySummaryDTO.model_validate(
        activity.model_dump(include=set(ActivitySummaryDTO.model_fields))
    )


def _evaluation(
    activity_id,
    *,
    category_code: str = "C2",
    category_name: str = "Học tập",
    points_min: float = 5.0,
    points_max: float = 5.0,
    basis: DRLBasis = DRLBasis.EXPLICIT,
) -> EvaluationDTO:
    now = datetime(2026, 11, 1, tzinfo=UTC)
    return EvaluationDTO(
        id=uuid4(),
        activity_id=activity_id,
        regulation_version_id=uuid4(),
        regulation_code="HCMUS-2026",
        is_test_regulation=False,
        evaluator_version="rules-1.0.0+drl_tagger/v2",
        overall_basis=OverallBasis.EXPLICIT,
        drl_features=[],
        organizer_level=OrganizerLevel.UNIVERSITY,
        options=[
            AwardOptionDTO(
                category_code=category_code,
                category_name=category_name,
                basis=basis,
                points_min=points_min,
                points_max=points_max,
                role_condition=ParticipantRole.PARTICIPANT,
                combination_group=1,
                confidence=ConfidenceLevel.HIGH,
                rule_code=f"{category_code}.RULE",
                citation="Mục 1",
                explanation="Điểm theo thông báo.",
                evidence_excerpt=None,
            )
        ],
        created_at=now,
    )


def _participation(
    activity: ActivityDTO,
    *,
    status: ParticipationStatus = ParticipationStatus.PLANNED,
    selected_session_ids: list | None = None,
) -> ParticipationDTO:
    now = datetime(2026, 11, 1, tzinfo=UTC)
    return ParticipationDTO(
        id=uuid4(),
        activity=_summary(activity),
        status=status,
        role=ParticipantRole.PARTICIPANT,
        selected_session_ids=selected_session_ids or [],
        has_evidence=False,
        status_history=[],
        note=None,
        allowed_transitions=[],
        conflict=None,
        created_at=now,
        updated_at=now,
    )


def _recommendation(activity: ActivityDTO) -> RecommendationItem:
    return RecommendationItem(
        activity=_summary(activity),
        rank_score=0.85,
        components=RankComponents(
            drl=0.9, preference=0.8, schedule=1.0, location=1.0, urgency=0.5, certainty=1.0
        ),
        useful_gain=UsefulGain(
            min=5.0,
            max=5.0,
            by_category={"C2": PointRange(min=5.0, max=5.0)},
            full_categories=[],
            uncertain=False,
        ),
        conflict=ConflictResult(
            status=ConflictStatus.NO_CONFLICT,
            conflicts_with=[],
            feasible_session_ids=[],
            conflicting_session_ids=[],
            message_vi="Không trùng lịch",
        ),
        eligibility=EligibilityResult(status=EligibilityStatus.ELIGIBLE, reasons_vi=[]),
        reasons_vi=["Phù hợp sở thích."],
        warnings_vi=[],
    )


# --- Pure unit tests for month_view.py -----------------------------------------------------------


def test_parse_month_valid_and_fallback() -> None:
    today = date(2026, 11, 12)
    assert month_view.parse_month("2026-12", today) == (2026, 12)
    assert month_view.parse_month(" 2027-01 ", today) == (2027, 1)
    assert month_view.parse_month(None, today) == (2026, 11)
    assert month_view.parse_month("", today) == (2026, 11)
    assert month_view.parse_month("2026-13", today) == (2026, 11)
    assert month_view.parse_month("2026-00", today) == (2026, 11)
    assert month_view.parse_month("2026-1", today) == (2026, 11)
    assert month_view.parse_month("2026/12", today) == (2026, 11)
    assert month_view.parse_month("1800-01", today) == (2026, 11)


def test_parse_layers_defaults_all_off_and_supports_formats() -> None:
    assert "all" not in month_view.DEFAULT_LAYERS
    assert isinstance(month_view.DEFAULT_LAYERS, frozenset)
    assert set(month_view.DEFAULT_LAYERS) == {"tracked", "recommended", "busy"}
    assert month_view.parse_layers(None) == month_view.DEFAULT_LAYERS
    assert month_view.parse_layers([]) == month_view.DEFAULT_LAYERS
    assert month_view.parse_layers([], submitted=True) == frozenset()
    assert month_view.parse_layers(None, submitted=True) == frozenset()
    assert month_view.parse_layers(["tracked", "busy"]) == frozenset({"tracked", "busy"})
    assert month_view.parse_layers(["tracked,busy"]) == frozenset({"tracked", "busy"})
    assert month_view.parse_layers(["tracked,all", "unknown"]) == frozenset({"tracked", "all"})
    assert month_view.parse_layers(["bogus"], submitted=False) == month_view.DEFAULT_LAYERS
    assert month_view.parse_layers(["bogus"], submitted=True) == frozenset()
    assert month_view.parse_layers([""]) == frozenset()


def test_month_grid_bounds_vn_tz_rollovers_and_leap_year() -> None:
    dec = month_view.month_grid_bounds(2026, 12)
    assert dec.month_start == date(2026, 12, 1)
    assert dec.month_end == date(2026, 12, 31)
    assert dec.grid_start == date(2026, 11, 30)  # Monday
    assert dec.grid_start.weekday() == 0
    assert dec.grid_end == date(2027, 1, 3)  # Sunday
    assert dec.grid_end.weekday() == 6
    assert dec.range_start_utc == datetime(2026, 11, 29, 17, 0, tzinfo=UTC)
    assert dec.range_end_utc == datetime(2027, 1, 3, 17, 0, tzinfo=UTC)
    assert dec.prev_month == "2026-11"
    assert dec.next_month == "2027-01"
    assert dec.current_month == "2026-12"
    assert dec.month_label_vi == "Tháng 12 / 2026"

    jan = month_view.month_grid_bounds(2026, 1)
    assert jan.prev_month == "2025-12"
    assert jan.next_month == "2026-02"

    leap_feb = month_view.month_grid_bounds(2024, 2)
    assert leap_feb.month_end == date(2024, 2, 29)
    assert leap_feb.month_label_vi == "Tháng 02 / 2024"


def test_select_day_pills_priority_and_10_event_overflow() -> None:
    day = date(2026, 12, 5)
    pills = [
        month_view.CalendarPill(
            layer="all",
            kind="activity",
            title=f"All {i}",
            local_date=day,
            start_at=vn(2026, 12, 5, 7 + (i % 5), 0).astimezone(UTC),
            end_at=None,
            has_time=True,
            time_label=f"{7 + (i % 5):02d}:00",
            time_range_label=f"{7 + (i % 5):02d}:00",
            activity_id=uuid4(),
        )
        for i in range(6)
    ]
    pills.extend(
        [
            month_view.CalendarPill(
                layer="recommended",
                kind="activity",
                title="Rec Late",
                local_date=day,
                start_at=vn(2026, 12, 5, 14, 0).astimezone(UTC),
                end_at=None,
                has_time=True,
                time_label="14:00",
                time_range_label="14:00",
                activity_id=uuid4(),
            ),
            month_view.CalendarPill(
                layer="recommended",
                kind="activity",
                title="Rec Early",
                local_date=day,
                start_at=vn(2026, 12, 5, 9, 0).astimezone(UTC),
                end_at=None,
                has_time=True,
                time_label="09:00",
                time_range_label="09:00",
                activity_id=uuid4(),
            ),
            month_view.CalendarPill(
                layer="busy",
                kind="busy",
                title="Bận",
                local_date=day,
                start_at=vn(2026, 12, 5, 10, 0).astimezone(UTC),
                end_at=vn(2026, 12, 5, 12, 0).astimezone(UTC),
                has_time=True,
                time_label="10:00",
                time_range_label="10:00–12:00",
            ),
            month_view.CalendarPill(
                layer="tracked",
                kind="activity",
                title="Tracked Event",
                local_date=day,
                start_at=vn(2026, 12, 5, 16, 0).astimezone(UTC),
                end_at=None,
                has_time=True,
                time_label="16:00",
                time_range_label="16:00",
                activity_id=uuid4(),
            ),
        ]
    )
    assert len(pills) == 10

    cell_pills = month_view.select_day_pills(pills, max_visible=3)
    assert [p.layer for p in cell_pills.visible] == ["tracked", "busy", "recommended"]
    assert cell_pills.visible[2].title == "Rec Early"
    assert cell_pills.overflow_count == 7
    assert cell_pills.compact_overflow_count == 8
    assert cell_pills.total_count == 10

    compact = month_view.select_day_pills(pills, max_visible=2)
    assert [p.layer for p in compact.visible] == ["tracked", "busy"]
    assert compact.overflow_count == 8


def test_select_day_pills_puts_all_day_first_within_a_layer() -> None:
    day = date(2026, 12, 5)

    def pill(layer: str, title: str, hour: int | None) -> month_view.CalendarPill:
        return month_view.CalendarPill(
            layer=layer,
            kind="activity",
            title=title,
            local_date=day,
            start_at=vn(2026, 12, 5, hour or 0, 0).astimezone(UTC),
            end_at=None,
            has_time=hour is not None,
            time_label="" if hour is None else f"{hour:02d}:00",
            time_range_label="",
            activity_id=uuid4(),
        )

    cell_pills = month_view.select_day_pills(
        [
            pill("recommended", "Rec All Day", None),
            pill("tracked", "Timed 14h", 14),
            pill("tracked", "Timed 08h", 8),
            pill("tracked", "All Day", None),
        ],
        max_visible=4,
    )

    assert [p.title for p in cell_pills.visible] == [
        "All Day",
        "Timed 08h",
        "Timed 14h",
        "Rec All Day",
    ]


def test_build_month_grid_dedup_sessions_busy_and_category_colors() -> None:
    bounds = month_view.month_grid_bounds(2026, 12)
    s1 = make_session(
        vn(2026, 12, 5, 8, 0).astimezone(UTC),
        vn(2026, 12, 5, 10, 0).astimezone(UTC),
        label="Buổi 1",
    )
    s2 = make_session(
        vn(2026, 12, 12, 8, 0).astimezone(UTC),
        vn(2026, 12, 12, 10, 0).astimezone(UTC),
        label="Buổi 2",
    )
    multi = make_activity(title="Chuỗi Workshop", sessions=[s1, s2])
    single = make_activity(
        title="Hội thảo UTC Boundary",
        start_at=datetime(2026, 12, 5, 17, 0, tzinfo=UTC),  # 2026-12-06 00:00 VN!
        start_has_time=True,
        end_at=datetime(2026, 12, 5, 19, 0, tzinfo=UTC),
    )
    cancelled = make_activity(
        title="Đã hủy",
        status=ActivityStatus.CANCELLED,
        start_at=vn(2026, 12, 7, 9, 0).astimezone(UTC),
        start_has_time=True,
    )
    undated = make_activity(title="Chưa rõ ngày", start_at=None, start_has_time=False)

    activities_by_id = {
        multi.id: multi,
        single.id: single,
        cancelled.id: cancelled,
        undated.id: undated,
    }
    evals = {
        multi.id: _evaluation(multi.id, category_code="C3"),
    }

    busy_intervals = [
        Interval(
            start=vn(2026, 12, 5, 13, 0).astimezone(UTC),
            end=vn(2026, 12, 5, 15, 0).astimezone(UTC),
            kind=IntervalKind.GOOGLE,
            label="Secret Dentist Appointment",
        ),
        Interval(
            start=vn(2026, 12, 5, 7, 0).astimezone(UTC),
            end=vn(2026, 12, 5, 8, 0).astimezone(UTC),
            kind=IntervalKind.CLASS,
            label="Cấu trúc dữ liệu",
        ),
        # Must NEVER be rendered as gray "Bận"
        Interval(
            start=vn(2026, 12, 5, 8, 0).astimezone(UTC),
            end=vn(2026, 12, 5, 10, 0).astimezone(UTC),
            kind=IntervalKind.ACTIVITY,
            label="Chuỗi Workshop",
        ),
    ]

    grid = month_view.build_month_grid(
        bounds=bounds,
        today=date(2026, 12, 3),
        active_layers=frozenset({"tracked", "recommended", "busy", "all"}),
        participations=[_participation(multi)],
        recommendations=[_recommendation(multi), _recommendation(single)],
        catalog_activities=[
            _summary(multi),
            _summary(single),
            _summary(cancelled),
            _summary(undated),
        ],
        activities_by_id=activities_by_id,
        evaluations_by_id=evals,
        busy_intervals=busy_intervals,
        max_visible=10,
    )

    by_date = {cell.date: cell for week in grid.weeks for cell in week}
    dec5 = by_date[date(2026, 12, 5)].pills.visible
    # Multi is deduplicated to tracked only (1 pill); CLASS + GOOGLE merge into 1 busy pill
    assert len(dec5) == 2
    assert dec5[0].layer == "tracked"
    assert dec5[0].category_code == "C3"
    assert dec5[0].color_class == "cq-cal-pill--tracked"
    assert dec5[0].session_id == s1.id

    busy = dec5[1]
    assert busy.title == "Bận" and busy.color_class == "cq-cal-pill--busy"
    assert busy.modal_url == "/calendar/busy/2026-12-05"
    assert len(busy.busy_ranges) == 2
    details = [r.detail_text for r in busy.busy_ranges]
    assert "Lịch Google" in details
    assert any("Cấu trúc dữ liệu" in d for d in details)
    assert "Secret Dentist" not in busy.tooltip + "".join(details)

    # Session 2 lands on Dec 12
    dec12 = by_date[date(2026, 12, 12)].pills.visible
    assert len(dec12) == 1
    assert dec12[0].session_id == s2.id

    # 17:00 UTC on Dec 5 -> 00:00 VN on Dec 6, fallback source color class
    dec6 = by_date[date(2026, 12, 6)].pills.visible
    assert len(dec6) == 1
    assert dec6[0].layer == "recommended"
    assert dec6[0].color_class == "cq-cal-pill--recommended"

    # Cancelled & undated skipped
    assert by_date[date(2026, 12, 7)].pills.total_count == 0

    # Tracked participation with selected_session_ids shows only the selected session
    part_selected = _participation(multi, selected_session_ids=[s2.id])
    selected_grid = month_view.build_month_grid(
        bounds=bounds,
        today=date(2026, 12, 3),
        active_layers=frozenset({"tracked"}),
        participations=[part_selected],
        activities_by_id={multi.id: multi},
        evaluations_by_id=evals,
    )
    sel_by_date = {cell.date: cell for week in selected_grid.weeks for cell in week}
    assert sel_by_date[date(2026, 12, 5)].pills.total_count == 0
    assert sel_by_date[date(2026, 12, 12)].pills.total_count == 1
    assert sel_by_date[date(2026, 12, 12)].pills.visible[0].session_id == s2.id


# --- Route tests ---------------------------------------------------------------------------------


@pytest.fixture
def month_client(
    cal_env: CalEnv, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, CurrentUser, dict[str, int]]]:
    uid = cal_env.user()
    user = CurrentUser(id=uid, email="sv.month@example.com", display_name="Sinh viên")
    settings = Settings(
        _env_file=None,
        secret_key="m" * 32,
        google_calendar_mode="fake",
        calendar_token_key=get_settings().calendar_token_key.get_secret_value(),
    )
    app = create_app(settings)
    monkeypatch.setitem(templates.env.globals, "regulation_footer", lambda: None)

    def _db() -> Iterator:
        session = cal_env.session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[csrf_protect] = lambda: None

    calls = {
        "participations": 0,
        "recommendations": 0,
        "busy": 0,
        "search": 0,
        "get_activities": 0,
        "get_evals": 0,
    }
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: (
            calls.__setitem__("participations", calls["participations"] + 1) or []
        ),
    )
    monkeypatch.setattr(
        calendar_web.recommendation_service,
        "get_recommendations",
        lambda db, u, filters=None: (
            calls.__setitem__("recommendations", calls["recommendations"] + 1)
            or RecommendationList(
                items=[],
                target_reached=False,
                calendar_connected=False,
                generated_at=datetime(2026, 11, 12, tzinfo=UTC),
            )
        ),
    )
    monkeypatch.setattr(
        calendar_web.profile_service,
        "get_busy_intervals",
        lambda db, u, s, e: calls.__setitem__("busy", calls["busy"] + 1) or [],
    )
    monkeypatch.setattr(
        calendar_web.catalog_service,
        "search_activities",
        lambda db, q: (
            calls.__setitem__("search", calls["search"] + 1)
            or Page(items=[], total=0, page=1, page_size=200)
        ),
    )
    monkeypatch.setattr(
        calendar_web.catalog_service,
        "get_activities",
        lambda db, ids: calls.__setitem__("get_activities", calls["get_activities"] + 1) or [],
    )
    monkeypatch.setattr(
        calendar_web.drl_service,
        "get_current_evaluations",
        lambda db, ids: calls.__setitem__("get_evals", calls["get_evals"] + 1) or {},
    )
    client = TestClient(app, follow_redirects=False)
    yield client, user, calls


def test_calendar_marks_past_dates_at_vietnam_midnight(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client
    monkeypatch.setattr(calendar_web.timeutil, "now", lambda: datetime(2026, 12, 7, 17, tzinfo=UTC))

    response = client.get("/calendar?month=2026-12", headers={"HX-Request": "true"})
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    days = {cell["data-date"]: set(cell["class"]) for cell in soup.select(".cq-cal-cell")}

    assert {"is-past", "is-outside-month"} <= days["2026-11-30"]
    assert "is-past" in days["2026-12-07"]
    assert days["2026-12-08"] & {"is-past", "is-today"} == {"is-today"}
    assert not days["2026-12-09"] & {"is-past", "is-today"}
    assert days["2027-01-01"] & {"is-past", "is-outside-month"} == {"is-outside-month"}


def test_calendar_month_route_defaults_layers_and_htmx(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, calls = month_client
    monkeypatch.setattr(
        calendar_web.recommendation_service,
        "get_recommendations",
        lambda db, u, filters=None: (
            calls.__setitem__("recommendations", calls["recommendations"] + 1)
            or RecommendationList(
                items=[],
                target_reached=False,
                calendar_connected=False,
                generated_at=datetime(2026, 11, 12, tzinfo=UTC),
            )
        ),
    )

    resp = client.get("/calendar?month=2026-12")
    assert resp.status_code == 200
    assert "Tháng 12 / 2026" in resp.text
    assert 'href="/calendar/settings?next=/calendar%3Fmonth%3D2026-12' in resp.text
    assert "Google Calendar" in resp.text
    assert calls["participations"] == 1
    assert calls["recommendations"] == 1
    assert calls["busy"] == 1
    assert calls["search"] == 0  # `all` is OFF by default!

    soup = BeautifulSoup(resp.text, "html.parser")
    checked = {
        inp["value"]
        for inp in soup.find_all("input", attrs={"name": "layers", "type": "checkbox"})
        if inp.has_attr("checked")
    }
    assert checked == {"tracked", "recommended", "busy"}
    assert [el.get_text(strip=True) for el in soup.select(".cq-cal-filter-chip")] == [
        "Đang theo dõi",
        "Được gợi ý",
        "Hoạt động khác",
        "Lịch bận",
    ]
    assert "all" not in checked

    # HTMX grid swap sets HX-Push-Url and omits full page shell
    htmx_resp = client.get(
        "/calendar?month=2027-01&layers=tracked,all",
        headers={"HX-Request": "true", "HX-Target": "calendar-grid-region"},
    )
    assert htmx_resp.status_code == 200
    assert "<html" not in htmx_resp.text
    assert "Tháng 01 / 2027" in htmx_resp.text
    assert htmx_resp.headers["HX-Push-Url"] == "/calendar?month=2027-01&layers=tracked,all"
    assert calls["search"] == 1

    # Submitted with none checked -> 0 layer queries
    before = dict(calls)
    empty_layers = client.get("/calendar?month=2026-12&layers_submitted=true")
    assert empty_layers.status_code == 200
    assert calls == before


def test_calendar_month_zero_n_plus_one_10_events_and_xss(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, calls = month_client
    acts = [
        make_activity(
            title=f"<script>alert(1)</script> Event {i}" if i == 0 else f"Event {i}",
            start_at=vn(2026, 12, 5, 7 + (i % 8), 0).astimezone(UTC),
            start_has_time=True,
            end_at=vn(2026, 12, 5, 8 + (i % 8), 0).astimezone(UTC),
        )
        for i in range(10)
    ]
    evals = {acts[0].id: _evaluation(acts[0].id, category_code="C1")}

    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: [_participation(acts[0])],
    )
    monkeypatch.setattr(
        calendar_web.catalog_service,
        "search_activities",
        lambda db, q: (
            calls.__setitem__("search", calls["search"] + 1)
            or Page(items=[_summary(a) for a in acts], total=10, page=1, page_size=200)
        ),
    )
    monkeypatch.setattr(
        calendar_web.catalog_service,
        "get_activities",
        lambda db, ids: calls.__setitem__("get_activities", calls["get_activities"] + 1) or acts,
    )
    monkeypatch.setattr(
        calendar_web.drl_service,
        "get_current_evaluations",
        lambda db, ids: calls.__setitem__("get_evals", calls["get_evals"] + 1) or evals,
    )
    monkeypatch.setattr(
        calendar_web.profile_service,
        "get_busy_intervals",
        lambda db, u, s, e: [
            Interval(
                start=vn(2026, 12, 5, 9, 0).astimezone(UTC),
                end=vn(2026, 12, 5, 10, 0).astimezone(UTC),
                kind=IntervalKind.ACTIVITY,
                label="Duplicate Activity",
            ),
            Interval(
                start=vn(2026, 12, 5, 11, 0).astimezone(UTC),
                end=vn(2026, 12, 5, 12, 0).astimezone(UTC),
                kind=IntervalKind.GOOGLE,
                label="Private Google Title",
            ),
        ],
    )

    resp = client.get("/calendar?month=2026-12&layers=tracked,busy,all")
    assert resp.status_code == 200
    assert calls["get_activities"] == 1
    assert calls["get_evals"] == 1
    assert "<script>alert(1)</script>" not in resp.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text
    assert "Private Google Title" not in resp.text
    assert "Duplicate Activity" not in resp.text

    soup = BeautifulSoup(resp.text, "html.parser")
    dec5_cell = soup.find("div", attrs={"data-date": "2026-12-05"})
    assert dec5_cell is not None
    assert len(dec5_cell.find_all(class_="cq-cal-pill")) == 3
    more = dec5_cell.find(class_="cq-cal-more")
    assert more is not None
    assert "+8 khác" in more.get_text()  # 10 activities + 1 Google busy = 11 total -> +8 desktop!


def test_calendar_old_notice_links_redirect_to_settings(month_client) -> None:
    client, _, calls = month_client

    resp = client.get("/calendar?notice=connected", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/calendar/settings?notice=connected"
    assert calls["participations"] == 0

    # The value stays one query parameter even when it contains separators.
    odd = client.get("/calendar?notice=a%26next%3Dx", follow_redirects=False)
    assert odd.headers["location"] == "/calendar/settings?notice=a%26next%3Dx"


def test_calendar_day_route_validation_and_modal_links(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client
    for bad_day in ("abc", "2026-02-30", "1800-01-01"):
        assert client.get(f"/calendar/day/{bad_day}").status_code == 404

    act = make_activity(
        title="Hội thảo Ngày 5",
        start_at=vn(2026, 12, 5, 8, 0).astimezone(UTC),
        start_has_time=True,
        end_at=vn(2026, 12, 5, 10, 0).astimezone(UTC),
    )
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: [_participation(act)],
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activities", lambda db, ids: [act])
    monkeypatch.setattr(
        calendar_web.profile_service,
        "get_busy_intervals",
        lambda db, u, s, e: [
            Interval(
                start=vn(2026, 12, 5, 13, 0).astimezone(UTC),
                end=vn(2026, 12, 5, 15, 0).astimezone(UTC),
                kind=IntervalKind.GOOGLE,
                label="Top Secret Google",
            )
        ],
    )

    resp = client.get("/calendar/day/2026-12-05")
    assert resp.status_code == 200
    assert "Hội thảo Ngày 5" in resp.text
    assert f"/calendar/modal/activity/{act.id}" in resp.text
    assert "Bận" in resp.text
    assert "Lịch Google" in resp.text
    assert "Top Secret Google" not in resp.text


def test_calendar_activity_modal_track_and_tracked_states(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client
    sess = make_session(
        vn(2026, 12, 5, 8, 0).astimezone(UTC),
        vn(2026, 12, 5, 10, 0).astimezone(UTC),
        label="Ca sáng",
    )
    act = make_activity(title="<script>alert(1)</script> Workshop", sessions=[sess])
    ev = _evaluation(
        act.id, category_code="C2", category_name="Học tập", points_min=5, points_max=5
    )

    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", lambda db, aid, **kw: act)
    monkeypatch.setattr(
        calendar_web.drl_service, "get_current_evaluations", lambda db, ids: {act.id: ev}
    )
    monkeypatch.setattr(
        calendar_web.profile_service,
        "check_conflict",
        lambda db, u, a, selected_session_ids=None: ConflictResult(
            status=ConflictStatus.NO_CONFLICT,
            conflicts_with=[],
            feasible_session_ids=[],
            conflicting_session_ids=[],
            message_vi="Không trùng lịch",
        ),
    )

    # Not yet tracked -> shows real POST /tracker/track/{id} form + CSRF field + .ics
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "get_participation_for_activity",
        lambda db, u, aid: None,
    )
    resp = client.get(f"/calendar/modal/activity/{act.id}?session_id={sess.id}")
    assert resp.status_code == 200
    assert "<script>alert(1)</script>" not in resp.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; Workshop" in resp.text
    assert f'action="/tracker/track/{act.id}"' in resp.text
    assert 'name="csrf_token"' in resp.text
    assert "Theo dõi" in resp.text
    assert f"/activities/{act.id}/calendar.ics?session_id={sess.id}" in resp.text
    assert "https://calendar.google.com/calendar/render?" in resp.text
    assert "C2 — Học tập" in resp.text

    # Already tracked -> shows status + link to /tracker
    part = _participation(act, status=ParticipationStatus.REGISTERED)
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "get_participation_for_activity",
        lambda db, u, aid: part,
    )
    tracked_resp = client.get(f"/calendar/modal/activity/{act.id}")
    assert tracked_resp.status_code == 200
    assert "Đã đăng ký" in tracked_resp.text
    assert f"/tracker?focus={part.id}#p-{part.id}" in tracked_resp.text

    # Unknown session -> 404
    assert client.get(f"/calendar/modal/activity/{act.id}?session_id={uuid4()}").status_code == 404

    # Unknown activity -> 404
    def _missing(db, aid, **kw):
        del db, aid, kw
        raise NotFoundError()

    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", _missing)
    assert client.get(f"/calendar/modal/activity/{uuid4()}").status_code == 404


def test_calendar_activity_modal_reads_the_catalog_as_the_logged_in_user(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The catalog hides other students' pending activities based on this viewer id.
    client, user, _ = month_client
    viewers: list[object] = []

    def _hidden(db, aid, *, viewer_user_id):
        del db, aid
        viewers.append(viewer_user_id)
        raise NotFoundError()

    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", _hidden)

    assert client.get(f"/calendar/modal/activity/{uuid4()}").status_code == 404
    assert viewers == [user.id]


def test_calendar_cancelled_activity_only_stays_in_tracked_layer(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client
    act = make_activity(
        title="Buổi đã hủy",
        status="cancelled",
        start_at=vn(2026, 12, 10, 8, 0).astimezone(UTC),
        start_has_time=True,
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activities", lambda db, ids: [act])
    monkeypatch.setattr(
        calendar_web.catalog_service,
        "search_activities",
        lambda db, q: Page(items=[_summary(act)], total=1, page=1, page_size=200),
    )
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: [_participation(act)],
    )

    # Tracked: still on the grid and in the day list, marked as cancelled.
    grid = BeautifulSoup(client.get("/calendar?month=2026-12&layers=tracked").text, "html.parser")
    pill = grid.find("div", attrs={"data-date": "2026-12-10"}).find(class_="cq-cal-pill")
    assert pill is not None
    assert "cq-cal-pill--cancelled" in pill["class"]
    assert "Đã hủy" in pill["aria-label"]
    day = client.get("/calendar/day/2026-12-10?layers=tracked").text
    assert "cq-cal-pill--cancelled" in day
    assert "badge-status-cancelled" in day

    # Not followed: the "all" layer does not offer a cancelled activity.
    other = client.get("/calendar?month=2026-12&layers=all")
    assert "Buổi đã hủy" not in other.text

    # Modal: badge shown, no follow form.
    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", lambda db, aid, **kw: act)
    monkeypatch.setattr(
        calendar_web.tracker_service, "get_participation_for_activity", lambda db, u, aid: None
    )
    monkeypatch.setattr(
        calendar_web.profile_service,
        "check_conflict",
        lambda db, u, a, selected_session_ids=None: ConflictResult(
            status=ConflictStatus.NO_CONFLICT,
            conflicts_with=[],
            feasible_session_ids=[],
            conflicting_session_ids=[],
            message_vi="Không trùng lịch",
        ),
    )
    modal = client.get(f"/calendar/modal/activity/{act.id}").text
    assert "badge-status-cancelled" in modal
    assert f'action="/tracker/track/{act.id}"' not in modal


def test_calendar_busy_intervals_merge_per_day_with_detail_modal(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client

    def _busy(start, end, kind, label=None):
        return Interval(
            start=start.astimezone(UTC), end=end.astimezone(UTC), kind=kind, label=label
        )

    intervals = [
        _busy(vn(2026, 12, 10, 13, 0), vn(2026, 12, 10, 15, 0), IntervalKind.GOOGLE, "SECRET"),
        _busy(vn(2026, 12, 10, 7, 0), vn(2026, 12, 10, 9, 0), IntervalKind.CLASS),
        _busy(vn(2026, 12, 10, 22, 0), vn(2026, 12, 11, 2, 0), IntervalKind.BUSY),
    ]
    monkeypatch.setattr(
        calendar_web.profile_service,
        "get_busy_intervals",
        lambda db, u, s, e: [i for i in intervals if i.start < e and i.end > s],
    )

    # Grid: one pill per day; the interval crossing midnight also marks the next day.
    resp = client.get("/calendar?month=2026-12&layers=busy")
    assert "SECRET" not in resp.text
    soup = BeautifulSoup(resp.text, "html.parser")
    for day_iso, text in (("2026-12-10", "Bận · 3 khoảng"), ("2026-12-11", "Bận · 1 khoảng")):
        pills = soup.find("div", attrs={"data-date": day_iso}).find_all(class_="cq-cal-pill")
        assert len(pills) == 1
        assert pills[0].get_text(strip=True) == text
        assert pills[0]["hx-get"] == f"/calendar/busy/{day_iso}"

    # Modal: every range of the day, in time order, without the Google title.
    modal = client.get("/calendar/busy/2026-12-10")
    assert modal.status_code == 200
    assert "SECRET" not in modal.text
    items = [li.get_text(" ", strip=True) for li in BeautifulSoup(modal.text, "html.parser")("li")]
    assert items == ["07:00–09:00 · Lịch học", "13:00–15:00 · Lịch Google", "Từ 22:00 · Lịch bận"]
    assert "Đến 02:00" in client.get("/calendar/busy/2026-12-11").text

    day_list = client.get("/calendar/day/2026-12-10?layers=busy").text
    assert 'hx-get="/calendar/busy/2026-12-10"' in day_list
    assert "SECRET" not in day_list

    assert "Không có lịch bận" in client.get("/calendar/busy/2026-12-20").text
    assert client.get("/calendar/busy/2026-02-30").status_code == 404


def test_calendar_10_event_day_renders_plus_7_and_compact_plus_8(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client
    acts = [
        make_activity(
            title=f"Sự kiện {i}",
            start_at=vn(2026, 12, 10, 7 + (i % 9), 0).astimezone(UTC),
            start_has_time=True,
        )
        for i in range(10)
    ]
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: [_participation(a) for a in acts],
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activities", lambda db, ids: acts)

    resp = client.get("/calendar?month=2026-12&layers=tracked")
    assert resp.status_code == 200
    soup = BeautifulSoup(resp.text, "html.parser")
    dec10 = soup.find("div", attrs={"data-date": "2026-12-10"})
    assert dec10 is not None
    assert len(dec10.find_all(class_="cq-cal-pill")) == 3
    assert dec10.find(class_="cq-cal-more-desktop").get_text(strip=True) == "+7 khác"
    assert dec10.find(class_="cq-cal-more-compact").get_text(strip=True) == "+8 khác"


def test_recommendation_templates_link_to_calendar_settings() -> None:
    rec_list_src = (
        templates.env.loader.get_source(templates.env, "recommendation/list.html")[0]
        if templates.env.loader is not None
        else ""
    )
    home_src = (
        templates.env.loader.get_source(templates.env, "recommendation/home.html")[0]
        if templates.env.loader is not None
        else ""
    )
    assert 'href="/calendar/settings"' in rec_list_src
    assert 'href="/calendar"' not in rec_list_src
    assert 'href="/calendar/settings"' in home_src
    assert 'href="/calendar"' not in home_src


def test_calendar_tracked_layer_includes_confirmed_and_skips_dead_statuses(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client
    seen: list[list[ParticipationStatus]] = []

    def fake_list(db, user_id, statuses=None):
        seen.append(list(statuses or []))
        return []

    monkeypatch.setattr(calendar_web.tracker_service, "list_participations", fake_list)

    resp = client.get("/calendar?layers=tracked")
    assert resp.status_code == 200
    assert seen, "tracked layer must query the tracker"
    assert ParticipationStatus.CONFIRMED in seen[0]
    for dead in (
        ParticipationStatus.WITHDRAWN,
        ParticipationStatus.MISSED,
        ParticipationStatus.NOT_AWARDED,
    ):
        assert dead not in seen[0]


@pytest.mark.parametrize(("total", "warned"), [(500, False), (501, True)])
def test_calendar_all_layer_warns_only_when_results_are_truncated(
    month_client, monkeypatch: pytest.MonkeyPatch, total: int, warned: bool
) -> None:
    client, _, _ = month_client
    page_sizes: list[int] = []
    monkeypatch.setattr(
        calendar_web.catalog_service,
        "search_activities",
        lambda db, q: (
            page_sizes.append(q.page_size)
            or Page(items=[], total=total, page=1, page_size=q.page_size)
        ),
    )

    url = "/calendar?month=2026-12&layers=all"
    full = client.get(url).text
    partial = client.get(
        url, headers={"HX-Request": "true", "HX-Target": "calendar-grid-region"}
    ).text

    assert page_sizes == [500, 500]
    for html in (full, partial):
        assert ("Hiển thị 500 hoạt động đầu tiên" in html) is warned


def test_calendar_empty_layers_parameter_turns_every_layer_off(month_client) -> None:
    client, _, calls = month_client

    assert client.get("/calendar?layers=").status_code == 200
    assert calls["participations"] == calls["recommendations"] == calls["busy"] == 0


def test_build_month_grid_keeps_a_tracked_activity_out_of_lower_layers() -> None:
    first = make_session(vn(2026, 12, 8, 8, 0).astimezone(UTC), label="Ca 1")
    second = make_session(vn(2026, 12, 15, 8, 0).astimezone(UTC), label="Ca 2")
    act = make_activity(title="Hai ca", sessions=[first, second])
    followed = _participation(act).model_copy(update={"selected_session_ids": [first.id]})

    for layers, expected in (
        ({"tracked", "all"}, [("2026-12-08", "tracked")]),
        ({"all"}, [("2026-12-08", "all"), ("2026-12-15", "all")]),
    ):
        grid = month_view.build_month_grid(
            bounds=month_view.month_grid_bounds(2026, 12),
            today=date(2026, 12, 1),
            active_layers=frozenset(layers),
            participations=[followed],
            catalog_activities=[act],
            activities_by_id={act.id: act},
        )
        shown = [
            (cell.day_iso, pill.layer)
            for week in grid.weeks
            for cell in week
            for pill in cell.pills.visible
        ]
        assert shown == expected


def test_calendar_activity_pills_link_to_the_detail_page_without_javascript(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client
    act = make_activity(title="Có đường dẫn", start_at=vn(2026, 12, 10, 8, 0).astimezone(UTC))
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: [_participation(act)],
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activities", lambda db, ids: [act])

    for url in (
        "/calendar?month=2026-12&layers=tracked",
        "/calendar/day/2026-12-10?layers=tracked",
    ):
        soup = BeautifulSoup(client.get(url).text, "html.parser")
        link = soup.find("a", attrs={"href": f"/activities/{act.id}"})
        assert link is not None
        assert link["hx-get"] == f"/calendar/modal/activity/{act.id}"


def test_calendar_busy_failure_keeps_the_other_layers(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client
    act = make_activity(title="Vẫn hiển thị", start_at=vn(2026, 12, 10, 8, 0).astimezone(UTC))
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: [_participation(act)],
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activities", lambda db, ids: [act])

    def _boom(db, user_id, start, end):
        raise CalendarUnavailableError()

    monkeypatch.setattr(calendar_web.profile_service, "get_busy_intervals", _boom)
    warning = "Không tải được lịch bận lúc này."

    for url in ("/calendar?month=2026-12", "/calendar/day/2026-12-10"):
        resp = client.get(url)
        assert resp.status_code == 200
        assert "Vẫn hiển thị" in resp.text and warning in resp.text
    busy = client.get("/calendar/busy/2026-12-10")
    assert warning in busy.text and "Không có lịch bận" not in busy.text


def test_calendar_cancelled_activity_modal_offers_no_calendar_actions(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = month_client
    act = make_activity(
        title="Đã hủy rồi",
        start_at=vn(2026, 12, 10, 8, 0).astimezone(UTC),
        start_has_time=True,
        status=ActivityStatus.CANCELLED,
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", lambda db, aid, **kw: act)
    monkeypatch.setattr(
        calendar_web.profile_service,
        "check_conflict",
        lambda db, u, activity, selected_session_ids=None: ConflictResult(
            status=ConflictStatus.NO_CONFLICT,
            conflicts_with=[],
            feasible_session_ids=[],
            conflicting_session_ids=[],
            message_vi="Không trùng lịch",
        ),
    )

    text = client.get(f"/calendar/modal/activity/{act.id}").text
    assert "Xem chi tiết" in text
    assert "calendar.ics" not in text and "Thêm vào Google Calendar" not in text


def test_build_month_grid_groups_multi_day_activities_per_week(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Multi-day activities spanning >=2 consecutive days in a week become WeekSpanBars."""
    client, _, _ = month_client
    multi_act = make_activity(
        title="HEALTHY CHALLENGE",
        start_at=vn(2026, 12, 1, 0, 0).astimezone(UTC),
        end_at=vn(2026, 12, 11, 0, 0).astimezone(UTC),
        start_has_time=False,
    )
    weekend_act = make_activity(
        title="Về với ngoại thành",
        start_at=vn(2026, 12, 12, 8, 0).astimezone(UTC),
        end_at=vn(2026, 12, 13, 17, 0).astimezone(UTC),
        start_has_time=True,
    )
    single_act = make_activity(
        title="Hội thảo AI",
        start_at=vn(2026, 12, 12, 14, 0).astimezone(UTC),
        start_has_time=True,
    )
    participations = [
        _participation(multi_act),
        _participation(weekend_act),
        _participation(single_act),
    ]
    evals = {
        multi_act.id: _evaluation(multi_act.id, category_code="C3"),
        weekend_act.id: _evaluation(weekend_act.id, category_code="C3"),
        single_act.id: _evaluation(single_act.id, category_code="C2"),
    }

    bounds = month_view.month_grid_bounds(2026, 12)
    grid = month_view.build_month_grid(
        bounds=bounds,
        today=date(2026, 12, 8),
        active_layers=frozenset({"tracked"}),
        participations=participations,
        evaluations_by_id=evals,
    )

    # Week 0 (Nov 30 - Dec 6): HEALTHY CHALLENGE spans Tue Dec 1 (col 2) .. Sun Dec 6 (col 7), continues next week.
    assert len(grid.week_spans[0]) == 1
    w0_bar = grid.week_spans[0][0]
    assert w0_bar.pill.title == "HEALTHY CHALLENGE"
    assert (w0_bar.start_col, w0_bar.span, w0_bar.lane) == (2, 6, 0)
    assert w0_bar.continues_prev is False and w0_bar.continues_next is True

    # Week 1 (Dec 7 - Dec 13): HEALTHY CHALLENGE spans Mon..Thu (col 1, len 4, lane 0);
    # Về với ngoại thành spans Sat..Sun (col 6, len 2, lane 0 - non-overlapping!).
    assert [(b.pill.title, b.start_col, b.span, b.lane) for b in grid.week_spans[1]] == [
        ("HEALTHY CHALLENGE", 1, 4, 0),
        ("Về với ngoại thành", 6, 2, 0),
    ]
    sat_cell = grid.weeks[1][5]
    assert sat_cell.day_iso == "2026-12-12"
    assert sat_cell.span_lanes == 1

    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: participations,
    )
    monkeypatch.setattr(
        calendar_web.catalog_service,
        "get_activities",
        lambda db, ids: [multi_act, weekend_act, single_act],
    )
    monkeypatch.setattr(calendar_web.drl_service, "get_current_evaluations", lambda db, ids: evals)

    monkeypatch.setattr(calendar_web.timeutil, "now", lambda: vn(2026, 12, 8, 0, 0))
    html = client.get("/calendar?month=2026-12&layers=tracked").text
    soup = BeautifulSoup(html, "html.parser")
    span_bars = soup.select(".cq-cal-span-bar")
    assert len(span_bars) == 3
    assert ["is-past" in bar["class"] for bar in span_bars] == [True, False, False]
    assert any(
        "cq-cal-span-col-6" in b["class"] and "cq-cal-span-len-2" in b["class"] for b in span_bars
    )
    sat_dom = soup.find("div", attrs={"data-date": "2026-12-12"})
    assert sat_dom is not None
    assert "cq-cal-cell--lanes-1" in sat_dom["class"]
    assert len(sat_dom.select("li.is-spanned-desktop")) == 1


def test_calendar_modal_postponed_hides_old_schedule_conflict_track_and_export(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.contracts.activity import SessionDTO

    client, _, _ = month_client
    sess = SessionDTO(
        id=uuid4(),
        label="Buổi 1",
        start_at=vn(2026, 12, 18, 9, 0).astimezone(UTC),
        start_has_time=True,
        end_at=vn(2026, 12, 18, 11, 0).astimezone(UTC),
        location_text="Hội trường I",
        campus_code="nvc",
    )
    act = make_activity(
        title="Hội thảo Tạm hoãn",
        status="published",
        schedule_postponed=True,
        start_at=vn(2026, 12, 18, 9, 0).astimezone(UTC),
        start_has_time=True,
        end_at=vn(2026, 12, 18, 11, 0).astimezone(UTC),
        sessions=[sess],
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", lambda db, aid, **kw: act)
    monkeypatch.setattr(calendar_web.drl_service, "get_current_evaluations", lambda db, ids: {})
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "get_participation_for_activity",
        lambda db, u, aid: _participation(act, status=ParticipationStatus.PLANNED),
    )

    for qs in ("", f"?session_id={sess.id}"):
        resp = client.get(f"/calendar/modal/activity/{act.id}{qs}")
        assert resp.status_code == 200
        body = resp.text
        assert body.count("Tạm hoãn · Chưa có lịch mới") == 1
        assert "09:00" not in body
        assert "18/12/2026" not in body
        assert "cq-cal-modal__conflict" not in body
        assert f'action="/tracker/track/{act.id}"' not in body
        assert "Đang theo dõi" not in body
        assert "Thêm vào Google Calendar" not in body
        assert "Tải .ics" not in body
        assert f'href="/activities/{act.id}?back=/calendar"' in body
        assert "Đóng" in body

    # Once resumed (schedule_postponed=False), modal restores time and actions.
    resumed = act.model_copy(update={"schedule_postponed": False})
    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", lambda db, aid, **kw: resumed)
    monkeypatch.setattr(
        calendar_web.profile_service,
        "check_conflict",
        lambda db, u, a, selected_session_ids=None: ConflictResult(
            status=ConflictStatus.NO_CONFLICT,
            conflicts_with=[],
            feasible_session_ids=[],
            conflicting_session_ids=[],
            message_vi="Không trùng lịch",
        ),
    )
    resp_resumed = client.get(f"/calendar/modal/activity/{act.id}")
    assert resp_resumed.status_code == 200
    assert "Tạm hoãn · Chưa có lịch mới" not in resp_resumed.text
    assert "09:00" in resp_resumed.text
    assert "Thêm vào Google Calendar" in resp_resumed.text
    assert "Tải .ics" in resp_resumed.text


def test_calendar_postponed_grid_tooltip_day_list_sessions_and_multiday(
    month_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BUG 03: postponed activities hide old clock times in grid, tooltip, day list, sessions, and span bars."""
    client, _, _ = month_client
    single = make_activity(
        title="Ngày hội việc làm tháng 12",
        start_at=vn(2026, 12, 16, 19, 57).astimezone(UTC),
        start_has_time=True,
        end_at=vn(2026, 12, 16, 23, 57).astimezone(UTC),
        schedule_postponed=True,
    )
    multiday = make_activity(
        title="Trại học thuật nhiều ngày",
        start_at=vn(2026, 12, 18, 8, 30).astimezone(UTC),
        start_has_time=True,
        end_at=vn(2026, 12, 23, 17, 0).astimezone(UTC),
        schedule_postponed=True,
    )
    sess = make_session(
        vn(2026, 12, 22, 14, 15).astimezone(UTC),
        vn(2026, 12, 22, 16, 45).astimezone(UTC),
        label="Buổi chiều",
    )
    multi_sess = make_activity(
        title="Chuỗi seminar",
        start_at=sess.start_at,
        start_has_time=True,
        end_at=sess.end_at,
        sessions=[sess],
        schedule_postponed=True,
    )
    all_acts = [single, multiday, multi_sess]
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: [
            _participation(single),
            _participation(multiday),
            _participation(multi_sess, selected_session_ids=[sess.id]),
        ],
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activities", lambda db, ids: all_acts)

    grid_resp = client.get("/calendar?month=2026-12&layers=tracked")
    assert grid_resp.status_code == 200
    soup = BeautifulSoup(grid_resp.text, "html.parser")

    # Single-day postponed pill & day details template: no old clock 19:57
    dec16 = soup.find("div", attrs={"data-date": "2026-12-16"})
    assert dec16 is not None
    pill = dec16.find(class_="cq-cal-pill")
    assert pill is not None
    assert "cq-cal-pill--postponed" in pill["class"]
    assert pill.find(class_="cq-cal-pill__time").get_text(strip=True) == "Tạm hoãn"
    assert "19:57" not in pill.get_text()
    assert "19:57" not in pill["title"]
    assert "Tạm hoãn · Chưa có lịch mới" in pill["title"]
    tpl = dec16.find("template", attrs={"data-calendar-day-details": "2026-12-16"})
    assert tpl is not None
    assert "Tạm hoãn · Chưa có lịch mới" in str(tpl)
    assert "19:57" not in str(tpl)

    # Multi-day span bar across two weeks: EVERY week bar shows Tạm hoãn, no old 08:30
    span_bars = soup.find_all(
        "a", attrs={"data-activity-id": str(multiday.id)}, class_="cq-cal-span-bar"
    )
    assert len(span_bars) == 2
    for span_bar in span_bars:
        assert "cq-cal-pill--postponed" in span_bar["class"]
        assert "08:30" not in span_bar.get_text()
        assert "Tạm hoãn" in span_bar.get_text()
        assert "Tạm hoãn · Chưa có lịch mới" in span_bar["title"]

    # Multi-session postponed pill: shows Tạm hoãn + session label in tooltip, no 14:15
    dec22 = soup.find("div", attrs={"data-date": "2026-12-22"})
    sess_pill = dec22.find(class_="cq-cal-pill")
    assert sess_pill is not None
    assert "14:15" not in sess_pill["title"]
    assert "Tạm hoãn · Chưa có lịch mới" in sess_pill["title"]
    assert "Buổi chiều" in sess_pill["title"]

    # Day list modal: shows Tạm hoãn · Chưa có lịch mới ONCE (no duplicate badge), no 19:57
    day_resp = client.get("/calendar/day/2026-12-16?layers=tracked")
    assert day_resp.status_code == 200
    assert day_resp.text.count("Tạm hoãn") == 1
    assert "Tạm hoãn · Chưa có lịch mới" in day_resp.text
    assert "19:57" not in day_resp.text
    assert "cq-cal-pill--postponed" in day_resp.text

    # Resumed schedule restores normal clock display
    resumed = single.model_copy(
        update={
            "schedule_postponed": False,
            "start_at": vn(2026, 12, 16, 9, 0).astimezone(UTC),
            "end_at": vn(2026, 12, 16, 11, 0).astimezone(UTC),
        }
    )
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "list_participations",
        lambda db, u, statuses=None: [_participation(resumed)],
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activities", lambda db, ids: [resumed])
    resumed_grid = client.get("/calendar?month=2026-12&layers=tracked").text
    assert "09:00" in resumed_grid
    assert "cq-cal-pill--postponed" not in resumed_grid
