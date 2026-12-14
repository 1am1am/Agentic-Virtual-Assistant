"""Unit tests for catalog list and activity detail templates with safe context helpers (M6-023).

Tests:
- Safe public link validation (`safe_public_url`):
  - Valid http/https with netloc preserved unchanged.
  - Rejection of javascript:, data:, file:, missing netloc, control characters, newlines.
- Safe pagination URL builder (`build_pagination_url`):
  - Builds relative `/activities?...` URLs.
  - Preserves repeated query lists (formats, campus_codes, tags, category_codes, bases) via doseq=True.
  - Preserves date filters (date_from, date_to in ISO format) and flags.
  - Replaces 'page' exactly once with target_page.
  - IO-24 guard: target_page >= 1.
  - Positive page_size guard: page_size <= 0 defaults to 20.
  - Query smuggling prevention: user text with &, =, ? is urlencoded.
- Pure context helpers (`build_catalog_list_context`, `build_catalog_detail_context`):
  - Pagination maths: total=0 -> total_pages=1, multi-page bounds, prev/next links.
  - M5 availability boolean toggle.
  - Detail context pairs source URLs with safety while preserving order and duplicates.
- Template rendering with real Jinja2 Environment (autoescape=True, StrictUndefined):
  - Injected test `base.html` double (contract pending: title, content blocks).
  - Injected filter doubles (vn_datetime, vn_date, campus_label, tag_label, field_label).
  - Catalog list: empty state with reset filter link, populated cards via activity_card macro.
  - Controlled options & checked states.
  - M5 category & basis controls hidden when m5_available=False, shown when True.
  - Detail page: all facts, format, location, campus, online platform, roles, attendance, eligibility.
  - Timed start/end (vn_datetime) vs date-only (vn_date).
  - Inferred year indicator "(năm suy đoán)".
  - All 17 canonical ActivityField groups have field_source labels; missing/unknown does not guess AI.
  - Multiple ordered sessions with plain label/time/location/campus; NO session IDs in output.
  - Privacy: sentinel created_by, confirmed_by UUIDs and raw actor IDs ABSENT from HTML.
  - External links: safe http/https rendered with target="_blank" rel="noopener noreferrer nofollow";
    unsafe javascript/data rendered as escaped text inside <span>, NOT active href.
  - All 6 HTMX partial slots present with exact documented paths, unique IDs, aria-live, and retry control:
    1. /partials/drl-panel/{id}
    2. /partials/for-me/{id}
    3. /partials/track-button/{id}
    4. /partials/conflict/{id}
    5. /partials/feedback/{id}
    6. /partials/revisions/{id}
  - Security: no `|safe` filter used in list.html or detail.html; XSS payload autoescaped.
"""

from __future__ import annotations

import urllib.parse
import zoneinfo
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import jinja2
import pytest
from bs4 import BeautifulSoup

from app.contracts.activity import (
    ActivityDTO,
    ActivitySearchQuery,
    ActivitySummaryDTO,
    EligibilityConstraints,
    ExplicitDRLClaim,
    SessionDTO,
)
from app.contracts.common import Page
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    DRLBasis,
    OverallBasis,
    ParticipantRole,
    ValueSource,
)
from app.modules.catalog.web import (
    build_catalog_detail_context,
    build_catalog_list_context,
    build_pagination_url,
    safe_public_url,
)
from app.web.filters import vn_time

TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "app" / "web" / "templates"
VN_TZ = zoneinfo.ZoneInfo("Asia/Ho_Chi_Minh")


# --- Minimal Deterministic Filter Doubles & Test Jinja Environment ----------------------------


class TemplateFilterDoubles:
    """Filter doubles recording calls and simulating deterministic output with VN timezone."""

    @staticmethod
    def vn_datetime(dt: Any, end: Any = None, *, has_time: bool = True) -> str:
        if end is not None or not has_time:
            from app.web.filters import vn_datetime

            return vn_datetime(dt, end, has_time=has_time)
        if isinstance(dt, datetime):
            if dt.tzinfo is not None:
                dt = dt.astimezone(VN_TZ)
            return dt.strftime("%d/%m/%Y %H:%M")
        return str(dt)

    @staticmethod
    def vn_date(dt: Any) -> str:
        if isinstance(dt, datetime):
            if dt.tzinfo is not None:
                dt = dt.astimezone(VN_TZ)
            return dt.strftime("%d/%m/%Y")
        if isinstance(dt, date):
            return dt.strftime("%d/%m/%Y")
        return str(dt)

    @staticmethod
    def campus_label(code: Any) -> str:
        campuses = {
            "nvc": "Cơ sở Nguyễn Văn Cừ",
            "linh_trung": "Cơ sở Linh Trung",
            "online": "Trực tuyến",
            "other": "Khác",
        }
        return campuses.get(str(code), f"Cơ sở {code}")

    @staticmethod
    def tag_label(tag: Any) -> str:
        tag_str = tag.value if hasattr(tag, "value") else str(tag)
        tags = {
            "volunteer": "Tình nguyện",
            "academic_seminar": "Hội thảo học thuật",
            "career": "Hướng nghiệp",
            "sports": "Thể dục thể thao",
        }
        return tags.get(tag_str, tag_str)

    @staticmethod
    def field_label(field: Any) -> str:
        f_str = field.value if hasattr(field, "value") else str(field)
        labels = {
            "title": "Tên hoạt động",
            "summary": "Mô tả",
            "organizer": "Đơn vị tổ chức",
            "format": "Hình thức",
            "location": "Địa điểm",
            "start": "Thời gian bắt đầu",
            "end": "Thời gian kết thúc",
            "sessions": "Các buổi",
            "attendance_requirement": "Yêu cầu tham dự",
            "registration_deadline": "Hạn đăng ký",
            "registration_url": "Đường dẫn đăng ký",
            "eligibility": "Đối tượng",
            "roles_offered": "Vai trò",
            "required_evidence": "Minh chứng",
            "tags": "Loại hoạt động",
            "explicit_drl": "Điểm rèn luyện",
            "status": "Trạng thái",
        }
        return labels.get(f_str, f_str)


@pytest.fixture
def jinja_env() -> jinja2.Environment:
    """Real Jinja2 environment with test-double base.html and production templates."""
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
    env.filters["vn_datetime"] = TemplateFilterDoubles.vn_datetime
    env.filters["vn_time"] = vn_time
    env.filters["vn_date"] = TemplateFilterDoubles.vn_date
    env.filters["campus_label"] = TemplateFilterDoubles.campus_label
    env.filters["tag_label"] = TemplateFilterDoubles.tag_label
    env.filters["field_label"] = TemplateFilterDoubles.field_label
    return env


# --- Helper to create sample DTOs -------------------------------------------------------------


def make_sample_summary(
    activity_id: UUID | None = None,
    title: str = "Tập huấn Kỹ năng sinh viên 2026",
    status: ActivityStatus = ActivityStatus.PUBLISHED,
    overall_basis: OverallBasis | None = OverallBasis.EXPLICIT,
) -> ActivitySummaryDTO:
    return ActivitySummaryDTO(
        id=activity_id or uuid4(),
        title=title,
        summary="Buổi tập huấn trang bị kỹ năng mềm và giao lưu sinh viên.",
        organizer="Đoàn Thanh niên - Hội Sinh viên",
        format=ActivityFormat.OFFLINE,
        campus_code="nvc",
        start_at=datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 11, 20, 11, 30, tzinfo=UTC),
        registration_deadline=datetime(2026, 11, 19, 17, 0, tzinfo=UTC),
        tags=[ActivityTag.WORKSHOP_SKILLS, ActivityTag.VOLUNTEER],
        status=status,
        overall_basis=overall_basis,
    )


def make_sample_detail(
    activity_id: UUID | None = None,
    title: str = "Hội thảo Khoa học Sinh viên 2026",
    status: ActivityStatus = ActivityStatus.PUBLISHED,
    overall_basis: OverallBasis | None = OverallBasis.EXPLICIT,
    created_by: UUID | None = None,
    confirmed_by: UUID | None = None,
    sessions: list[SessionDTO] | None = None,
    source_urls: list[str] | None = None,
    field_sources: dict[ActivityField, ValueSource] | None = None,
    start_has_time: bool = True,
    year_inferred: bool = False,
    registration_url: str | None = "https://example.com/register",
    canonical_url: str | None = "https://example.com/event/123",
    open_to_all: bool | None = True,
) -> ActivityDTO:
    now = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    if sessions is None:
        sessions = [
            SessionDTO(
                id=uuid4(),
                label="Phiên khai mạc",
                start_at=datetime(2026, 11, 21, 8, 0, tzinfo=UTC),
                start_has_time=True,
                end_at=datetime(2026, 11, 21, 11, 30, tzinfo=UTC),
                location_text="Hội trường I",
                campus_code="nvc",
            ),
            SessionDTO(
                id=uuid4(),
                label="Phiên báo cáo chuyên đề",
                start_at=datetime(2026, 11, 21, 13, 30, tzinfo=UTC),
                start_has_time=True,
                end_at=datetime(2026, 11, 21, 16, 30, tzinfo=UTC),
                location_text="Phòng F.102",
                campus_code="nvc",
            ),
        ]
    if source_urls is None:
        source_urls = [
            "https://youth.hcmus.edu.vn/news/101",
            "https://youth.hcmus.edu.vn/news/101",  # duplicate URL to test preservation
            "https://facebook.com/events/202",
        ]
    if field_sources is None:
        field_sources = {
            ActivityField.TITLE: ValueSource.USER,
            ActivityField.SUMMARY: ValueSource.AI,
            ActivityField.ORGANIZER: ValueSource.USER,
            ActivityField.FORMAT: ValueSource.AI,
            ActivityField.LOCATION: ValueSource.AI,
            ActivityField.START: ValueSource.USER,
            ActivityField.END: ValueSource.AI,
            ActivityField.SESSIONS: ValueSource.USER,
            ActivityField.ATTENDANCE: ValueSource.AI,
            ActivityField.REGISTRATION_DEADLINE: ValueSource.AI,
            ActivityField.REGISTRATION_URL: ValueSource.USER,
            ActivityField.ELIGIBILITY: ValueSource.AI,
            ActivityField.ROLES: ValueSource.USER,
            ActivityField.EVIDENCE: ValueSource.AI,
            ActivityField.TAGS: ValueSource.USER,
            ActivityField.EXPLICIT_DRL: ValueSource.AI,
            ActivityField.STATUS: ValueSource.USER,
        }

    return ActivityDTO(
        id=activity_id or uuid4(),
        title=title,
        summary="Hội thảo trình bày các đề tài nghiên cứu khoa học xuất sắc của sinh viên.",
        organizer="Phòng Khoa học Công nghệ",
        format=ActivityFormat.HYBRID,
        campus_code="nvc",
        start_at=datetime(2026, 11, 21, 8, 0, tzinfo=UTC),
        start_has_time=start_has_time,
        end_at=datetime(2026, 11, 21, 16, 30, tzinfo=UTC),
        registration_deadline=datetime(2026, 11, 18, 23, 59, tzinfo=UTC),
        tags=[ActivityTag.ACADEMIC_SEMINAR, ActivityTag.COMPETITION_ACADEMIC],
        status=status,
        overall_basis=overall_basis,
        location_text="Hội trường I và trực tuyến qua MS Teams",
        online_platform="Microsoft Teams",
        sessions=sessions,
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url=registration_url,
        eligibility=EligibilityConstraints(
            open_to_all_students=open_to_all,
            faculty_codes=["CNTT", "KTSX"],
            unmapped_faculties=[],
            cohorts=["K2023", "K2024"],
            other_conditions="Mang theo thẻ sinh viên khi tham dự",
        ),
        roles_offered=[ParticipantRole.PARTICIPANT, ParticipantRole.VOLUNTEER],
        required_evidence="Hình ảnh check-in và giấy chứng nhận tham gia",
        explicit_drl=[
            ExplicitDRLClaim(
                category_text="Tiêu chí 1: Học tập",
                points_text="+3 ĐRL",
                points_min=3,
                points_max=3,
                applies_to_role="participant",
                combination_hint=None,
                excerpt="Cộng 3 điểm rèn luyện tiêu chí 1 cho sinh viên tham dự đầy đủ",
            )
        ],
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        year_inferred=year_inferred,
        field_evidence={},
        field_sources=field_sources,
        created_by=created_by or uuid4(),
        confirmed_by=confirmed_by or uuid4(),
        confirmed_at=now,
        canonical_url=canonical_url,
        source_urls=source_urls,
        created_at=now,
        updated_at=now,
    )


# --- Unit Tests for safe_public_url -----------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://hcmus.edu.vn",
        "http://youth.hcmus.edu.vn/news?id=123&type=event",
        "https://sub.domain.org/path/to/page#section",
        "HTTPS://UPPERCASE.COM/PAGE",
        "http://example.com:8080/path?foo=bar#hash",
        "http://user:pass@example.com/",
        "http://[::1]/",
        "https://example.com:443",
    ],
)
def test_safe_public_url_valid_urls(url: str) -> None:
    assert safe_public_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        # None and empty
        None,
        "",
        "   ",
        # Whitespace at edges
        " https://example.com",
        "https://example.com ",
        " https://example.com/ ",
        # Controls at edges and within (tested against original input before parsing)
        "\thttps://example.com",
        "https://example.com\t",
        "\nhttps://example.com",
        "https://example.com\n",
        "\r\nhttps://example.com",
        "https://example.com\r\n",
        "\x00https://example.com",
        "https://example.com\x00",
        "https://example.com\x1b",
        "https://example.com\x7f",
        "https://good.com\n<script>",
        "https://good.com\x00extra",
        # Backslashes
        "https://example.com\\path",
        "https:\\\\example.com",
        "http://example.com\\",
        # Userinfo only (no hostname)
        "http://user@",
        "http://user:pass@",
        "http://@",
        "https://@",
        # Missing host / authority
        "http://",
        "https://",
        "http://:80",
        "https:///justpath",
        "//schemeless.com",
        # Invalid / out of range ports
        "http://example.com:99999",
        "http://example.com:abc",
        "http://example.com:-1",
        "http://example.com:0",
        # Malformed IPv6
        "http://[invalid-ipv6]",
        "http://[::1:2:3:4:5:6:7:8:9]",
        # Non http/https schemes
        "javascript:alert(1)",
        "JAVASCRIPT:evil()",
        "data:text/html,<script>alert(1)</script>",
        "file:///etc/passwd",
        "ftp://mirror.edu.vn/file.iso",
    ],
)
def test_safe_public_url_rejects_unsafe_and_malformed(url: Any) -> None:
    assert safe_public_url(url) is None


# --- Unit Tests for build_pagination_url ------------------------------------------------------


def test_build_pagination_url_basic_and_guards() -> None:
    query = ActivitySearchQuery(text="hội thảo", page=1, page_size=20)
    url = build_pagination_url(query, target_page=2)
    assert url.startswith("/activities?")
    parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert parsed["text"] == ["hội thảo"]
    assert parsed["page"] == ["2"]
    assert parsed["page_size"] == ["20"]

    # IO-24 guard: target_page < 1 clamped to 1
    url_zero = build_pagination_url(query, target_page=0)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(url_zero).query)["page"] == ["1"]
    url_neg = build_pagination_url(query, target_page=-5)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(url_neg).query)["page"] == ["1"]

    # Positive page_size guard: <= 0 defaults to 20
    query_invalid_size = ActivitySearchQuery(page_size=-10)
    url_size = build_pagination_url(query_invalid_size, target_page=1)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(url_size).query)["page_size"] == ["20"]


def test_build_pagination_url_preserves_repeated_lists_and_flags() -> None:
    query = ActivitySearchQuery(
        formats=[ActivityFormat.OFFLINE, ActivityFormat.ONLINE],
        campus_codes=["nvc", "linh_trung"],
        tags=[ActivityTag.VOLUNTEER, ActivityTag.CAREER],
        category_codes=["tieuchi_1", "tieuchi_2"],
        bases=[DRLBasis.EXPLICIT, DRLBasis.ESTIMATED],
        registration_open_only=True,
        include_past=True,
        include_cancelled=True,
        date_from=date(2026, 11, 1),
        date_to=date(2026, 11, 30),
        page_size=50,
    )
    url = build_pagination_url(query, target_page=3)
    parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)

    assert parsed["formats"] == ["offline", "online"]
    assert parsed["campus_codes"] == ["nvc", "linh_trung"]
    assert parsed["tags"] == ["volunteer", "career"]
    assert parsed["category_codes"] == ["tieuchi_1", "tieuchi_2"]
    assert parsed["bases"] == ["explicit", "estimated"]
    assert parsed["registration_open_only"] == ["true"]
    assert parsed["include_past"] == ["true"]
    assert parsed["include_cancelled"] == ["true"]
    assert parsed["date_from"] == ["2026-11-01"]
    assert parsed["date_to"] == ["2026-11-30"]
    assert parsed["page_size"] == ["50"]
    assert parsed["page"] == ["3"]


def test_build_pagination_url_prevents_smuggling() -> None:
    # Text contains & and = query parameters
    query = ActivitySearchQuery(text="search&page=99&admin=true")
    url = build_pagination_url(query, target_page=2)
    # Ensure text is safely encoded and page appears exactly once
    assert "text=search%26page%3D99%26admin%3Dtrue" in url
    parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert parsed["text"] == ["search&page=99&admin=true"]
    assert parsed["page"] == ["2"]
    assert "admin" not in parsed


# --- Unit Tests for Pure Context Helpers -------------------------------------------------------


def test_build_catalog_list_context_maths() -> None:
    query = ActivitySearchQuery(page=1, page_size=20)

    # Empty page
    empty_page = Page[ActivitySummaryDTO](items=[], total=0, page=1, page_size=20)
    ctx_empty = build_catalog_list_context(empty_page, query)
    assert ctx_empty["total"] == 0
    assert ctx_empty["total_pages"] == 1
    assert ctx_empty["has_previous"] is False
    assert ctx_empty["has_next"] is False
    assert ctx_empty["previous_url"] is None
    assert ctx_empty["next_url"] is None

    # Multi-page (page 1 of 3)
    item = make_sample_summary()
    p1 = Page[ActivitySummaryDTO](items=[item], total=45, page=1, page_size=20)
    ctx_p1 = build_catalog_list_context(p1, query)
    assert ctx_p1["total"] == 45
    assert ctx_p1["total_pages"] == 3
    assert ctx_p1["has_previous"] is False
    assert ctx_p1["has_next"] is True
    assert "page=2" in str(ctx_p1["next_url"])

    # Multi-page (page 2 of 3)
    query_p2 = ActivitySearchQuery(page=2, page_size=20)
    p2 = Page[ActivitySummaryDTO](items=[item], total=45, page=2, page_size=20)
    ctx_p2 = build_catalog_list_context(p2, query_p2)
    assert ctx_p2["has_previous"] is True
    assert ctx_p2["has_next"] is True
    assert "page=1" in str(ctx_p2["previous_url"])
    assert "page=3" in str(ctx_p2["next_url"])


def test_quick_controls_keep_advanced_filters_and_reset_pagination() -> None:
    query = ActivitySearchQuery(text="Hội thảo & AI", tags=[ActivityTag.CAREER], page_size=30)
    page = Page[ActivitySummaryDTO](items=[], total=0, page=2, page_size=30)

    context = build_catalog_list_context(page, query)

    assert context["advanced_filters_active"]
    assert context["query"].text == "Hội thảo & AI"
    preserved = context["quick_preserve"]
    assert ("tags", "career") in preserved
    assert ("page_size", "30") in preserved
    assert all(name not in {"page", "text"} for name, _ in preserved)


def test_build_catalog_detail_context_pairing_and_privacy() -> None:
    sentinel_created_by = uuid4()
    sentinel_confirmed_by = uuid4()
    act = make_sample_detail(
        created_by=sentinel_created_by,
        confirmed_by=sentinel_confirmed_by,
        registration_url="https://good.com/reg",
        source_urls=[
            "https://good.com/1",
            "javascript:bad()",
            "https://good.com/1",  # duplicate preserved
        ],
    )
    ctx = build_catalog_detail_context(act)
    assert ctx["safe_registration_url"] == "https://good.com/reg"
    # Source link items are paired with safety
    assert ctx["source_link_items"] == [
        ("https://good.com/1", "https://good.com/1"),
        ("javascript:bad()", None),
        ("https://good.com/1", "https://good.com/1"),
    ]
    # No exposed created_by or confirmed_by keys in context dictionary
    assert "created_by" not in ctx
    assert "confirmed_by" not in ctx


# --- Full Template Rendering Tests ------------------------------------------------------------


def test_catalog_list_template_empty_state(jinja_env: jinja2.Environment) -> None:
    template = jinja_env.get_template("catalog/list.html")
    query = ActivitySearchQuery()
    page_data = Page[ActivitySummaryDTO](items=[], total=0, page=1, page_size=20)
    ctx = build_catalog_list_context(page_data, query)

    rendered = template.render(**ctx)

    assert "Danh mục hoạt động" in rendered
    assert "Không tìm thấy hoạt động" in rendered
    assert 'href="/activities"' in rendered
    assert "Đặt lại bộ lọc" in rendered
    assert '<form method="get" action="/activities"' in rendered


def test_catalog_list_template_with_items_and_pagination(jinja_env: jinja2.Environment) -> None:
    template = jinja_env.get_template("catalog/list.html")
    item1 = make_sample_summary(title="Hoạt động Một")
    item2 = make_sample_summary(title="Hoạt động Hai")
    query = ActivitySearchQuery(page=1, page_size=20)
    page_data = Page[ActivitySummaryDTO](items=[item1, item2], total=35, page=1, page_size=20)
    ctx = build_catalog_list_context(page_data, query)

    rendered = template.render(**ctx)

    assert "Hoạt động Một" in rendered
    assert "Hoạt động Hai" in rendered
    assert '<p class="results-count">35 hoạt động</p>' in rendered
    assert "Trang 1 / 2" in rendered
    assert 'aria-label="Phân trang"' in rendered
    assert 'aria-label="Trang sau"' in rendered
    assert "page=2" in rendered


def test_catalog_list_template_m5_availability_toggle(jinja_env: jinja2.Environment) -> None:
    template = jinja_env.get_template("catalog/list.html")
    query = ActivitySearchQuery()
    page_data = Page[ActivitySummaryDTO](items=[], total=0, page=1, page_size=20)

    # When m5_available is False: category and basis controls are NOT present
    ctx_no_m5 = build_catalog_list_context(
        page_data,
        query,
        category_options=[("tc1", "Tiêu chí 1")],
        basis_options=[("explicit", "Từ thông báo")],
        m5_available=False,
    )
    rendered_no_m5 = template.render(**ctx_no_m5)
    assert "Tiêu chí điểm rèn luyện</legend>" not in rendered_no_m5
    assert "Căn cứ điểm rèn luyện</legend>" not in rendered_no_m5

    # When m5_available is True: category and basis controls ARE present
    ctx_m5 = build_catalog_list_context(
        page_data,
        query,
        category_options=[("tc1", "Tiêu chí 1")],
        basis_options=[("explicit", "Từ thông báo")],
        m5_available=True,
    )
    rendered_m5 = template.render(**ctx_m5)
    assert "Tiêu chí điểm rèn luyện</legend>" in rendered_m5
    assert "Căn cứ điểm rèn luyện</legend>" in rendered_m5
    assert 'name="category_codes" value="tc1"' in rendered_m5
    assert 'name="bases" value="explicit"' in rendered_m5


def test_catalog_list_template_filter_controls_checked_and_mobile_details(
    jinja_env: jinja2.Environment,
) -> None:
    template = jinja_env.get_template("catalog/list.html")
    query = ActivitySearchQuery(
        text="Ngày hội",
        date_from=date(2026, 11, 10),
        date_to=date(2026, 11, 20),
        formats=[ActivityFormat.OFFLINE],
        campus_codes=["nvc"],
        tags=[ActivityTag.VOLUNTEER],
        registration_open_only=True,
        include_past=True,
        include_cancelled=True,
        page_size=30,
    )
    page_data = Page[ActivitySummaryDTO](items=[], total=0, page=1, page_size=30)
    ctx = build_catalog_list_context(
        page_data,
        query,
        campus_options=[("nvc", "Cơ sở Nguyễn Văn Cừ"), ("linh_trung", "Cơ sở Linh Trung")],
        tag_options=[("volunteer", "Tình nguyện"), ("career", "Hướng nghiệp")],
    )
    rendered = template.render(**ctx)

    # Collapsible semantic details for mobile
    assert "<details" in rendered
    assert "<summary" in rendered
    assert 'aria-label="Bộ lọc nâng cao' in rendered
    assert "cq-nav-icon-filter" in rendered

    controls = BeautifulSoup(rendered, "html.parser").select_one(".catalog-controls")
    assert [select["name"] for select in controls.select(".catalog-quick-controls select")] == [
        "campus",
        "period",
    ]
    assert len(controls.select('input[type="search"]')) == 1
    assert controls.select_one('details input[type="search"]')["value"] == "Ngày hội"
    assert controls.select_one('.catalog-quick-controls input[name="text"]')["value"] == "Ngày hội"
    assert controls.select_one("details .filter-actions button") is not None
    assert controls.select_one(":scope > form:not(.catalog-quick-controls)") is None

    # Controlled values
    assert 'value="Ngày hội"' in rendered
    assert 'value="2026-11-10"' in rendered
    assert 'value="2026-11-20"' in rendered

    # Checked state
    assert 'name="formats" value="offline" checked' in rendered
    assert 'name="campus_codes" value="nvc" checked' in rendered
    assert 'name="tags" value="volunteer" checked' in rendered
    assert 'name="registration_open_only" value="true" checked' in rendered
    assert 'name="include_past" value="true" checked' in rendered
    assert '<option value="all" selected>' in rendered

    # Preserves page_size, NO page hidden input so filter apply resets to page 1
    assert '<input type="hidden" name="page_size" value="30">' in rendered
    assert '<input type="hidden" name="page"' not in rendered


@pytest.mark.parametrize(
    "viewer", [{}, {"guest": False}, {"is_admin": True}, {"is_admin": True, "guest": True}]
)
def test_catalog_detail_requires_explicit_signed_in_admin(
    jinja_env: jinja2.Environment, viewer: dict[str, bool]
) -> None:
    """Missing or inconsistent viewer flags must never expose moderation actions."""
    context = build_catalog_detail_context(make_sample_detail())
    html = jinja_env.get_template("catalog/detail.html").render(**context, **viewer)
    assert "cq-activity-admin" not in html
    assert "/admin/activities/" not in html


def test_catalog_detail_template_facts_provenance_and_privacy(
    jinja_env: jinja2.Environment,
) -> None:
    template = jinja_env.get_template("catalog/detail.html")
    sentinel_created_by = uuid4()
    sentinel_confirmed_by = uuid4()
    session_id_1 = uuid4()
    session_id_2 = uuid4()

    sessions = [
        SessionDTO(
            id=session_id_1,
            label="Khai mạc",
            start_at=datetime(2026, 11, 25, 8, 30, tzinfo=UTC),
            start_has_time=True,
            end_at=datetime(2026, 11, 25, 11, 0, tzinfo=UTC),
            location_text="Hội trường B",
            campus_code="nvc",
        ),
        SessionDTO(
            id=session_id_2,
            label="Hoạt động ngoại khóa",
            start_at=datetime(2026, 11, 26, 0, 0, tzinfo=UTC),
            start_has_time=False,  # date only
            end_at=None,
            location_text="Sân trường",
            campus_code="linh_trung",
        ),
    ]

    act = make_sample_detail(
        created_by=sentinel_created_by,
        confirmed_by=sentinel_confirmed_by,
        sessions=sessions,
        start_has_time=True,
        year_inferred=True,
        registration_url="https://hcmus.edu.vn/dangky",
        source_urls=[
            "https://hcmus.edu.vn/news/1",
            "https://hcmus.edu.vn/news/1",  # duplicate preserved
            "javascript:bad_exploit()",
        ],
    )
    ctx = build_catalog_detail_context(act)
    rendered = template.render(**ctx)

    # 1. Main facts rendered
    assert act.title in rendered
    assert "Đã công bố" not in rendered  # Published is the default.
    assert "Từ thông báo" in rendered
    assert "Phòng Khoa học Công nghệ" in rendered
    assert "Kết hợp trực tiếp và trực tuyến" in rendered
    assert rendered.count("Hội trường I và trực tuyến qua MS Teams") == 1
    assert "Cơ sở Nguyễn Văn Cừ" in rendered
    assert "Microsoft Teams" in rendered
    assert "(năm suy đoán)" in rendered

    # 2. Privacy: sentinel created_by, confirmed_by, and session IDs ABSENT from HTML
    assert str(sentinel_created_by) not in rendered
    assert str(sentinel_confirmed_by) not in rendered
    assert str(session_id_1) not in rendered
    assert str(session_id_2) not in rendered

    # One source label per group, with all populated fields attributable.
    assert rendered.count("Người dùng xác nhận") == 1
    assert rendered.count("AI trích xuất") == 1
    assert len(BeautifulSoup(rendered, "html.parser").select("details.cq-provenance dt")) == 2
    assert "Tên hoạt động · Đơn vị tổ chức · Bắt đầu · Lịch từng buổi" in rendered
    assert "Mô tả · Hình thức · Địa điểm · Kết thúc" in rendered

    # 4. Sessions rendered in order with time, location, campus
    assert "Khai mạc" in rendered
    assert "25/11/2026 · 15:30–18:00" in rendered
    assert "Hội trường B" in rendered
    assert "Hoạt động ngoại khóa" in rendered
    assert "26/11/2026" in rendered
    assert "Sân trường" in rendered

    # 5. External links: safe registration link with attributes
    assert 'href="https://hcmus.edu.vn/dangky"' in rendered
    assert 'target="_blank" rel="noopener noreferrer nofollow"' in rendered

    # 6. Source URLs: one link per source, unsafe rendered as text, NOT active href
    assert 'href="https://hcmus.edu.vn/news/1"' in rendered
    assert rendered.count('href="https://hcmus.edu.vn/news/1"') == 1
    assert "javascript:bad_exploit()" in rendered
    assert 'href="javascript:' not in rendered
    assert '<span class="unsafe-url-text">javascript:bad_exploit()</span>' in rendered


def test_catalog_detail_template_all_six_htmx_partial_slots(
    jinja_env: jinja2.Environment,
) -> None:
    template = jinja_env.get_template("catalog/detail.html")
    act_id = uuid4()
    act = make_sample_detail(activity_id=act_id)
    ctx = build_catalog_detail_context(act)
    rendered = template.render(**ctx)

    expected_slots = [
        ("partial-slot-drl-panel", f"/partials/drl-panel/{act_id}"),
        ("partial-slot-for-me", f"/partials/for-me/{act_id}"),
        ("partial-slot-track-button", f"/partials/track-button/{act_id}"),
        ("partial-slot-conflict", f"/partials/conflict/{act_id}"),
        ("partial-slot-feedback", f"/partials/feedback/{act_id}"),
        ("partial-slot-revisions", f"/partials/revisions/{act_id}"),
    ]

    for slot_id, path in expected_slots:
        assert f'id="{slot_id}"' in rendered
        assert f'hx-get="{path}"' in rendered
        assert 'hx-trigger="load"' in rendered
        assert 'hx-swap="innerHTML"' in rendered
        assert f'hx-target="#{slot_id}"' in rendered
        assert 'aria-live="polite"' in rendered
        # Same-scope retry button targeting the same slot
        assert (
            f'<button type="button" class="secondary outline retry-button" hx-get="{path}" hx-target="#{slot_id}" hx-swap="innerHTML">'
            in rendered
            or (f'hx-target="#{slot_id}"' in rendered and "Thử lại" in rendered)
        )


def test_catalog_detail_template_unknown_values_no_fake_all_eligible(
    jinja_env: jinja2.Environment,
) -> None:
    template = jinja_env.get_template("catalog/detail.html")
    act = make_sample_detail(
        open_to_all=None,  # unknown eligibility
        registration_url=None,
        sessions=[],
    )
    # Clear field sources to verify missing provenance does NOT guess AI
    object.__setattr__(act, "field_sources", {})
    ctx = build_catalog_detail_context(act)
    rendered = template.render(**ctx)

    # Unknown eligibility: must not fake all-eligible
    assert "Mở cho toàn bộ sinh viên" not in rendered
    assert "Toàn bộ sinh viên" not in rendered
    assert "Khoa CNTT, KTSX" in rendered
    assert "AI trích xuất" not in rendered

    # Missing provenance must never be attributed to an AI or a user.
    sources = BeautifulSoup(rendered, "html.parser").select_one(".cq-provenance")
    assert sources.get_text(strip=True) == "Chưa rõ nguồn"


def test_security_templates_autoescape_and_no_pipe_safe() -> None:
    list_path = TEMPLATES_DIR / "catalog" / "list.html"
    detail_path = TEMPLATES_DIR / "catalog" / "detail.html"

    list_content = list_path.read_text(encoding="utf-8")
    detail_content = detail_path.read_text(encoding="utf-8")

    # Strict rule: no |safe filter in either template
    assert "|safe" not in list_content
    assert "| safe" not in list_content
    assert "|safe" not in detail_content
    assert "| safe" not in detail_content

    # Extends base.html contract
    assert '{% extends "base.html" %}' in list_content
    assert '{% extends "base.html" %}' in detail_content
    assert "{% block title %}" in list_content
    assert "{% block content %}" in list_content
    assert "{% block title %}" in detail_content
    assert "{% block content %}" in detail_content


def test_catalog_detail_xss_escaping(jinja_env: jinja2.Environment) -> None:
    template = jinja_env.get_template("catalog/detail.html")
    xss_payload = '<script>alert("XSS")</script>'
    act = make_sample_detail(
        title=f"Tiêu đề {xss_payload}",
        registration_url=f"https://example.com/?q={xss_payload}",
    )
    ctx = build_catalog_detail_context(act)
    rendered = template.render(**ctx)

    assert "<script>alert" not in rendered
    assert "&lt;script&gt;alert" in rendered


def test_catalog_detail_date_only_and_absent_start_with_timed_end(
    jinja_env: jinja2.Environment,
) -> None:
    template = jinja_env.get_template("catalog/detail.html")

    # Activity with date-only start (start_has_time=False) and timed end_at
    # In VN time: 10:30 UTC is 17:30 VN
    sessions = [
        SessionDTO(
            id=uuid4(),
            label="Buổi sáng - ngày",
            start_at=datetime(2026, 11, 20, 0, 0, tzinfo=UTC),
            start_has_time=False,
            end_at=datetime(2026, 11, 20, 10, 30, tzinfo=UTC),
            location_text="Sân cờ",
            campus_code="nvc",
        ),
        SessionDTO(
            id=uuid4(),
            label="Buổi chiều - chưa rõ bắt đầu",
            start_at=None,
            start_has_time=False,
            end_at=datetime(2026, 11, 21, 9, 0, tzinfo=UTC),  # VN 16:00
            location_text="Hội trường A",
            campus_code="linh_trung",
        ),
        SessionDTO(
            id=uuid4(),
            label="Buổi bổ sung - chưa rõ thời gian",
            start_at=None,
            start_has_time=False,
            end_at=None,
            location_text=None,
            campus_code=None,
        ),
    ]

    act = make_sample_detail(
        sessions=sessions,
        start_has_time=False,
    )
    object.__setattr__(act, "start_at", datetime(2026, 11, 20, 0, 0, tzinfo=UTC))
    object.__setattr__(act, "end_at", datetime(2026, 11, 20, 10, 30, tzinfo=UTC))

    ctx = build_catalog_detail_context(act)
    rendered = template.render(**ctx)

    # Activity level: start is date-only (20/11/2026), end is timed (20/11/2026 17:30)
    assert "20/11/2026" in rendered
    assert "Kết thúc 17:30" in rendered

    # Session level:
    # Session 1: date-only start + timed end does not truncate end time
    assert "20/11/2026 · Kết thúc 17:30" in rendered
    assert "20/11/2026 – 20/11/2026" not in rendered
    # Session 2: absent start + timed end renders "Chưa rõ – <end_at>"
    assert "Chưa rõ – 21/11/2026 16:00" in rendered
    # Session 3: both absent renders "Chưa rõ"
    assert "Buổi bổ sung - chưa rõ thời gian" in rendered

    # Activity with absent start and timed end
    object.__setattr__(act, "start_at", None)
    ctx_absent_start = build_catalog_detail_context(act)
    rendered_absent = template.render(**ctx_absent_start)
    assert "20/11/2026 17:30" in rendered_absent


def test_catalog_detail_format_vs_location_provenance_and_platform(
    jinja_env: jinja2.Environment,
) -> None:
    template = jinja_env.get_template("catalog/detail.html")

    act = make_sample_detail(
        field_sources={
            ActivityField.FORMAT: ValueSource.AI,
            ActivityField.LOCATION: ValueSource.USER,
        },
    )
    object.__setattr__(act, "format", ActivityFormat.HYBRID)
    object.__setattr__(act, "online_platform", "Microsoft Teams Enterprise")
    object.__setattr__(act, "location_text", "Phòng họp F.101")
    object.__setattr__(act, "campus_code", "nvc")

    ctx = build_catalog_detail_context(act)
    rendered = template.render(**ctx)

    # The overview shows venue, campus and platform only once, with distinct sources.
    assert rendered.count("Microsoft Teams Enterprise") == 1
    assert rendered.count("Phòng họp F.101") == 1
    assert "Cơ sở Nguyễn Văn Cừ" in rendered
    groups = BeautifulSoup(rendered, "html.parser").select("details.cq-provenance dl > div")
    assert len(groups) == 3
    user, ai, unknown = groups
    assert user.select_one("dd span").get_text(strip=True) == "Địa điểm"
    assert user.select_one("dd small").get_text() == (
        "Người dùng đã nhập, chỉnh sửa hoặc xác nhận các thông tin sau."
    )
    assert ai.select_one("dd span").get_text(strip=True) == "Hình thức"
    assert ai.select_one("dd small").get_text() == "AI đọc các thông tin sau từ thông báo gốc."
    assert "Tên hoạt động" in unknown.select_one("dd span").get_text()
    assert "Chưa có thông tin về nguồn" in unknown.select_one("dd small").get_text()


def test_detail_single_source_is_compact(jinja_env: jinja2.Environment) -> None:
    for source, label in [
        (ValueSource.USER, "Người dùng xác nhận"),
        (ValueSource.AI, "AI trích xuất"),
    ]:
        activity = make_sample_detail(field_sources={key: source for key in ActivityField})
        html = jinja_env.get_template("catalog/detail.html").render(
            **build_catalog_detail_context(activity)
        )
        assert html.count(label) == 1
        assert 'class="cq-extra-facts cq-provenance"' not in html
        sources = BeautifulSoup(html, "html.parser").select_one(".cq-provenance")
        assert sources.get_text(" ", strip=True).removesuffix(" ✓") == label
        assert not sources.select("dl, summary")


@pytest.mark.parametrize("source", [ValueSource.USER, ValueSource.AI])
def test_partial_source_stays_compact_without_claiming_all_fields(
    jinja_env: jinja2.Environment, source: ValueSource
) -> None:
    activity = make_sample_detail(field_sources={ActivityField.TITLE: source})
    html = jinja_env.get_template("catalog/detail.html").render(
        **build_catalog_detail_context(activity)
    )
    panel = BeautifulSoup(html, "html.parser").select_one(".cq-provenance")
    assert panel.select_one(f".field-source-{source.value}")
    assert "Một số mục chưa rõ nguồn" in panel.get_text()
    assert not panel.select("dl, summary")


def test_catalog_detail_explicit_drl_roles_and_missing_category(
    jinja_env: jinja2.Environment,
) -> None:
    template = jinja_env.get_template("catalog/detail.html")

    claims = [
        ExplicitDRLClaim(
            category_text=None,  # missing category text
            points_text="+5 ĐRL",
            points_min=5.0,
            points_max=5.0,
            applies_to_role=ParticipantRole.PARTICIPANT,
            combination_hint=None,
            excerpt="Minh chứng 1",
        ),
        ExplicitDRLClaim(
            category_text="Tiêu chí 2: Đạo đức",
            points_text="",
            points_min=4.0,
            points_max=4.0,
            applies_to_role=ParticipantRole.VOLUNTEER,
            combination_hint=None,
            excerpt="Minh chứng 2",
        ),
        ExplicitDRLClaim(
            category_text="Tiêu chí 3: Tình nguyện",
            points_text="",
            points_min=2.0,
            points_max=5.0,
            applies_to_role=ParticipantRole.ORGANIZER,
            combination_hint=None,
            excerpt="Minh chứng 3",
        ),
        ExplicitDRLClaim(
            category_text="Tiêu chí 4: Thể thao",
            points_text="+10 ĐRL",
            points_min=10.0,
            points_max=10.0,
            applies_to_role=ParticipantRole.COMPETITOR,
            combination_hint=None,
            excerpt="Minh chứng 4",
        ),
        ExplicitDRLClaim(
            category_text="Tiêu chí 5: Khác",
            points_text="+1 ĐRL",
            points_min=1.0,
            points_max=1.0,
            applies_to_role=ParticipantRole.OTHER,
            combination_hint=None,
            excerpt="Minh chứng 5",
        ),
        ExplicitDRLClaim(
            category_text="",  # empty category text
            points_text="",  # missing points entirely
            points_min=None,
            points_max=None,
            applies_to_role=ParticipantRole.VOLUNTEER,
            combination_hint=None,
            excerpt="Minh chứng 6",
        ),
    ]

    act = make_sample_detail()
    object.__setattr__(act, "explicit_drl", claims)

    ctx = build_catalog_detail_context(act)
    rendered = template.render(**ctx)

    # Missing category must render readable unknown label, NEVER literal 'None'
    assert "None" not in rendered
    assert "Chưa rõ tiêu chí" in rendered

    # Role labels in Vietnamese for all ParticipantRole enum and string values
    assert "(Áp dụng: Người tham gia)" in rendered
    assert "(Áp dụng: Tình nguyện viên)" in rendered
    assert "(Áp dụng: Ban tổ chức)" in rendered
    assert "(Áp dụng: Thí sinh)" in rendered
    assert "(Áp dụng: Khác)" in rendered

    # Missing points rendered as "Chưa rõ điểm", not None
    assert "Chưa rõ điểm" in rendered


def test_catalog_detail_empty_sessions_state(
    jinja_env: jinja2.Environment,
) -> None:
    template = jinja_env.get_template("catalog/detail.html")

    act = make_sample_detail(sessions=[])
    ctx = build_catalog_detail_context(act)
    rendered = template.render(**ctx)

    # Omit empty session details without asserting there are no sessions.
    assert "Lịch từng buổi" not in rendered
    assert "Hoạt động không chia buổi riêng lẻ" not in rendered


@pytest.mark.parametrize(
    "status",
    [ActivityStatus.PENDING_REVIEW, ActivityStatus.PENDING_CONFIRMATION],
)
def test_catalog_detail_pending_skips_revisions_htmx_fetch(
    jinja_env: jinja2.Environment,
    status: ActivityStatus,
) -> None:
    template = jinja_env.get_template("catalog/detail.html")
    act_id = uuid4()
    act = make_sample_detail(activity_id=act_id, status=status)
    ctx = build_catalog_detail_context(act)
    rendered = template.render(**ctx)

    assert 'id="partial-slot-revisions"' in rendered
    assert f'hx-get="/partials/revisions/{act_id}"' not in rendered
    assert "Lịch sử chỉ hiển thị sau khi hoạt động được công bố." in rendered
