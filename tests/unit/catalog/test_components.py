"""Unit tests for M6-owned Jinja template components (M6-011).

Tests:
- `activity_card.html`: macro `activity_card(activity, extras=None)`
- `field_source_label.html`: macro `field_source(source)`

Strict Rules & Coverage:
- Uses real Jinja2 Environment with FileSystemLoader, autoescape=True, StrictUndefined.
- Uses actual contract DTOs: ActivitySummaryDTO, ActivityDTO, ActivityCardExtras, UsefulGain, ConflictResult.
- Minimal deterministic M1 filter doubles (vn_datetime, vn_date, campus_label, tag_label) with spies.
- Strict XSS escaping across all untrusted fields (title, summary, organizer, reasons, warnings, conflict message).
- Exact Vietnamese conventions from Frontend_and_User_Interface.md §5:
  - "AI trích xuất" for AI
  - "Người dùng xác nhận" + checkmark for User
  - "Chưa rõ" for None/unrecognized source
  - "Từ thông báo" + checkmark for explicit basis
  - "Ước tính" + tooltip for estimated basis
  - "Chưa rõ" for unknown basis
  - Text-conveyed statuses ("Đã công bố", "Đã hủy", "Bản nháp", "Chờ xác nhận", "Đã từ chối")
- Extras formatting: precision zero UsefulGain vs None, conflict message without session UUID leak.
- Template files static security checks (no |safe, no inline scripts, no remote assets).
- HTML syntax validation using standard library html.parser.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from app.contracts.activity import ActivityDTO, ActivitySummaryDTO, EligibilityConstraints
from app.contracts.drl import UsefulGain
from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    ConflictStatus,
    OverallBasis,
    ValueSource,
)
from app.contracts.profile import ConflictResult
from app.contracts.recommendation import ActivityCardExtras

TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "app" / "web" / "templates"


# --- Minimal Deterministic M1 Filter Doubles & Spies ----------------------------------------


class FilterCallSpy:
    """Spy recording calls to filter doubles for assertion."""

    def __init__(self) -> None:
        self.vn_datetime_calls: list[Any] = []
        self.vn_date_calls: list[Any] = []
        self.campus_label_calls: list[Any] = []
        self.tag_label_calls: list[Any] = []

    def vn_datetime(self, dt: Any) -> str:
        self.vn_datetime_calls.append(dt)
        if isinstance(dt, datetime):
            return dt.strftime("%d/%m/%Y %H:%M")
        return str(dt)

    def vn_date(self, dt: Any) -> str:
        self.vn_date_calls.append(dt)
        if isinstance(dt, datetime):
            return dt.strftime("%d/%m/%Y")
        return str(dt)

    def campus_label(self, code: Any) -> str:
        self.campus_label_calls.append(code)
        return f"Cơ sở {code}"

    def tag_label(self, tag: Any) -> str:
        self.tag_label_calls.append(tag)
        val = tag.value if hasattr(tag, "value") else str(tag)
        return f"#{val}"


def make_env_with_spy() -> tuple[Environment, FilterCallSpy]:
    """Create a fresh Jinja2 environment with filter spies."""
    assert TEMPLATES_DIR.is_dir(), f"Templates directory not found: {TEMPLATES_DIR}"
    loader = FileSystemLoader(TEMPLATES_DIR)
    env = Environment(
        loader=loader,
        autoescape=True,
        undefined=StrictUndefined,
    )
    spy = FilterCallSpy()
    env.filters["vn_datetime"] = spy.vn_datetime
    env.filters["vn_date"] = spy.vn_date
    env.filters["campus_label"] = spy.campus_label
    env.filters["tag_label"] = spy.tag_label
    return env, spy


@pytest.fixture
def jinja_env_and_spy() -> tuple[Environment, FilterCallSpy]:
    """Create a real Jinja2 environment loading actual template files with filter spies."""
    return make_env_with_spy()


def _render_activity_card(
    env: Environment,
    activity: ActivitySummaryDTO,
    extras: ActivityCardExtras | None = None,
) -> str:
    """Helper rendering activity_card macro."""
    tmpl = env.from_string(
        '{% import "components/activity_card.html" as c %}{{ c.activity_card(act, extras) }}'
    )
    return tmpl.render(act=activity, extras=extras)


def _render_field_source(env: Environment, source: Any) -> str:
    """Helper rendering field_source macro."""
    tmpl = env.from_string(
        '{% import "components/field_source_label.html" as f %}{{ f.field_source(src) }}'
    )
    return tmpl.render(src=source)


class _DOMValidator(HTMLParser):
    """Simple parser validating HTML structure and balanced tags."""

    def __init__(self) -> None:
        super().__init__()
        self.tag_stack: list[str] = []
        self.void_tags = frozenset(
            {
                "area",
                "base",
                "br",
                "col",
                "embed",
                "hr",
                "img",
                "input",
                "link",
                "meta",
                "param",
                "source",
                "track",
                "wbr",
            }
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() not in self.void_tags:
            self.tag_stack.append(tag.lower())

    def handle_endtag(self, tag: str) -> None:
        if (
            tag.lower() not in self.void_tags
            and self.tag_stack
            and self.tag_stack[-1] == tag.lower()
        ):
            self.tag_stack.pop()


def _assert_valid_html_structure(html: str) -> None:
    """Assert rendered fragment is parseable and has balanced tags."""
    parser = _DOMValidator()
    parser.feed(html)
    assert len(parser.tag_stack) == 0, f"Unbalanced tags in rendered HTML: {parser.tag_stack}"


# --- Field Source Label Component Tests -----------------------------------------------------


def test_field_source_ai(jinja_env_and_spy: tuple[Environment, FilterCallSpy]) -> None:
    """field_source with AI value renders 'AI trích xuất'."""
    env, _ = jinja_env_and_spy
    out_enum = _render_field_source(env, ValueSource.AI)
    assert "AI trích xuất" in out_enum
    assert "field-source-ai" in out_enum

    out_str = _render_field_source(env, "ai")
    assert "AI trích xuất" in out_str


def test_field_source_user(jinja_env_and_spy: tuple[Environment, FilterCallSpy]) -> None:
    """field_source with User value renders 'Người dùng xác nhận' and checkmark icon."""
    env, _ = jinja_env_and_spy
    out_enum = _render_field_source(env, ValueSource.USER)
    assert "Người dùng xác nhận" in out_enum
    assert "✓" in out_enum
    assert "field-source-user" in out_enum

    out_str = _render_field_source(env, "user")
    assert "Người dùng xác nhận" in out_str
    assert "✓" in out_str


def test_field_source_none_and_unrecognized(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """None, blank, or unrecognized source strictly renders 'Chưa rõ'; never guesses AI or user."""
    env, _ = jinja_env_and_spy
    for bad in (None, "", "unknown", "other", "self_reported", 123):
        out = _render_field_source(env, bad)
        assert "Chưa rõ" in out
        assert "AI trích xuất" not in out
        assert "Người dùng xác nhận" not in out


def test_field_source_xss_safety(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """Malicious string in field_source is safe and does not execute."""
    env, _ = jinja_env_and_spy
    malicious = '<script>alert("xss")</script>'
    out = _render_field_source(env, malicious)
    assert "<script>" not in out
    assert "Chưa rõ" in out


# --- Activity Card Basic Rendering & Link Tests ---------------------------------------------


def _make_sample_activity(**overrides: Any) -> ActivitySummaryDTO:
    """Create a valid sample ActivitySummaryDTO for testing."""
    defaults: dict[str, Any] = {
        "id": uuid.UUID("11111111-2222-3333-4444-555555555555"),
        "title": "Ngày hội Hiến máu Tình nguyện 2026",
        "summary": "Chương trình hiến máu nhân đạo đợt 1 năm học 2026-2027.",
        "organizer": "Đoàn Thanh niên - Hội Sinh viên",
        "format": ActivityFormat.OFFLINE,
        "campus_code": "NVC",
        "start_at": datetime(2026, 11, 25, 7, 30, tzinfo=UTC),
        "start_has_time": True,
        "end_at": datetime(2026, 11, 25, 11, 30, tzinfo=UTC),
        "registration_deadline": datetime(2026, 11, 24, 17, 0, tzinfo=UTC),
        "tags": [ActivityTag.COMMUNITY_SERVICE],
        "status": ActivityStatus.PUBLISHED,
        "overall_basis": OverallBasis.EXPLICIT,
    }
    defaults.update(overrides)
    return ActivitySummaryDTO(**defaults)


def test_activity_card_semantic_structure_and_heading_link(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """Activity card renders semantic article, data-activity-id, and heading link."""
    env, _ = jinja_env_and_spy
    act = _make_sample_activity()
    html = _render_activity_card(env, act)

    _assert_valid_html_structure(html)
    assert '<article class="activity-card"' in html
    assert 'data-activity-id="11111111-2222-3333-4444-555555555555"' in html
    assert '<a href="/activities/11111111-2222-3333-4444-555555555555">' in html
    assert "Ngày hội Hiến máu Tình nguyện 2026" in html
    assert "Chương trình hiến máu nhân đạo" in html
    assert "Đoàn Thanh niên - Hội Sinh viên" in html


def test_activity_card_no_extras_by_default(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """When extras is None, extras container is completely omitted."""
    env, _ = jinja_env_and_spy
    act = _make_sample_activity()
    html = _render_activity_card(env, act, extras=None)

    assert "activity-card-extras" not in html


# --- Date Formatting & Filter Spy Tests -----------------------------------------------------


def test_date_filters_time_known_vs_date_only_vs_unknown() -> None:
    """Verifies that datetime uses vn_datetime, date-only uses vn_date, and missing date makes no filter call."""
    # 1. Start has time (datetime)
    env1, spy1 = make_env_with_spy()
    act_time = _make_sample_activity(
        start_at=datetime(2026, 11, 25, 7, 30, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 11, 25, 11, 30, tzinfo=UTC),
        registration_deadline=None,
    )
    html_time = _render_activity_card(env1, act_time)
    assert "25/11/2026 07:30" in html_time
    assert len(spy1.vn_datetime_calls) >= 2  # start and end
    assert len(spy1.vn_date_calls) == 0

    # 2. Date only (start_has_time=False)
    env2, spy2 = make_env_with_spy()
    act_date = _make_sample_activity(
        start_at=datetime(2026, 11, 25, 0, 0, tzinfo=UTC),
        start_has_time=False,
        end_at=None,
        registration_deadline=None,
    )
    html_date = _render_activity_card(env2, act_date)
    assert "25/11/2026" in html_date
    assert len(spy2.vn_date_calls) == 1
    assert len(spy2.vn_datetime_calls) == 0

    # 3. Missing date (start_at=None)
    env3, spy3 = make_env_with_spy()
    act_none = _make_sample_activity(
        start_at=None,
        start_has_time=False,
        end_at=None,
        registration_deadline=None,
    )
    html_none = _render_activity_card(env3, act_none)
    assert "Chưa rõ" in html_none
    assert len(spy3.vn_date_calls) == 0
    assert len(spy3.vn_datetime_calls) == 0


# --- Status Variants & Accessible Text Tests ------------------------------------------------


def test_activity_status_conveyed_in_text(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """Status is always rendered as explicit text (never color alone)."""
    env, _ = jinja_env_and_spy

    status_expectations = {
        ActivityStatus.PUBLISHED: "Đã công bố",
        ActivityStatus.CANCELLED: "Đã hủy",
        ActivityStatus.DRAFT: "Bản nháp",
        ActivityStatus.PENDING_CONFIRMATION: "Chờ xác nhận",
        ActivityStatus.REJECTED: "Đã từ chối",
    }

    for st, expected_text in status_expectations.items():
        act = _make_sample_activity(status=st)
        html = _render_activity_card(env, act)
        assert expected_text in html


# --- Overall Basis Conventions Tests --------------------------------------------------------


def test_overall_basis_conventions_and_tooltips(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """overall_basis renders exact Frontend §5 labels and tooltip."""
    env, _ = jinja_env_and_spy

    # 1. Explicit
    act_exp = _make_sample_activity(overall_basis=OverallBasis.EXPLICIT)
    html_exp = _render_activity_card(env, act_exp)
    assert "Từ thông báo" in html_exp
    assert "✓" in html_exp

    # 2. Estimated with tooltip
    act_est = _make_sample_activity(overall_basis=OverallBasis.ESTIMATED)
    html_est = _render_activity_card(env, act_est)
    assert "Ước tính" in html_est
    assert 'title="Chưa được xác nhận chính thức"' in html_est

    # 3. Mixed (shows both explicit label/checkmark and estimated label with tooltip)
    act_mix = _make_sample_activity(overall_basis=OverallBasis.MIXED)
    html_mix = _render_activity_card(env, act_mix)
    assert "Từ thông báo" in html_mix
    assert "✓" in html_mix
    assert "Ước tính" in html_mix
    assert 'title="Chưa được xác nhận chính thức"' in html_mix
    assert "badge-basis-explicit" in html_mix
    assert "badge-basis-estimated" in html_mix

    # 4. Unknown
    act_unk = _make_sample_activity(overall_basis=OverallBasis.UNKNOWN)
    html_unk = _render_activity_card(env, act_unk)
    assert "Chưa rõ" in html_unk

    # 5. None (omitted badge)
    act_none = _make_sample_activity(overall_basis=None)
    html_none = _render_activity_card(env, act_none)
    assert "badge-basis" not in html_none


def test_overall_basis_mixed_regression(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """OverallBasis.MIXED renders both 'Từ thông báo' + ✓ and 'Ước tính' with tooltip (Codex probe regression)."""
    env, _ = jinja_env_and_spy

    act_enum = _make_sample_activity(overall_basis=OverallBasis.MIXED)
    html_enum = _render_activity_card(env, act_enum)
    _assert_valid_html_structure(html_enum)

    # Codex probe assertions:
    assert "Từ thông báo" in html_enum, "mixed must contain explicit label"
    assert "Ước tính" in html_enum, "mixed must contain estimated label"
    assert "badge-basis-explicit" in html_enum and "badge-basis-estimated" in html_enum
    assert 'title="Chưa được xác nhận chính thức"' in html_enum
    assert "✓" in html_enum

    # String literal 'mixed' works identically:
    act_str = _make_sample_activity(overall_basis="mixed")  # type: ignore[arg-type]
    html_str = _render_activity_card(env, act_str)
    assert "Từ thông báo" in html_str
    assert "Ước tính" in html_str
    assert 'title="Chưa được xác nhận chính thức"' in html_str


# --- Campus & Tag Label Filters Tests -------------------------------------------------------


def test_campus_and_tag_label_delegation(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """Campus and tags are formatted through documented filters without hardcoded vocab in template."""
    env, spy = jinja_env_and_spy
    act = _make_sample_activity(
        campus_code="LINH_TRUNG",
        tags=[ActivityTag.ACADEMIC_SEMINAR, ActivityTag.VOLUNTEER],
    )
    html = _render_activity_card(env, act)

    assert "Cơ sở LINH_TRUNG" in html
    assert "#academic_seminar" in html
    assert "#volunteer" in html
    assert "LINH_TRUNG" in spy.campus_label_calls


# --- Extras Rendering (UsefulGain, Conflict, Reasons, Warnings) ------------------------------


def test_extras_useful_gain_range_and_precision_zero(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """UsefulGain renders min/max range, estimate label, uncertainty, and handles 0.0 without treating as falsy."""
    env, _ = jinja_env_and_spy
    act = _make_sample_activity()

    # 1. Range min != max
    ug1 = UsefulGain(min=2.0, max=5.0, by_category={}, full_categories=[], uncertain=True)
    extras1 = ActivityCardExtras(useful_gain=ug1)
    html1 = _render_activity_card(env, act, extras=extras1)
    assert "+2.0–5.0" in html1
    assert "+2.0–5.0 điểm" in html1
    assert "(Ước tính)" in html1
    assert "Cần kiểm tra" in html1

    # 2. Single value min == max
    ug2 = UsefulGain(min=5.0, max=5.0, by_category={}, full_categories=[], uncertain=False)
    extras2 = ActivityCardExtras(useful_gain=ug2)
    html2 = _render_activity_card(env, act, extras=extras2)
    assert "+5.0" in html2
    assert "+5.0–" not in html2
    assert "Cần kiểm tra" not in html2

    # 3. Precision zero: 0.0 is not None and must render!
    ug3 = UsefulGain(min=0.0, max=0.0, by_category={}, full_categories=[], uncertain=False)
    extras3 = ActivityCardExtras(useful_gain=ug3)
    html3 = _render_activity_card(env, act, extras=extras3)
    assert "+0.0" in html3
    assert "+0.0 điểm" in html3


def test_extras_conflict_renders_message_without_uuid_leak(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """ConflictResult renders message_vi without leaking internal session UUIDs or raw source payload."""
    env, _ = jinja_env_and_spy
    act = _make_sample_activity()

    session_id_1 = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    session_id_2 = uuid.UUID("99999999-8888-7777-6666-555555555555")

    conflict = ConflictResult(
        status=ConflictStatus.CONFLICT,
        feasible_session_ids=[session_id_1],
        conflicting_session_ids=[session_id_2],
        conflicts_with=[],
        message_vi="Trùng lịch học: Cấu trúc Dữ liệu và Giải thuật",
    )
    extras = ActivityCardExtras(conflict=conflict)
    html = _render_activity_card(env, act, extras=extras)

    assert "Trùng lịch học: Cấu trúc Dữ liệu và Giải thuật" in html
    # Invariant: session UUIDs MUST NOT be leaked into DOM
    assert str(session_id_1) not in html
    assert str(session_id_2) not in html


def test_extras_reasons_and_warnings_lists(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """Reasons and warnings are rendered in separate clean list elements."""
    env, _ = jinja_env_and_spy
    act = _make_sample_activity()
    extras = ActivityCardExtras(
        reasons_vi=["Phù hợp mục tiêu ĐRL Điều 3", "Gần cơ sở đang học"],
        warnings_vi=["Thời gian đăng ký sắp hết hạn"],
    )
    html = _render_activity_card(env, act, extras=extras)

    assert "Phù hợp mục tiêu ĐRL Điều 3" in html
    assert "Gần cơ sở đang học" in html
    assert "Thời gian đăng ký sắp hết hạn" in html


# --- Full DTO Subtype Compatibility Test ----------------------------------------------------


def test_activity_card_accepts_full_activity_dto(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """activity_card macro accepts full ActivityDTO (subtype of ActivitySummaryDTO) without error."""
    env, _ = jinja_env_and_spy
    full_dto = ActivityDTO(
        id=uuid.UUID("22222222-3333-4444-5555-666666666666"),
        title="Hội thảo Khoa học Sinh viên",
        summary="Mô tả chi tiết",
        organizer="Khoa CNTT",
        format=ActivityFormat.HYBRID,
        campus_code="NVC",
        start_at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        registration_deadline=None,
        tags=[ActivityTag.ACADEMIC_SEMINAR],
        status=ActivityStatus.PUBLISHED,
        overall_basis=OverallBasis.ESTIMATED,
        # Full DTO specific fields:
        location_text="Hội trường I",
        online_platform="Google Meet",
        sessions=[],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url="https://example.org/reg",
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
        created_by=None,
        confirmed_by=None,
        confirmed_at=None,
        canonical_url="https://example.org/event",
        source_urls=["https://example.org/event"],
        created_at=datetime(2026, 11, 20, 10, 0, tzinfo=UTC),
        updated_at=datetime(2026, 11, 20, 10, 0, tzinfo=UTC),
    )

    html = _render_activity_card(env, full_dto)
    _assert_valid_html_structure(html)
    assert "Hội thảo Khoa học Sinh viên" in html
    assert "Khoa CNTT" in html
    assert "Cơ sở NVC" in html


# --- Strict Security, Autoescaping & XSS Tests ----------------------------------------------


def test_xss_protection_all_untrusted_fields(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """All untrusted strings are properly escaped; no raw script or HTML injection possible."""
    env, _ = jinja_env_and_spy

    act = _make_sample_activity(
        title='<script>alert("xss-title")</script>',
        summary='<img src=x onerror=alert("xss-summary")>',
        organizer="<b>Malicious Organizer</b>",
    )
    extras = ActivityCardExtras(
        reasons_vi=['<script>alert("xss-reason")</script>'],
        warnings_vi=['<svg onload=alert("xss-warning")>'],
        conflict=ConflictResult(
            status=ConflictStatus.CONFLICT,
            feasible_session_ids=[],
            conflicting_session_ids=[],
            conflicts_with=[],
            message_vi='"><script>alert("xss-conflict")</script>',
        ),
    )

    html = _render_activity_card(env, act, extras=extras)

    # Invariants: unescaped tags MUST NOT be present
    assert '<script>alert("xss-title")</script>' not in html
    assert "<img src=x" not in html
    assert "<b>Malicious" not in html
    assert '<script>alert("xss-reason")</script>' not in html
    assert "<svg onload" not in html
    assert '"><script>' not in html

    # Escaped entities must be present
    assert "&lt;script&gt;alert(&#34;xss-title&#34;)&lt;/script&gt;" in html
    assert "&lt;img src=x" in html
    assert "&lt;b&gt;Malicious Organizer&lt;/b&gt;" in html
    assert "&lt;script&gt;alert(&#34;xss-reason&#34;)&lt;/script&gt;" in html
    assert "&lt;svg onload=" in html


def test_input_mutation_independence(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """Rendering macro does not mutate input DTOs."""
    env, _ = jinja_env_and_spy
    act = _make_sample_activity()
    reasons = ["Lý do 1", "Lý do 2"]
    extras = ActivityCardExtras(reasons_vi=list(reasons))

    _ = _render_activity_card(env, act, extras=extras)

    assert extras.reasons_vi == reasons
    assert act.title == "Ngày hội Hiến máu Tình nguyện 2026"


def test_product_templates_static_security_guards() -> None:
    """Verify template source files contain no `|safe`, no `<script>`, and no external asset links."""
    for tmpl_name in ("activity_card.html", "field_source_label.html"):
        path = TEMPLATES_DIR / "components" / tmpl_name
        assert path.is_file(), f"Template not found: {path}"
        content = path.read_text(encoding="utf-8")

        assert "|safe" not in content, f"Forbidden '|safe' filter detected in {tmpl_name}"
        assert "<script" not in content.lower(), f"Forbidden '<script>' tag detected in {tmpl_name}"
        assert "http://" not in content, f"Remote asset URL detected in {tmpl_name}"
        assert "https://" not in content, f"Remote asset URL detected in {tmpl_name}"
        assert "onclick" not in content.lower(), f"Inline event handler detected in {tmpl_name}"
        assert "onload" not in content.lower(), f"Inline event handler detected in {tmpl_name}"
        assert "onerror" not in content.lower(), f"Inline event handler detected in {tmpl_name}"


def _render_compact(env: Environment, sources: dict[str, Any], field: str) -> tuple[str, str]:
    """Render (legend, mark of ``field``) the way pages do: one common source per page."""
    template = env.from_string(
        '{% from "components/field_source_label.html" import common_source, source_legend,'
        " source_mark %}{% set common = common_source(sources) | trim %}"
        "{{ source_legend(common) }}|{{ source_mark(sources.get(field), common) }}"
    )
    legend, mark = template.render(sources=sources, field=field).split("|")
    return legend, mark


def test_compact_provenance_marks_only_the_fields_that_differ(
    jinja_env_and_spy: tuple[Environment, FilterCallSpy],
) -> None:
    """One legend per page; only a field whose source differs from the common one is marked."""
    env, _ = jinja_env_and_spy
    mostly_ai = {"title": ValueSource.AI, "summary": ValueSource.AI, "start": ValueSource.USER}
    legend, plain = _render_compact(env, mostly_ai, "title")
    assert "AI trích xuất" in legend and plain == ""
    _, confirmed = _render_compact(env, mostly_ai, "start")
    assert "✓" in confirmed and "Người dùng xác nhận" in confirmed

    mostly_user = {"title": "user", "summary": "user", "location": "ai"}
    legend, plain = _render_compact(env, mostly_user, "title")
    assert legend.count("Người dùng xác nhận") == 1 and plain == ""
    _, extracted = _render_compact(env, mostly_user, "location")
    assert "AI trích xuất" in extracted

    _, missing = _render_compact(env, mostly_ai, "registration_url")
    assert "Chưa rõ" in missing  # a missing source is never guessed as AI
