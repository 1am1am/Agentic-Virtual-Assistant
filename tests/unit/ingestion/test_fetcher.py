"""Fetcher unit tests with respx/MockTransport: article, login wall, robots disallow, oversized, timeout, redirect SSRF (T9.2).

Owner: M9 | Layer: L5
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §9
"""

from __future__ import annotations

from datetime import date

import httpx
import respx

from app.contracts.enums import FetchStatus
from app.modules.ingestion.fetcher import fetch_url

_PUBLIC_RESOLVER = lambda host: ["203.162.4.190"]  # noqa: E731


@respx.mock
def test_fetch_url_success_extracts_article_and_date() -> None:
    url = "https://hcmus.edu.vn/thong-bao-hoi-thao-ai"
    respx.get("https://hcmus.edu.vn/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
    )
    html = """
    <html>
      <head><meta property="article:published_time" content="2026-11-15"></head>
      <body>
        <main>
          <h1>Hội thảo Trí tuệ Nhân tạo và Khoa học Dữ liệu 2026</h1>
          <p>Trường Đại học Khoa học Tự nhiên, ĐHQG-HCM trân trọng thông báo tổ chức buổi
          Hội thảo Trí tuệ Nhân tạo dành cho sinh viên các khóa vào lúc 08:00 ngày 25/11/2026
          tại Hội trường I, Cơ sở 1 (227 Nguyễn Văn Cừ). Sinh viên tham dự được cộng 5 điểm
          rèn luyện Tiêu chí 2.</p>
          <p>Link đăng ký: <a href="https://forms.gle/workshop">Tại đây</a></p>
        </main>
      </body>
    </html>
    """
    respx.get(url).mock(
        return_value=httpx.Response(
            200,
            text=html,
            headers={"Content-Type": "text/html; charset=utf-8"},
        )
    )

    result = fetch_url(url, resolver=_PUBLIC_RESOLVER)
    assert result.status == FetchStatus.OK
    assert result.error_code is None
    assert result.error_vi is None
    assert result.final_url == url
    assert result.published_date == date(2026, 11, 15)
    assert result.text is not None
    assert "Hội thảo Trí tuệ Nhân tạo" in result.text
    assert "Tại đây (https://forms.gle/workshop)" in result.text


def test_fetch_url_unsupported_domain_returns_error_dto() -> None:
    result = fetch_url("https://www.facebook.com/VNUHCM.US/posts/123456", resolver=_PUBLIC_RESOLVER)
    assert result.status == FetchStatus.UNSUPPORTED
    assert result.error_code == "UNSUPPORTED_SOURCE"
    assert result.error_vi is not None
    assert "không hỗ trợ đọc tự động" in result.error_vi


@respx.mock
def test_fetch_url_robots_disallow_blocks_fetch() -> None:
    url = "https://hcmus.edu.vn/private-area/notice"
    respx.get("https://hcmus.edu.vn/robots.txt").mock(
        return_value=httpx.Response(
            200,
            text="User-agent: *\nDisallow: /private-area/\n",
            headers={"Content-Type": "text/plain"},
        )
    )
    result = fetch_url(url, resolver=_PUBLIC_RESOLVER)
    assert result.status == FetchStatus.BLOCKED
    assert result.error_code == "BLOCKED_URL"
    assert result.error_vi is not None
    assert "robots.txt" in result.error_vi


@respx.mock
def test_fetch_url_redirect_to_private_ip_is_blocked_by_ssrf_guard() -> None:
    url = "https://hcmus.edu.vn/go-internal"
    respx.get("https://hcmus.edu.vn/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(url).mock(
        return_value=httpx.Response(
            302,
            headers={"Location": "http://127.0.0.1/admin"},
        )
    )
    result = fetch_url(url, resolver=_PUBLIC_RESOLVER)
    assert result.status == FetchStatus.BLOCKED
    assert result.error_code == "BLOCKED_URL"


@respx.mock
def test_fetch_url_redirect_to_login_wall_fails_cleanly() -> None:
    url = "https://hcmus.edu.vn/student-portal/notice"
    respx.get("https://hcmus.edu.vn/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(url).mock(
        return_value=httpx.Response(
            302,
            headers={"Location": "https://hcmus.edu.vn/auth/login?next=/student-portal/notice"},
        )
    )
    result = fetch_url(url, resolver=_PUBLIC_RESOLVER)
    assert result.status == FetchStatus.FAILED
    assert result.error_code == "FETCH_FAILED"
    assert result.error_vi == "Trang yêu cầu đăng nhập hoặc không có nội dung đọc được"


@respx.mock
def test_fetch_url_oversized_response_rejected() -> None:
    url = "https://hcmus.edu.vn/huge-page"
    respx.get("https://hcmus.edu.vn/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(url).mock(
        return_value=httpx.Response(
            200,
            text="A" * 100,
            headers={
                "Content-Type": "text/html",
                "Content-Length": str(5 * 1024 * 1024),
            },
        )
    )
    result = fetch_url(url, resolver=_PUBLIC_RESOLVER)
    assert result.status == FetchStatus.FAILED
    assert result.error_code == "FETCH_FAILED"
    assert result.error_vi is not None
    assert "2 MB" in result.error_vi


@respx.mock
def test_fetch_url_timeout_handled() -> None:
    url = "https://hcmus.edu.vn/slow-page"
    respx.get("https://hcmus.edu.vn/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(url).mock(side_effect=httpx.ReadTimeout("Timed out"))

    result = fetch_url(url, resolver=_PUBLIC_RESOLVER)
    assert result.status == FetchStatus.FAILED
    assert result.error_code == "FETCH_FAILED"
    assert result.error_vi is not None
    assert "Quá thời gian" in result.error_vi


@respx.mock
def test_a_wordpress_url_with_a_trailing_slash_does_not_loop_on_redirects() -> None:
    """Regression (found while testing ING-03): the canonical form drops the trailing "/", and
    WordPress (hcmus.edu.vn, doantn) answers the slash-less URL with a 301 back to the slash. The
    fetcher must request the URL as given and report the canonical form."""
    slash = "https://hcmus.edu.vn/thong-bao-to-chuc-hoi-thao-ai/"
    respx.get("https://hcmus.edu.vn/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://hcmus.edu.vn/thong-bao-to-chuc-hoi-thao-ai").mock(
        return_value=httpx.Response(301, headers={"Location": slash})
    )
    article = (
        "<html><body><main><h1>Hội thảo AI</h1><p>"
        + "Trường tổ chức hội thảo Trí tuệ nhân tạo cho sinh viên vào ngày 25/11/2026. " * 3
        + "</p></main></body></html>"
    )
    respx.get(slash).mock(
        return_value=httpx.Response(
            200, text=article, headers={"Content-Type": "text/html; charset=utf-8"}
        )
    )

    for given in (slash, slash.rstrip("/")):
        result = fetch_url(given, resolver=_PUBLIC_RESOLVER)
        assert result.status == FetchStatus.OK, (given, result.error_vi)
        assert result.final_url == "https://hcmus.edu.vn/thong-bao-to-chuc-hoi-thao-ai"
