"""Shared macros: badge.html, pagination.html, empty_state.html, form_errors.html. No database needed.

Owner: M1 | Layer: test | Task: T1.7 chunk C
Rendered with the real shared Jinja environment (filters registered), through a one-line wrapper template,
and parsed back with BeautifulSoup. The flash macro has its tests in test_base_templates.py.
"""

import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup
from jinja2 import ChoiceLoader, DictLoader, Environment

from app.contracts.common import Page
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    ConfidenceLevel,
    DRLBasis,
    OverallBasis,
    ScoreSource,
)
from app.core.templating import TEMPLATES_DIR, templates
from app.web.filters import field_label, register_filters

XSS = "<script>alert(1)</script>"


@pytest.fixture(autouse=True)
def _filters_registered() -> None:
    register_filters(templates.env)


def render_macro(template: str, macro: str, *args: object, **kwargs: object) -> str:
    """Render ``macro`` of ``components/<template>.html`` with the given Python arguments."""
    source = (
        f'{{% from "components/{template}.html" import {macro} %}}'
        f"{{{{ {macro}(*args, **kwargs) }}}}"
    )
    loader = ChoiceLoader([DictLoader({"wrapper.html": source}), templates.env.loader])  # type: ignore[list-item]
    env: Environment = templates.env.overlay(loader=loader)
    return env.get_template("wrapper.html").render(args=args, kwargs=kwargs)


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


# --------------------------------------------------------------------------- basis_badge


@pytest.mark.parametrize(
    ("value", "css", "label"),
    [
        (DRLBasis.EXPLICIT, "badge-basis-explicit", "Từ thông báo ✓"),
        ("explicit", "badge-basis-explicit", "Từ thông báo ✓"),
        (DRLBasis.ESTIMATED, "badge-basis-estimated", "Ước tính"),
        (OverallBasis.ESTIMATED, "badge-basis-estimated", "Ước tính"),
        (OverallBasis.MIXED, "badge-basis-mixed", "Hỗn hợp"),
        (DRLBasis.UNKNOWN, "badge-basis-unknown", "Chưa rõ"),
        (OverallBasis.UNKNOWN, "badge-basis-unknown", "Chưa rõ"),
        (None, "badge-basis-unknown", "Chưa rõ"),
        ("no_such_basis", "badge-basis-unknown", "Chưa rõ"),
    ],
)
def test_basis_badge_labels_match_the_frontend_doc(value: object, css: str, label: str) -> None:
    badge = soup(render_macro("badge", "basis_badge", value)).find(class_="badge")
    assert badge["class"] == ["badge", css]
    assert badge.get_text(" ", strip=True) == label


def test_explicit_badge_has_a_decorative_check_mark() -> None:
    badge = soup(render_macro("badge", "basis_badge", "explicit")).find(class_="badge")
    mark = badge.find("span")
    assert mark.get_text() == "✓" and mark["aria-hidden"] == "true"


def test_estimated_badge_has_the_official_tooltip() -> None:
    badge = soup(render_macro("badge", "basis_badge", "estimated")).find(class_="badge")
    assert badge["title"] == "Chưa được xác nhận chính thức"


def test_every_drl_basis_and_overall_basis_member_has_its_own_label() -> None:
    for member in [*DRLBasis, *OverallBasis]:
        html = render_macro("badge", "basis_badge", member)
        if member.value != "unknown":
            assert "Chưa rõ" not in html, member


# --------------------------------------------------------------------------- status_badge


@pytest.mark.parametrize(
    ("value", "css", "label"),
    [
        (ActivityStatus.PUBLISHED, "badge-status-published", "Đã công bố"),
        (ActivityStatus.CANCELLED, "badge-status-cancelled", "Đã hủy"),
        (ActivityStatus.DRAFT, "badge-status-draft", "Bản nháp"),
        (ActivityStatus.PENDING_CONFIRMATION, "badge-status-pending", "Chờ xác nhận"),
        (ActivityStatus.REJECTED, "badge-status-rejected", "Đã từ chối"),
        (ScoreSource.OFFICIAL, "badge-source-official", "Đã xác nhận"),
        (ScoreSource.SELF_REPORTED, "badge-source-self_reported", "Tự khai"),
        (ScoreSource.SYSTEM_ESTIMATED, "badge-source-system_estimated", "Ước tính"),
        ("published", "badge-status-published", "Đã công bố"),
        (None, "badge-status-unknown", "Chưa rõ"),
    ],
)
def test_status_badge_labels(value: object, css: str, label: str) -> None:
    badge = soup(render_macro("badge", "status_badge", value)).find(class_="badge")
    assert badge["class"] == ["badge", css]
    assert badge.get_text(strip=True) == label


def test_every_activity_status_and_score_source_is_known_to_the_badge() -> None:
    for member in [*ActivityStatus, *ScoreSource]:
        assert "Chưa rõ" not in render_macro("badge", "status_badge", member), member


def test_unknown_status_never_shows_the_raw_code() -> None:
    html = render_macro("badge", "status_badge", "weird_internal_code")
    assert "weird_internal_code" not in html
    assert "Chưa rõ" in html


def test_estimated_score_source_keeps_the_tooltip() -> None:
    badge = soup(render_macro("badge", "status_badge", ScoreSource.SYSTEM_ESTIMATED)).find(
        class_="badge"
    )
    assert badge["title"] == "Chưa được xác nhận chính thức"


# --------------------------------------------------------------------------- confidence_badge


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (ConfidenceLevel.HIGH, "Độ tin cậy: Cao"),
        (ConfidenceLevel.MEDIUM, "Độ tin cậy: Trung bình"),
        (ConfidenceLevel.LOW, "Độ tin cậy: Thấp"),
        ("high", "Độ tin cậy: Cao"),
    ],
)
def test_confidence_texts(value: object, text: str) -> None:
    badge = soup(render_macro("badge", "confidence_badge", value)).find(class_="badge")
    assert badge.get_text(strip=True) == text
    assert badge["class"][1].startswith("badge-confidence-")


@pytest.mark.parametrize("value", [None, "", "very_high", XSS])
def test_confidence_renders_nothing_when_unknown(value: object) -> None:
    assert render_macro("badge", "confidence_badge", value).strip() == ""


# --------------------------------------------------------------------------- uncertain_badge


def test_uncertain_box_has_the_label_a_reason_and_an_icon() -> None:
    box = soup(
        render_macro("badge", "uncertain_badge", "Không tìm thấy năm trong thông báo.")
    ).find(class_="uncertain-box")
    assert box["role"] == "note"
    assert box.find(class_="uncertain-icon")["aria-hidden"] == "true"
    assert box.find("strong").get_text() == "Cần kiểm tra"
    assert box.find(class_="uncertain-reason").get_text() == ": Không tìm thấy năm trong thông báo."


@pytest.mark.parametrize("reason", [None, ""])
def test_uncertain_box_without_a_reason_is_just_the_label(reason: object) -> None:
    box = soup(render_macro("badge", "uncertain_badge", reason)).find(class_="uncertain-box")
    assert box.get_text(" ", strip=True).endswith("Cần kiểm tra")
    assert box.find(class_="uncertain-reason") is None


def test_uncertain_reason_is_escaped() -> None:
    html = render_macro("badge", "uncertain_badge", XSS)
    assert XSS not in html and "&lt;script&gt;" in html


@pytest.mark.parametrize("macro", ["basis_badge", "status_badge", "confidence_badge"])
def test_a_hostile_value_never_reaches_the_page(macro: str) -> None:
    html = render_macro("badge", macro, 'x" onclick="alert(1)' + XSS)
    assert "onclick" not in html and "<script>" not in html


# --------------------------------------------------------------------------- pagination


def pagination(
    total: int,
    page: int,
    size: int = 20,
    path: object = "/activities",
    params: object = None,
    **kwargs: object,
) -> str:
    return render_macro(
        "pagination",
        "pagination",
        Page[int](items=[], total=total, page=page, page_size=size),
        path,
        params,
        **kwargs,
    )


def numbers(html: str) -> list[str]:
    """The visible items of the pager, in order (page numbers and "…")."""
    items = soup(html).find("nav").find_all("li")
    out: list[str] = []
    for li in items[1:-1]:
        jump = li.find("form", class_="pagination-jump")
        if jump is not None:
            inp = jump.find("input", attrs={"type": "number"})
            out.append(inp["placeholder"] if inp else "")
        else:
            out.append(li.get_text(strip=True))
    return out


@pytest.mark.parametrize(
    ("total", "page", "size"), [(0, 1, 20), (20, 1, 20), (1, 1, 20), (50, 1, 0), (50, 1, -5)]
)
def test_nothing_is_rendered_for_one_page_or_a_bad_page_size(
    total: int, page: int, size: int
) -> None:
    assert pagination(total, page, size).strip() == ""


def test_middle_page_has_previous_next_and_a_marked_current_page() -> None:
    nav = soup(pagination(45, 2)).find("nav", class_="pagination")
    assert nav["aria-label"] == "Phân trang"
    prev = nav.find("a", rel="prev")
    nxt = nav.find("a", rel="next")
    assert prev["href"] == "/activities?page=1"
    assert prev["aria-label"] == "Trang trước"
    assert "‹" in prev.get_text()
    assert nxt["href"] == "/activities?page=3"
    assert nxt["aria-label"] == "Trang sau"
    assert "›" in nxt.get_text()
    current = nav.find(attrs={"aria-current": "page"})
    assert current.get_text(strip=True) == "2" and current.name == "span"
    assert [
        a["aria-label"] for a in nav.find_all("a", attrs={"aria-label": True}) if not a.get("rel")
    ] == [
        "Trang 1",
        "Trang 3",
    ]
    assert nav.find(class_="pagination-meta").get_text(strip=True) == "Trang 2 / 3"
    assert numbers(str(nav.parent)) == ["1", "2", "3"]


def test_first_and_last_page_disable_the_missing_direction() -> None:
    first = soup(pagination(45, 1)).find("nav")
    assert first.find("a", rel="prev") is None
    prev_disabled = first.find("span", attrs={"aria-disabled": "true"})
    assert (
        prev_disabled["aria-label"] == "Trang trước" and prev_disabled.get_text(strip=True) == "‹"
    )
    last = soup(pagination(45, 3)).find("nav")
    assert last.find("a", rel="next") is None
    next_disabled = last.find("span", attrs={"aria-disabled": "true"})
    assert next_disabled["aria-label"] == "Trang sau" and next_disabled.get_text(strip=True) == "›"


def test_the_page_count_rounds_up() -> None:
    assert numbers(pagination(41, 1)) == ["1", "2", "3"]
    assert numbers(pagination(40, 1)) == ["1", "2"]
    assert numbers(pagination(5, 1, size=2)) == ["1", "2", "3"]


def test_up_to_three_pages_show_every_number() -> None:
    assert numbers(pagination(40, 1)) == ["1", "2"]
    assert numbers(pagination(60, 2)) == ["1", "2", "3"]


def test_more_than_three_pages_show_first_empty_jump_and_last() -> None:
    assert numbers(pagination(61, 2)) == ["1", "…", "4"]
    for p in (1, 10, 20):
        html = pagination(400, p)
        assert numbers(html) == ["1", "…", "20"]
        nav = soup(html).find("nav")
        assert nav.find(class_="pagination-meta").get_text(strip=True) == f"Trang {p} / 20"
    mid = soup(pagination(400, 10)).find("nav")
    assert mid.find(class_="pagination-meta")["aria-current"] == "page"


def test_the_gap_renders_an_accessible_page_jump_form_preserving_filters() -> None:
    html = pagination(400, 10, params={"q": "ai", "tag": ["a", "b"], "page": 10, "empty": ""})
    forms = soup(html).find_all("form", class_="pagination-jump")
    assert len(forms) == 1
    form = forms[0]
    assert form["method"] == "get"
    assert form["action"] == "/activities"
    hidden = [(h["name"], h["value"]) for h in form.find_all("input", attrs={"type": "hidden"})]
    assert hidden == [("q", "ai"), ("tag", "a"), ("tag", "b")]
    page_input = form.find("input", attrs={"name": "page"})
    assert page_input["type"] == "number"
    assert page_input["min"] == "1"
    assert page_input["max"] == "20"
    assert page_input["placeholder"] == "…"
    assert page_input.get("value") is None
    assert "1 đến 20" in page_input["aria-label"]


def test_custom_page_param_fragment_and_htmx_target() -> None:
    html = pagination(
        75,
        2,
        size=15,
        path="/dashboard",
        params={"term_id": "abc", "history_page": 9},
        page_param="history_page",
        fragment="#score-history",
        hx_target="#tracker-workspace",
    )
    nav = soup(html).find("nav")
    first_link = nav.find("a", attrs={"aria-label": "Trang 1"})
    assert first_link["href"] == "/dashboard?term_id=abc&history_page=1#score-history"
    assert first_link["hx-get"] == "/dashboard?term_id=abc&history_page=1"
    assert first_link["hx-target"] == "#tracker-workspace"
    form = nav.find("form", class_="pagination-jump")
    assert form["action"] == "/dashboard#score-history"
    assert form["hx-get"] == "/dashboard"
    assert form.find("input", attrs={"type": "number"})["name"] == "history_page"
    assert [(h["name"], h["value"]) for h in form.find_all("input", attrs={"type": "hidden"})] == [
        ("term_id", "abc")
    ]


def test_an_out_of_range_page_is_clamped() -> None:
    too_big = soup(pagination(45, 99)).find("nav")
    assert too_big.find(attrs={"aria-current": "page"}).get_text() == "3"
    too_small = soup(pagination(45, 0)).find("nav")
    assert too_small.find(attrs={"aria-current": "page"}).get_text() == "1"


def test_other_query_parameters_are_kept_and_encoded() -> None:
    params = {
        "q": "học & chơi=1",
        "tag": ["a", "b c"],
        "empty": "",
        "none": None,
        "n": 5,
        "page": 9,
    }
    html = pagination(45, 2, params=params)
    for link in soup(html).find("nav").find_all("a"):
        parts = urlsplit(link["href"])
        assert parts.path == "/activities"
        query = parse_qs(parts.query, keep_blank_values=True)
        assert query["q"] == ["học & chơi=1"]
        assert query["tag"] == ["a", "b c"]
        assert query["n"] == ["5"]
        assert "empty" not in query and "none" not in query
        assert len(query["page"]) == 1 and query["page"][0] in {
            "1",
            "3",
        }  # the old page=9 was replaced


def test_hostile_parameters_cannot_break_the_attribute() -> None:
    html = pagination(45, 2, params={'q"><script>alert(1)</script>': XSS})
    assert XSS not in html
    assert "<script>" not in html
    for link in soup(html).find("nav").find_all("a"):
        assert parse_qs(urlsplit(link["href"]).query)['q"><script>alert(1)</script>'] == [XSS]


@pytest.mark.parametrize(
    "path",
    ["javascript:alert(1)", "//evil.example/x", "https://evil.example/", "activities", None, ""],
)
def test_only_an_internal_path_can_be_the_base(path: object) -> None:
    html = pagination(45, 2, path=path)
    hrefs = [a["href"] for a in soup(html).find("nav").find_all("a")]
    assert hrefs and all(h.startswith("?page=") for h in hrefs), hrefs


def test_mapping_like_page_objects_work_too() -> None:
    page = SimpleNamespace(total=45, page=2, page_size=20)
    assert numbers(render_macro("pagination", "pagination", page, "/x")) == ["1", "2", "3"]


def test_the_base_path_is_escaped() -> None:
    html = pagination(45, 2, path='/a"b')
    assert 'href="/a&#34;b?page=1"' in html


# --------------------------------------------------------------------------- empty_state


def test_empty_state_with_a_hint_and_an_action() -> None:
    box = soup(
        render_macro(
            "empty_state",
            "empty_state",
            "Chưa có hoạt động",
            "Hãy gửi thông báo.",
            "Gửi thông báo",
            "/submit",
        )
    ).find(class_="empty-state")
    assert box.find(class_="empty-state-title").get_text() == "Chưa có hoạt động"
    assert box.find(class_="empty-state-hint").get_text() == "Hãy gửi thông báo."
    button = box.find("a")
    assert (
        button["href"] == "/submit"
        and button["role"] == "button"
        and button.get_text() == "Gửi thông báo"
    )


def test_empty_state_with_only_a_title() -> None:
    box = soup(render_macro("empty_state", "empty_state", "Không có kết quả")).find(
        class_="empty-state"
    )
    assert box.get_text(strip=True) == "Không có kết quả"
    assert box.find("a") is None and box.find(class_="empty-state-hint") is None


@pytest.mark.parametrize(
    ("label", "href"),
    [
        ("Đi", None),
        (None, "/submit"),
        ("Đi", ""),
        ("Đi", "javascript:alert(1)"),
        ("Đi", "//evil.example/x"),
        ("Đi", "https://evil.example/"),
        ("Đi", "submit"),
    ],
)
def test_the_action_needs_a_label_and_an_internal_href(label: object, href: object) -> None:
    box = soup(render_macro("empty_state", "empty_state", "Trống", None, label, href)).find(
        class_="empty-state"
    )
    assert box.find("a") is None


def test_empty_state_escapes_every_text() -> None:
    html = render_macro("empty_state", "empty_state", XSS, XSS, XSS, "/ok")
    assert XSS not in html
    assert html.count("&lt;script&gt;") == 3


# --------------------------------------------------------------------------- form_errors


def items(html: str) -> list[str]:
    return [li.get_text(" ", strip=True) for li in soup(html).find_all("li")]


@pytest.mark.parametrize("details", [None, {}, []])
def test_no_message_and_no_details_renders_nothing(details: object) -> None:
    assert render_macro("form_errors", "form_errors", details).strip() == ""


def test_activity_field_keys_are_labelled_from_the_vocabulary() -> None:
    html = render_macro(
        "form_errors",
        "form_errors",
        {
            ActivityField.START.value: "Phải trước thời gian kết thúc.",
            "registration_url": "Địa chỉ không hợp lệ.",
        },
    )
    box = soup(html).find(class_="form-errors")
    assert box["role"] == "alert"
    assert box.find("strong").get_text() == "Vui lòng kiểm tra lại các thông tin sau:"
    assert items(html) == [
        f"{field_label('start')} : Phải trước thời gian kết thúc.",
        f"{field_label('registration_url')} : Địa chỉ không hợp lệ.",
    ]
    assert field_label("start") == "Thời gian bắt đầu"


def test_explicit_labels_win_and_unknown_keys_are_shown_as_they_are() -> None:
    html = render_macro(
        "form_errors",
        "form_errors",
        {"email": "Không hợp lệ.", "other": "Sai."},
        None,
        {"email": "Email"},
    )
    texts = items(html)
    assert texts[0].startswith("Email") and texts[0].endswith("Không hợp lệ.")
    assert texts[1].startswith("other") and texts[1].endswith("Sai.")


def test_a_list_of_messages_is_accepted() -> None:
    assert items(render_macro("form_errors", "form_errors", ["Một.", "Hai."])) == ["Một.", "Hai."]


def test_a_message_alone_is_the_headline() -> None:
    box = soup(render_macro("form_errors", "form_errors", None, "Không lưu được.")).find(
        class_="form-errors"
    )
    assert box.find("strong").get_text() == "Không lưu được."
    assert box.find("ul") is None


def test_message_and_details_together() -> None:
    html = render_macro(
        "form_errors", "form_errors", {"title": "Thiếu tiêu đề."}, "Không lưu được."
    )
    assert soup(html).find("strong").get_text() == "Không lưu được."
    assert len(items(html)) == 1


def test_an_empty_key_has_no_label_prefix() -> None:
    assert items(render_macro("form_errors", "form_errors", {"": "Lỗi chung."})) == ["Lỗi chung."]


def test_form_errors_escapes_message_details_keys_and_labels() -> None:
    html = render_macro("form_errors", "form_errors", {XSS: XSS, "k": "ok"}, XSS, {"k": XSS})
    assert XSS not in html
    assert html.count("&lt;script&gt;") == 4  # headline, key shown as label, its text, label of "k"


# --------------------------------------------------------------------------- source rules


def test_the_macro_files_never_use_the_safe_filter() -> None:
    for name in ("badge", "pagination", "empty_state", "form_errors"):
        raw = (TEMPLATES_DIR / "components" / f"{name}.html").read_text(encoding="utf-8")
        code = re.sub(r"\{#.*?#\}", "", raw, flags=re.S)
        assert not re.search(r"\|\s*safe\b|Markup\(", code), name
