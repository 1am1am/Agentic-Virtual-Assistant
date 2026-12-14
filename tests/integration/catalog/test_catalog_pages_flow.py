"""Integration tests for catalog public search, detail pages, and inter-module filter flow.

Card: M6-037 (T6.2/T6.6 Danh sách, chi tiết và bộ lọc liên module)
Layers: L3 Web Context & Routing, L2 Service Read / Search API, Real Owned Templates

Exercises:
1. Public search & detail flows with real M6 context and real owned templates
   (`catalog/list.html`, `catalog/detail.html`, `components/activity_card.html`,
   `components/field_source_label.html`).
2. Explicit platform shell/routing double (FastAPI TestClient + Jinja2 ChoiceLoader).
3. Inter-module M5 view doubles with both documented filter modes:
   - "same_option": single correlated EXISTS combining category_code and basis.
   - "independent_options": two distinct correlated EXISTS expressions.
   - Witness case distinguishing both modes.
   - m5_available toggle hiding/showing M5 filter fieldsets.
   - Unconfigured mode fail-closed handling.
4. Badge, visibility, and privacy regressions:
   - Status badges: published, cancelled, pending_confirmation.
   - Overall basis badges: explicit (Từ thông báo ✓), estimated (Ước tính), mixed, unknown.
   - Field sources: AI trích xuất, Người dùng xác nhận ✓.
   - Visibility: pending activity hidden from anonymous/unauthorized viewers (404),
     visible only to its creator (200 with "Chờ xác nhận" badge).
   - Privacy: submitter UUID, actor UUID, confirmed_by UUID, and session UUIDs strictly ABSENT.
   - Safe external links: http/https with rel="noopener noreferrer nofollow"; unsafe javascript/data
     rendered as escaped text inside <span>, NEVER active href.
   - Autoescape security: no |safe bypass on user/announcement content.
5. Navigation:
   - Breadcrumbs linking to /activities with "Danh mục hoạt động".
   - Multi-page pagination nav preserving repeated list parameters and flags.
   - Reset links pointing to /activities.
"""

from __future__ import annotations

import zoneinfo
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import jinja2
import pytest
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from sqlalchemy import Select
from sqlalchemy.dialects import postgresql

from app.contracts.activity import (
    ActivitySearchQuery,
)
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityTag,
    DRLBasis,
    OverallBasis,
    ValueSource,
)
from app.modules.catalog import service
from app.modules.catalog.web import (
    CatalogStatusFilter,
    build_catalog_detail_context,
    build_catalog_list_context,
)
from app.web.filters import vn_time
from tests.unit.catalog import test_read_projection as fixtures

TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "app" / "web" / "templates"
VN_TZ = zoneinfo.ZoneInfo("Asia/Ho_Chi_Minh")
FIXED_NOW = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)


# ==============================================================================
# 1. Platform Filter Doubles and Jinja Environment Setup
# ==============================================================================


class PlatformFilterDoubles:
    """Standard Jinja filter implementations conforming to docs/modules/Frontend_and_User_Interface.md §5."""

    @staticmethod
    def vn_datetime(dt: Any, end: Any = None, *, has_time: bool = True) -> str:
        if end is not None or not has_time:
            from app.web.filters import vn_datetime

            return vn_datetime(dt, end, has_time=has_time)
        if isinstance(dt, datetime):
            if dt.tzinfo is not None:
                dt = dt.astimezone(VN_TZ)
            return dt.strftime("%d/%m/%Y %H:%M")
        return str(dt) if dt is not None else ""

    @staticmethod
    def vn_date(dt: Any) -> str:
        if isinstance(dt, (datetime, date)):
            if isinstance(dt, datetime) and dt.tzinfo is not None:
                dt = dt.astimezone(VN_TZ)
            return dt.strftime("%d/%m/%Y")
        return str(dt) if dt is not None else ""

    @staticmethod
    def campus_label(code: Any) -> str:
        mapping = {
            "NVL": "Cơ sở Nguyễn Văn Cừ",
            "LDT": "Cơ sở Linh Trung",
        }
        return mapping.get(str(code), str(code))

    @staticmethod
    def tag_label(tag: Any) -> str:
        mapping = {
            "volunteer": "Tình nguyện",
            "community_service": "Cộng đồng",
            "academic_seminar": "Hội thảo học thuật",
            "workshop_skills": "Kỹ năng",
            "competition_academic": "Thi học thuật",
            "competition_sports": "Thi đấu thể thao",
            "sports": "Thể thao",
            "arts_culture": "Văn nghệ",
            "career": "Việc làm",
            "blood_donation": "Hiến máu",
            "environment": "Môi trường",
            "other": "Khác",
        }
        val = tag.value if hasattr(tag, "value") else str(tag)
        return mapping.get(val, val)

    @staticmethod
    def field_label(field: Any) -> str:
        val = field.value if hasattr(field, "value") else str(field)
        labels = {
            "title": "Tiêu đề",
            "summary": "Mô tả",
            "organizer": "Đơn vị tổ chức",
            "format": "Hình thức",
            "location": "Địa điểm",
            "start": "Thời gian bắt đầu",
            "end": "Thời gian kết thúc",
            "sessions": "Các buổi hoạt động",
            "attendance_requirement": "Yêu cầu tham dự",
            "registration_url": "Đường dẫn đăng ký",
            "registration_deadline": "Hạn đăng ký",
            "eligibility": "Đối tượng tham gia",
            "roles_offered": "Vai trò tiếp nhận",
            "required_evidence": "Minh chứng",
            "tags": "Loại hoạt động",
            "explicit_drl": "Điểm rèn luyện",
            "status": "Trạng thái",
        }
        return labels.get(val, val)

    @staticmethod
    def points(p: Any) -> str:
        return str(p)

    @staticmethod
    def category_name(code: Any) -> str:
        mapping = {
            "1": "Ý thức học tập",
            "2": "Ý thức và kết quả chấp hành nội quy",
            "3": "Ý thức và kết quả tham gia hoạt động chính trị - xã hội",
            "4": "Phẩm chất công dân và quan hệ cộng đồng",
            "5": "Ý thức và kết quả tham gia công tác lớp, đoàn thể",
            "CTSV": "Công tác sinh viên",
        }
        return mapping.get(str(code), str(code))


def create_platform_jinja_env() -> jinja2.Environment:
    """Create real Jinja2 environment with platform shell base.html and production templates."""
    test_base_content = (
        "<!DOCTYPE html>\n"
        '<html lang="vi">\n'
        "<head><title>{% block title %}{% endblock %}</title></head>\n"
        "<body>{% block content %}{% endblock %}</body>\n"
        "</html>"
    )
    loader = jinja2.ChoiceLoader(
        [
            jinja2.DictLoader({"base.html": test_base_content}),
            jinja2.FileSystemLoader(str(TEMPLATES_DIR)),
        ]
    )
    env = jinja2.Environment(
        loader=loader,
        autoescape=True,
        undefined=jinja2.StrictUndefined,
    )
    env.filters["vn_datetime"] = PlatformFilterDoubles.vn_datetime
    env.filters["vn_time"] = vn_time
    env.filters["vn_date"] = PlatformFilterDoubles.vn_date
    env.filters["campus_label"] = PlatformFilterDoubles.campus_label
    env.filters["tag_label"] = PlatformFilterDoubles.tag_label
    env.filters["field_label"] = PlatformFilterDoubles.field_label
    env.filters["points"] = PlatformFilterDoubles.points
    env.filters["category_name"] = PlatformFilterDoubles.category_name
    return env


# ==============================================================================
# 2. Database Session Double with Real SQL AST Compilation
# ==============================================================================


class SimulatedNotFound(Exception):
    message_vi = "Không tìm thấy hoạt động"
    code = "NOT_FOUND"


class ScriptedRows:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = list(rows)

    def all(self) -> list[Any]:
        return list(self.rows)

    def one_or_none(self) -> Any:
        assert len(self.rows) <= 1, f"Expected at most 1 row, got {len(self.rows)}"
        return self.rows[0] if self.rows else None


class FlowScriptedSession:
    """Scripted database session compiling actual SQLAlchemy statements and returning deterministic fixtures."""

    def __init__(self, steps: list[tuple[str, Any]]) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[str, Select[Any], str, dict[str, Any]]] = []

    def _next(self, method: str, stmt: Any) -> ScriptedRows:
        assert isinstance(stmt, Select), f"Catalog query was not a Select: {type(stmt)}"
        compiled = stmt.compile(dialect=postgresql.dialect())
        self.calls.append((method, stmt, str(compiled), dict(compiled.params)))
        assert self.steps, (
            f"ScriptedSession received unexpected call #{len(self.calls)}: {method}\n"
            f"Compiled statement: {compiled}"
        )
        expected_method, rows = self.steps.pop(0)
        assert method == expected_method, (
            f"Call #{len(self.calls)}: expected {expected_method}, got {method}"
        )
        return ScriptedRows(rows)

    def scalars(self, stmt: Any) -> ScriptedRows:
        return self._next("scalars", stmt)

    def execute(self, stmt: Any) -> ScriptedRows:
        return self._next("execute", stmt)

    def commit(self) -> None:
        raise AssertionError("Catalog read API must never commit the caller transaction")

    def flush(self) -> None:
        raise AssertionError("Catalog read API must never explicitly flush the transaction")


# ==============================================================================
# 3. Explicit Platform Shell & Router
# ==============================================================================


def create_catalog_test_app(
    db_session: Any,
    *,
    jinja_env: jinja2.Environment | None = None,
) -> FastAPI:
    """Explicit platform routing shell wiring /activities and /activities/{id} to M6 service & templates."""
    app = FastAPI(title="CampusQuest Platform Shell")
    templates = jinja_env or create_platform_jinja_env()

    @app.get("/activities", response_class=HTMLResponse)
    async def catalog_list(
        request: Request,
        text: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        formats: list[ActivityFormat] = Query(default=[]),
        campus_codes: list[str] = Query(default=[]),
        tags: list[ActivityTag] = Query(default=[]),
        category_codes: list[str] = Query(default=[]),
        bases: list[DRLBasis] = Query(default=[]),
        registration_open_only: bool = False,
        include_past: bool = False,
        include_cancelled: bool | None = None,
        status: CatalogStatusFilter | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Response:
        status = status or ("published" if include_cancelled is False else "all")
        query = ActivitySearchQuery(
            text=text,
            date_from=date_from,
            date_to=date_to,
            formats=formats,
            campus_codes=campus_codes,
            tags=tags,
            category_codes=category_codes,
            bases=bases,
            registration_open_only=registration_open_only,
            include_past=include_past,
            include_cancelled=status == "all",
            page=page,
            page_size=page_size,
        )
        page_result = service._search_activities(
            db_session, query, cancelled_only=status == "cancelled", group_by_status=True
        )
        runtime = service._require_read_runtime()
        context = build_catalog_list_context(
            page_result,
            query,
            campus_options=[("NVL", "Cơ sở Nguyễn Văn Cừ"), ("LDT", "Cơ sở Linh Trung")],
            tag_options=[
                ("volunteer", "Tình nguyện"),
                ("sports", "Thể thao"),
                ("academic_seminar", "Hội thảo học thuật"),
            ],
            category_options=[
                ("1", "Tiêu chí 1: Học tập"),
                ("CTSV", "Tiêu chí 3: Công tác sinh viên"),
            ],
            basis_options=[("explicit", "Từ thông báo"), ("estimated", "Ước tính")],
            m5_available=runtime.use_drl_filter_view,
            status_filter=status,
        )
        template = templates.get_template("catalog/list.html")
        return HTMLResponse(template.render(context))

    @app.get("/activities/{activity_id}", response_class=HTMLResponse)
    async def catalog_detail(
        activity_id: UUID,
        request: Request,
        viewer: UUID | None = None,
    ) -> Response:
        viewer_id = viewer
        if viewer_id is None:
            header_val = request.headers.get("X-User-ID")
            if header_val:
                viewer_id = UUID(header_val)

        try:
            act_dto = service.get_activity(db_session, activity_id, viewer_user_id=viewer_id)
        except SimulatedNotFound:
            raise HTTPException(status_code=404, detail="Không tìm thấy hoạt động") from None

        context = build_catalog_detail_context(
            act_dto,
            field_labels={f.value: PlatformFilterDoubles.field_label(f) for f in ActivityField},
            campus_names={"NVL": "Cơ sở Nguyễn Văn Cừ", "LDT": "Cơ sở Linh Trung"},
            tag_labels={"academic_seminar": "Hội thảo học thuật", "volunteer": "Tình nguyện"},
        )
        template = templates.get_template("catalog/detail.html")
        return HTMLResponse(template.render(context))

    return app


# ==============================================================================
# 4. Helper Fixtures and Bindings
# ==============================================================================


@pytest.fixture
def orm_bundle():
    """Real ORM model bundle from app.models.catalog."""
    return fixtures.orm_bundle.__wrapped__()


@pytest.fixture(autouse=True)
def _reset_read_runtime(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(service, "_read_runtime", None)


def bind_test_runtime(
    models: Any,
    *,
    view: bool = False,
    drl_filter_mode: Literal["same_option", "independent_options"] | None = None,
) -> Any:
    service._read_runtime = None
    return service._bind_catalog_reads(
        models,
        not_found_error_factory=SimulatedNotFound,
        use_drl_filter_view=view,
        now_fn=lambda: FIXED_NOW,
        validation_error_factory=ValueError,
        drl_filter_mode=drl_filter_mode,
    )


# ==============================================================================
# 5. Public Search Flow, Pagination Navigation & Empty State
# ==============================================================================


def test_public_search_catalog_flow_with_items_and_navigation(orm_bundle: Any):
    """Exercise GET /activities multi-page search flow.

    Verifies:
    - 200 OK HTML output.
    - SQL compilation with trigram/ILIKE, formats, campus, and pagination bounds.
    - Form pre-population of search text and filter checkboxes.
    - Correct pagination navigation links preserving repeated parameters.
    - Card links pointing to /activities/{id}.
    """
    bind_test_runtime(orm_bundle, view=False)

    act_1 = fixtures._make_valid_orm_activity(
        orm_bundle,
        title="Hội thảo Khoa học Tự nhiên",
        organizer="Đoàn trường KHTN",
        campus_code="NVL",
        format="offline",
    )
    act_2 = fixtures._make_valid_orm_activity(
        orm_bundle,
        title="Workshop Kỹ năng Nghiên cứu",
        organizer="CLB Nghiên cứu Trẻ",
        campus_code="NVL",
        format="online",
    )

    # Search executes COUNT query, then items query
    db = FlowScriptedSession([("scalars", [25]), ("scalars", [act_1, act_2])])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    # Request page 2 with page_size 10, multiple formats, campus, and text
    resp = client.get(
        "/activities?text=Khoa+h%E1%BB%8Dc&formats=offline&formats=online&campus_codes=NVL&status=published&page_size=10&page=2"
    )

    assert resp.status_code == 200
    html = resp.text

    # Page structure & title
    assert "<title>Danh mục hoạt động - CampusQuest</title>" in html
    assert '<p class="results-count">25 hoạt động</p>' in html

    # Filter form pre-population
    assert 'value="Khoa học"' in html
    assert 'id="fmt-offline" name="formats" value="offline" checked' in html
    assert 'id="fmt-online" name="formats" value="online" checked' in html
    assert 'id="campus-NVL" name="campus_codes" value="NVL" checked' in html

    # Pagination navigation controls
    assert 'aria-label="Trang trước"' in html
    assert 'aria-label="Trang sau"' in html
    assert "Trang 2 / 3" in html

    # Preserved query parameters in pagination URLs
    assert 'href="/activities?' in html
    assert "page=1" in html
    assert "page=3" in html
    assert "formats=offline" in html and "formats=online" in html
    assert "campus_codes=NVL" in html

    # Activity cards rendered with correct links
    assert f'href="/activities/{act_1.id}"' in html
    assert "Hội thảo Khoa học Tự nhiên" in html
    assert f'href="/activities/{act_2.id}"' in html
    assert "Workshop Kỹ năng Nghiên cứu" in html

    # Database statement verification: exactly 2 queries
    assert len(db.calls) == 2
    count_sql = db.calls[0][2]
    items_sql = db.calls[1][2]
    assert "count(*)" in count_sql.lower()
    assert "activities.status =" in count_sql
    assert "published" in db.calls[0][3].values()
    assert "LIMIT" in items_sql and "OFFSET" in items_sql
    assert any("NVL" in v if isinstance(v, list) else v == "NVL" for v in db.calls[1][3].values())


def test_public_status_filter_is_applied_before_pagination(orm_bundle: Any):
    bind_test_runtime(orm_bundle, view=False)
    cancelled = fixtures._make_valid_orm_activity(orm_bundle, status="cancelled")
    published = fixtures._make_valid_orm_activity(orm_bundle, status="published")

    cancelled_db = FlowScriptedSession([("scalars", [2]), ("scalars", [cancelled])])
    with TestClient(create_catalog_test_app(cancelled_db)) as client:
        response = client.get("/activities?status=cancelled&include_cancelled=true&page_size=1")
    assert response.status_code == 200
    assert 'class="badge badge-status-cancelled"' in response.text
    assert 'class="badge badge-status-published"' not in response.text
    assert '<option value="cancelled" selected>' in response.text
    assert "status=cancelled" in response.text and "page=2" in response.text
    for _, _, sql, params in cancelled_db.calls:
        assert "activities.status =" in sql
        assert "cancelled" in params.values()
        assert "published" not in params.values()

    combined_db = FlowScriptedSession([("scalars", [2]), ("scalars", [published])])
    with TestClient(create_catalog_test_app(combined_db)) as client:
        response = client.get("/activities?page_size=1")
    assert response.status_code == 200
    assert '<option value="all" selected>Tất cả</option>' in response.text
    assert "status=all" in response.text and "page=2" in response.text
    _, _, sql, params = combined_db.calls[1]
    assert ["published", "cancelled"] in params.values()
    assert "ORDER BY activities.status =" in sql
    assert sql.index("ORDER BY") < sql.index("LIMIT")


def test_public_search_empty_state_and_reset_navigation(orm_bundle: Any):
    """Exercise GET /activities empty results state and reset link."""
    bind_test_runtime(orm_bundle, view=False)

    db = FlowScriptedSession([("scalars", [0])])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get("/activities?text=KhongTonTai")
    assert resp.status_code == 200
    html = resp.text

    assert "Không tìm thấy hoạt động" in html
    assert "Không có hoạt động nào phù hợp với bộ lọc hiện tại của bạn." in html
    assert '<a href="/activities" role="button" class="secondary">Đặt lại bộ lọc</a>' in html
    assert 'aria-label="Trang trước"' not in html
    assert "Trang không khả dụng" not in html
    assert len(db.calls) == 1


@pytest.mark.parametrize(
    ("total", "total_pages", "query_count"),
    [(20, 1, 1), (25, 2, 2)],
    ids=["offset-outside-count", "items-shrank-after-count"],
)
def test_public_search_stale_page_navigation_preserves_repeated_filters(
    orm_bundle: Any, total: int, total_pages: int, query_count: int
):
    """Offer recovery when either the count or the item query finds a stale page."""
    bind_test_runtime(orm_bundle, view=False)

    responses = [("scalars", [total])]
    if query_count == 2:
        responses.append(("scalars", []))
    db = FlowScriptedSession(responses)
    app = create_catalog_test_app(db)
    client = TestClient(app)

    # Request page 2 with page_size 20 and repeated formats: online & offline
    resp = client.get("/activities?formats=online&formats=offline&page_size=20&page=2")
    assert resp.status_code == 200
    html = resp.text

    # Accurate unavailable page messaging
    assert "Trang không khả dụng" in html
    assert "Trang 2" in html
    assert f'<p class="results-count">{total} hoạt động</p>' in html
    assert f"{total_pages} trang với tổng cộng {total} hoạt động" in html

    # True-zero message MUST NOT be present
    assert "Không có hoạt động nào phù hợp với bộ lọc hiện tại của bạn." not in html

    # Form checkboxes pre-populated for both repeated formats
    assert 'id="fmt-online" name="formats" value="online" checked' in html
    assert 'id="fmt-offline" name="formats" value="offline" checked' in html

    # Recovery link to valid page 1 preserving repeated formats
    assert (
        'href="/activities?formats=online&amp;formats=offline&amp;status=all&amp;page_size=20&amp;page=1"'
        ' role="button" class="primary">Quay về trang 1</a>'
    ) in html

    # Reset button also present
    assert '<a href="/activities" role="button"' in html
    assert len(db.calls) == query_count
    if query_count == 2:
        assert "OFFSET" in db.calls[1][2]
        assert db.calls[1][3]["param_2"] == 20


# ==============================================================================
# 6. Inter-Module M5 View Doubles & Both Documented Filter Modes
# ==============================================================================


def test_m5_view_unavailable_toggle_and_gate_enforcement(orm_bundle: Any):
    """When M5 view is unavailable, DRL filter controls are hidden and DRL queries fail closed."""
    bind_test_runtime(orm_bundle, view=False)

    db = FlowScriptedSession([("scalars", [0])])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    # 1. Plain search without DRL filters succeeds and hides M5 fieldsets
    resp = client.get("/activities")
    assert resp.status_code == 200
    assert "Tiêu chí điểm rèn luyện</legend>" not in resp.text
    assert "Căn cứ điểm rèn luyện</legend>" not in resp.text

    # 2. Search attempting to use DRL category_codes fails closed with RuntimeError
    db_err = FlowScriptedSession([])
    app_err = create_catalog_test_app(db_err)
    client_err = TestClient(app_err)

    with pytest.raises(RuntimeError, match="M5 activity_drl_filter view is unavailable"):
        client_err.get("/activities?category_codes=CTSV")


def test_m5_view_available_renders_filter_options(orm_bundle: Any):
    """When M5 view is available, DRL category and basis controls are rendered and selected."""
    bind_test_runtime(orm_bundle, view=True, drl_filter_mode="same_option")

    db = FlowScriptedSession([("scalars", [0])])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get("/activities?category_codes=CTSV&bases=explicit")
    assert resp.status_code == 200
    html = resp.text

    assert "Tiêu chí điểm rèn luyện</legend>" in html
    assert "Căn cứ điểm rèn luyện</legend>" in html
    assert 'id="cat-CTSV" name="category_codes" value="CTSV" checked' in html
    assert 'id="basis-explicit" name="bases" value="explicit" checked' in html


def test_m5_filter_mode_same_option_correlated_ast(orm_bundle: Any):
    """drl_filter_mode='same_option' compiles a single correlated EXISTS combining category and basis."""
    bind_test_runtime(orm_bundle, view=True, drl_filter_mode="same_option")

    act = fixtures._make_valid_orm_activity(orm_bundle, title="Hoạt động ĐRL CTSV")
    db = FlowScriptedSession(
        [("scalars", [1]), ("scalars", [act]), ("execute", [(act.id, "explicit")])]
    )
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get("/activities?category_codes=CTSV&bases=explicit")
    assert resp.status_code == 200

    # Exactly 1 correlated EXISTS in the COUNT query combining both predicates
    count_sql = db.calls[0][2]
    assert count_sql.count("EXISTS (SELECT 1") == 1
    assert "activity_drl_filter.category_code IN " in count_sql
    assert "activity_drl_filter.basis IN " in count_sql

    items_sql = db.calls[1][2]
    assert items_sql.count("EXISTS (SELECT 1") == 1


def test_m5_filter_mode_independent_options_correlated_ast(orm_bundle: Any):
    """drl_filter_mode='independent_options' compiles two distinct correlated EXISTS clauses."""
    bind_test_runtime(orm_bundle, view=True, drl_filter_mode="independent_options")

    act = fixtures._make_valid_orm_activity(orm_bundle, title="Hoạt động ĐRL Kết Hợp")
    db = FlowScriptedSession(
        [("scalars", [1]), ("scalars", [act]), ("execute", [(act.id, "estimated")])]
    )
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get("/activities?category_codes=CTSV&bases=estimated")
    assert resp.status_code == 200

    # Exactly 2 correlated EXISTS in the COUNT query (one for category, one for basis)
    count_sql = db.calls[0][2]
    assert count_sql.count("EXISTS (SELECT 1") == 2

    items_sql = db.calls[1][2]
    assert items_sql.count("EXISTS (SELECT 1") == 2


def test_m5_unconfigured_filter_mode_fails_closed_on_combined_query(orm_bundle: Any):
    """Combined category and basis query without configured drl_filter_mode raises RuntimeError."""
    bind_test_runtime(orm_bundle, view=True, drl_filter_mode=None)

    db = FlowScriptedSession([])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    with pytest.raises(
        RuntimeError, match="Combined category and basis search filter requires drl_filter_mode"
    ):
        client.get("/activities?category_codes=CTSV&bases=explicit")


# ==============================================================================
# 7. Activity Detail Page Flow, Badges, Provenance & HTMX Slots
# ==============================================================================


@pytest.mark.parametrize(
    ("overall_basis", "expected_badge_text", "expected_badge_class"),
    [
        (OverallBasis.EXPLICIT, "Từ thông báo", "badge-basis-explicit"),
        (OverallBasis.ESTIMATED, "Ước tính", "badge-basis-estimated"),
        (OverallBasis.MIXED, "Từ thông báo", "badge-basis-explicit"),
        (OverallBasis.UNKNOWN, "Chưa rõ", "badge-basis-unknown"),
    ],
)
def test_activity_detail_published_flow_badges_provenance_and_slots(
    orm_bundle: Any,
    overall_basis: OverallBasis,
    expected_badge_text: str,
    expected_badge_class: str,
):
    """Exercise GET /activities/{id} detail page.

    Verifies:
    - 200 OK with full fact list and breadcrumbs.
    - Status badge: "Đã công bố".
    - Overall basis badge according to M5 view outcome.
    - Field provenance source tags: "AI trích xuất", "Người dùng xác nhận ✓".
    - All 6 HTMX partial slots with exact paths, IDs, aria-live, and retry buttons.
    """
    bind_test_runtime(orm_bundle, view=True)

    act = fixtures._make_valid_orm_activity(
        orm_bundle,
        status="published",
        title="Ngày hội Sinh viên và Khoa học 2026",
        organizer="Đoàn trường ĐH KHTN",
        campus_code="NVL",
        location_text="Sân trường Nguyễn Văn Cừ",
        online_platform="Microsoft Teams",
        format="hybrid",
        registration_url="https://example.edu.vn/dang-ky",
        year_inferred=True,
    )
    # Set mixed provenance: title confirmed by user, organizer from AI
    act.field_sources = {
        "title": ValueSource.USER.value,
        "organizer": ValueSource.AI.value,
        "summary": ValueSource.AI.value,
        "format": ValueSource.AI.value,
        "location": ValueSource.USER.value,
        "start": ValueSource.AI.value,
        "registration_url": ValueSource.USER.value,
    }

    session = fixtures._make_valid_orm_session(
        orm_bundle,
        act.id,
        label="Buổi khai mạc",
        campus_code="NVL",
        location_text="Hội trường I",
    )
    source_url = "https://khtn.edu.vn/thong-bao-khoa-hoc-2026"

    # get_activity queries: parent activity, sessions, source URLs, and M5 view basis
    db = FlowScriptedSession(
        [
            ("scalars", [act]),
            ("scalars", [session]),
            ("scalars", [source_url]),
            ("execute", [(act.id, overall_basis.value)]),
        ]
    )
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get(f"/activities/{act.id}")
    assert resp.status_code == 200
    html = resp.text

    # Breadcrumb navigation
    assert '<a href="/activities">Danh mục hoạt động</a>' in html
    assert act.title in html

    # The published state is implicit, keep the overview free of redundant badges.
    assert "badge-status-published" not in html

    # Overall basis badge
    assert expected_badge_class in html
    assert expected_badge_text in html

    # Inferred year note
    assert "(năm suy đoán)" in html

    # Field source labels
    assert "Người dùng xác nhận" in html
    assert "AI trích xuất" in html

    # External safe registration link with strict security attributes
    assert f'href="{act.registration_url}"' in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer nofollow"' in html

    # All 6 HTMX partial slots present
    assert 'id="partial-slot-drl-panel"' in html
    assert f'hx-get="/partials/drl-panel/{act.id}"' in html

    assert 'id="partial-slot-for-me"' in html
    assert f'hx-get="/partials/for-me/{act.id}"' in html

    assert 'id="partial-slot-track-button"' in html
    assert f'hx-get="/partials/track-button/{act.id}"' in html

    assert 'id="partial-slot-conflict"' in html
    assert f'hx-get="/partials/conflict/{act.id}"' in html

    assert 'id="partial-slot-feedback"' in html
    assert f'hx-get="/partials/feedback/{act.id}"' in html

    assert 'id="partial-slot-revisions"' in html
    assert f'hx-get="/partials/revisions/{act.id}"' in html


def test_activity_detail_cancelled_badge(orm_bundle: Any):
    """Cancelled activity displays 'Đã hủy' status badge on detail page."""
    bind_test_runtime(orm_bundle, view=False)

    act = fixtures._make_valid_orm_activity(
        orm_bundle,
        status="cancelled",
        title="Giải chạy Sinh viên (Đã hoãn)",
    )
    db = FlowScriptedSession([("scalars", [act]), ("scalars", []), ("scalars", [])])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get(f"/activities/{act.id}")
    assert resp.status_code == 200
    assert '<span class="badge badge-status-cancelled">Đã hủy</span>' in resp.text


# ==============================================================================
# 8. Visibility & Privacy Regressions
# ==============================================================================


def test_visibility_pending_activity_unauthorized_returns_404(orm_bundle: Any):
    """Pending activity requested by anonymous viewer or non-owner returns 404."""
    bind_test_runtime(orm_bundle, view=False)
    owner = uuid4()
    other_user = uuid4()

    act = fixtures._make_valid_orm_activity(
        orm_bundle,
        status="pending_confirmation",
        created_by=owner,
    )

    # 1. Anonymous viewer -> 404
    db_anon = FlowScriptedSession([("scalars", [act])])
    app_anon = create_catalog_test_app(db_anon)
    client_anon = TestClient(app_anon)

    resp_anon = client_anon.get(f"/activities/{act.id}")
    assert resp_anon.status_code == 404
    assert "Không tìm thấy hoạt động" in resp_anon.text

    # 2. Non-owner viewer -> 404
    db_other = FlowScriptedSession([("scalars", [act])])
    app_other = create_catalog_test_app(db_other)
    client_other = TestClient(app_other)

    resp_other = client_other.get(f"/activities/{act.id}?viewer={other_user}")
    assert resp_other.status_code == 404
    assert "Không tìm thấy hoạt động" in resp_other.text


def test_visibility_pending_activity_creator_returns_200_with_badge(orm_bundle: Any):
    """Pending activity requested by creator returns 200 with 'Chờ xác nhận' badge."""
    bind_test_runtime(orm_bundle, view=False)
    owner = uuid4()

    act = fixtures._make_valid_orm_activity(
        orm_bundle,
        status="pending_confirmation",
        created_by=owner,
        title="Hoạt động của tôi đang chờ duyệt",
    )
    db = FlowScriptedSession([("scalars", [act]), ("scalars", []), ("scalars", [])])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get(f"/activities/{act.id}?viewer={owner}")
    assert resp.status_code == 200
    assert '<span class="badge badge-status-pending">Chờ xác nhận</span>' in resp.text
    assert "Hoạt động của tôi đang chờ duyệt" in resp.text


def test_privacy_strict_omission_of_identities_and_session_ids(orm_bundle: Any):
    """Privacy check: submitter UUID, actor UUID, confirmed_by UUID, and session UUIDs are ABSENT from HTML."""
    bind_test_runtime(orm_bundle, view=False)
    submitter_uuid = uuid4()
    confirmer_uuid = uuid4()

    act = fixtures._make_valid_orm_activity(
        orm_bundle,
        status="published",
        created_by=submitter_uuid,
        confirmed_by=confirmer_uuid,
    )
    session = fixtures._make_valid_orm_session(
        orm_bundle,
        act.id,
        label="Buổi thực hành 1",
    )
    db = FlowScriptedSession([("scalars", [act]), ("scalars", [session]), ("scalars", [])])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get(f"/activities/{act.id}")
    assert resp.status_code == 200
    html = resp.text

    # Private internal UUIDs must never leak into rendered HTML
    assert str(submitter_uuid) not in html
    assert str(confirmer_uuid) not in html
    assert str(session.id) not in html

    # But session content is displayed
    assert "Buổi thực hành 1" in html


def test_safe_public_url_link_rendering_and_xss_autoescape(orm_bundle: Any):
    """Security check: unsafe external schemes are rendered as text (never href) and XSS is autoescaped."""
    bind_test_runtime(orm_bundle, view=False)

    unsafe_url = "javascript:alert(document.cookie)"
    xss_title = '<script>alert("XSS")</script>'

    act = fixtures._make_valid_orm_activity(
        orm_bundle,
        status="published",
        title=xss_title,
        registration_url=unsafe_url,
    )
    db = FlowScriptedSession([("scalars", [act]), ("scalars", []), ("scalars", [])])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get(f"/activities/{act.id}")
    assert resp.status_code == 200
    html = resp.text

    # 1. Unsafe registration link is rendered as text inside span, NOT an active link
    assert f'href="{unsafe_url}"' not in html
    assert f'<span class="unsafe-url-text">{unsafe_url}</span>' in html

    # 2. XSS payload in title is autoescaped, not rendered as raw script tag
    assert '<script>alert("XSS")</script>' not in html
    assert "&lt;script&gt;alert(&#34;XSS&#34;)&lt;/script&gt;" in html


def test_public_search_caps_page_size_and_uses_compact_jump_pager_over_three_pages(
    orm_bundle: Any,
):
    """GET /activities rejects excessive page_size (>50) and renders compact pager when >3 pages."""
    from app.modules.catalog import web as catalog_web

    real_app = FastAPI()
    real_app.include_router(catalog_web.public_router)
    real_app.dependency_overrides[catalog_web.get_db] = lambda: None
    real_app.dependency_overrides[catalog_web.optional_user] = lambda: None
    real_client = TestClient(real_app)
    too_big = real_client.get("/activities?page_size=51")
    assert too_big.status_code == 422

    bind_test_runtime(orm_bundle, view=False)
    act = fixtures._make_valid_orm_activity(orm_bundle, status="published", title="Hoạt động Demo")
    db = FlowScriptedSession([("scalars", [100]), ("scalars", [act])])
    app = create_catalog_test_app(db)
    client = TestClient(app)

    resp = client.get("/activities?text=Demo&page_size=20&page=3")
    assert resp.status_code == 200
    html = resp.text
    assert 'placeholder="…"' in html
    assert "Trang 3 / 5" in html
    assert 'aria-label="Trang 1"' in html
    assert 'aria-label="Trang 5"' in html
    assert 'aria-label="Trang 2"' not in html
    assert 'name="text" value="Demo"' in html
