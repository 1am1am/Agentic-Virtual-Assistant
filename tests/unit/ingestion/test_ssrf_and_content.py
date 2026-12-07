"""Unit tests for M9 SSRF guard, unsupported domains, text length limits and content extraction (T9.1, T9.2).

Owner: M9 | Layer: L5
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §9
"""

from __future__ import annotations

from datetime import date

import pytest

from app.modules.ingestion.content import (
    TextTooLongError,
    TextTooShortError,
    compute_content_hash,
    detect_published_date,
    extract_main_content,
    is_login_wall,
    load_ingestion_config,
    normalize_and_validate_text,
)
from app.modules.ingestion.ssrf import (
    BlockedUrlError,
    UnsupportedSourceError,
    canonicalize_input_url,
    is_ip_blocked,
    match_unsupported_domain,
    validate_url_for_fetch,
)


def test_ingestion_config_loads_expected_defaults() -> None:
    cfg = load_ingestion_config()
    assert cfg.limits.text_min_chars == 30
    assert cfg.limits.text_max_chars == 20000
    assert cfg.limits.fetched_min_chars == 100
    assert cfg.limits.timeout_seconds == 10
    assert cfg.limits.max_bytes == 2097152
    assert cfg.limits.max_redirects == 3
    assert "facebook.com" in cfg.unsupported_domains
    assert "zalo.me" in cfg.unsupported_domains


def test_normalize_and_validate_text_length_limits() -> None:
    with pytest.raises(TextTooShortError):
        normalize_and_validate_text("Quá ngắn")

    with pytest.raises(TextTooLongError):
        normalize_and_validate_text("A" * 20005)

    valid_text = "Thông báo tổ chức Hội thảo Khoa học Sinh viên HCMUS năm 2026 tại Hội trường I."
    normalized, digest = normalize_and_validate_text(valid_text)
    assert normalized == valid_text
    assert digest == compute_content_hash(valid_text)
    assert len(digest) == 64


@pytest.mark.parametrize(
    "ip_str",
    [
        "127.0.0.1",
        "127.0.1.1",
        "10.0.0.1",
        "10.255.255.254",
        "172.16.0.1",
        "172.31.255.1",
        "192.168.0.1",
        "192.168.1.254",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "[::1]",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
    ],
)
def test_ssrf_is_ip_blocked_blocks_private_and_special_ips(ip_str: str) -> None:
    assert is_ip_blocked(ip_str) is True


@pytest.mark.parametrize("ip_str", ["8.8.8.8", "1.1.1.1", "203.162.4.190", "2606:4700:4700::1111"])
def test_ssrf_is_ip_blocked_allows_public_ips(ip_str: str) -> None:
    assert is_ip_blocked(ip_str) is False


@pytest.mark.parametrize(
    "domain",
    [
        "facebook.com",
        "www.facebook.com",
        "m.facebook.com",
        "fb.com",
        "zalo.me",
        "chat.zalo.me",
        "messenger.com",
        "instagram.com",
        "tiktok.com",
        "discord.com",
    ],
)
def test_unsupported_domains_matched(domain: str) -> None:
    assert match_unsupported_domain(domain) is not None
    with pytest.raises(UnsupportedSourceError):
        validate_url_for_fetch(
            f"https://{domain}/posts/12345", resolver=lambda _: ["93.184.216.34"]
        )


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/admin",
        "http://10.0.0.1/internal",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/secret",
        "http://localhost/test",
        "http://intranet.local/page",
        "file:///etc/passwd",
        "ftp://hcmus.edu.vn/file.txt",
        "https://hcmus.edu.vn:8080/thong-bao",
        "http://user:pass@hcmus.edu.vn/thong-bao",
    ],
)
def test_ssrf_validate_url_blocks_forbidden_targets(bad_url: str) -> None:
    with pytest.raises(BlockedUrlError):
        validate_url_for_fetch(bad_url, resolver=lambda _: ["93.184.216.34"])


def test_ssrf_validate_url_blocks_dns_resolving_to_private_ip() -> None:
    with pytest.raises(BlockedUrlError):
        validate_url_for_fetch(
            "https://evil.example.com/notice",
            resolver=lambda _: ["93.184.216.34", "192.168.1.10"],
        )


def test_ssrf_validate_url_allows_public_hcmus_url_and_strips_fbclid() -> None:
    canonical = validate_url_for_fetch(
        "https://HCMUS.edu.vn/thong-bao/?fbclid=IwAR123&id=42",
        resolver=lambda _: ["203.162.4.190"],
    )
    assert canonical == "https://hcmus.edu.vn/thong-bao?id=42"
    assert canonicalize_input_url("https://stsv.hcmus.edu.vn/quy-che/?utm_source=fb") == (
        "https://stsv.hcmus.edu.vn/quy-che"
    )


def test_extract_main_content_and_publish_date_detection() -> None:
    html = """
    <html>
      <head>
        <meta property="article:published_time" content="2026-11-16T09:30:00+07:00" />
      </head>
      <body>
        <nav>Menu điều hướng</nav>
        <article>
          <h1>Thông báo Ngày hội Việc làm Khoa CNTT năm 2026</h1>
          <p>Khoa Công nghệ Thông tin tổ chức Ngày hội Việc làm dành cho sinh viên toàn trường
          vào ngày 28/11/2026 tại Cơ sở 1 (227 Nguyễn Văn Cừ, Quận 5). Sinh viên tham gia đầy đủ
          được ghi nhận điểm rèn luyện Mục 3.</p>
        </article>
        <footer>Bản quyền HCMUS</footer>
      </body>
    </html>
    """
    text, pub_date = extract_main_content(html, url="https://fit.hcmus.edu.vn/ngay-hoi")
    assert text is not None
    assert "Thông báo Ngày hội Việc làm Khoa CNTT năm 2026" in text
    assert "227 Nguyễn Văn Cừ" in text
    assert pub_date == date(2026, 11, 16)


def test_detect_published_date_from_vietnamese_label() -> None:
    html = "<html><body><div>Ngày đăng: 14/11/2026</div><p>Nội dung thông báo học thuật.</p></body></html>"
    assert detect_published_date(html) == date(2026, 11, 14)


def test_registration_links_keep_their_rows_and_ignore_html_base() -> None:
    html = """
    <html>
      <head><base href="https://foreign.example/"></head>
      <body><main>
        <h1>Lịch hội thảo sinh viên</h1>
        <p>Trường Đại học Khoa học Tự nhiên tổ chức hai hội thảo dành cho sinh viên
        vào hai ngày riêng biệt theo bảng thông báo. Sinh viên có thể đăng ký từng buổi.</p>
        <table>
          <tr><td>Hội thảo dữ liệu</td><td>09:00 ngày 21/11/2026</td>
            <td>Link đăng ký: <a href="reg/data?round=2">Tại đây</a></td></tr>
          <tr><td>Hội thảo an toàn</td><td>10:00 ngày 22/11/2026</td>
            <td><a href="https://forms.gle/separate">Đăng ký</a></td></tr>
        </table>
        <p><a href="https://foreign.example/materials">Đọc tài liệu</a></p>
        <p><a href="https://foreign.example/cancel">Hủy đăng ký</a></p>
        <p>Kết quả đăng ký: <a href="https://foreign.example/results">Tại đây</a></p>
      </main></body>
    </html>
    """
    text, _ = extract_main_content(html, url="https://fit.hcmus.edu.vn/activities/notice")
    assert text is not None
    first_link = "https://fit.hcmus.edu.vn/activities/reg/data?round=2"
    second_link = "https://forms.gle/separate"
    assert text.index("Hội thảo dữ liệu") < text.index(first_link)
    assert text.index(first_link) < text.index("Hội thảo an toàn") < text.index(second_link)
    assert "09:00 ngày 21/11/2026" in text
    assert "10:00 ngày 22/11/2026" in text
    assert "foreign.example" not in text


@pytest.mark.parametrize(
    "target",
    [
        "javascript:alert(1)",
        "file:///password",
        "//foreign.example/register",
        "https://user:pass@foreign.example/register",
        "http://127.0.0.1/register",
        "https://forms.gle/abc?token=private-value",
        "https://docs.google.com/forms/abc?entry.123=private-value",
    ],
)
def test_registration_targets_exclude_private_or_unsafe_hrefs(target: str) -> None:
    html = f"""
    <main>
      <h1>Thông báo ngày hội sinh viên</h1>
      <p>Trường Đại học Khoa học Tự nhiên công bố lịch tham gia ngày hội sinh viên.
      Chương trình sẽ tổ chức tại Hội trường lớn của cơ sở Nguyễn Văn Cừ.</p>
      <a href="{target}">Đăng ký</a>
      <a href="https://forms.gle/good">Đăng ký trực tuyến</a>
      <aside><a href="https://foreign.example/sidebar">Đăng ký</a></aside>
      <a hidden href="https://foreign.example/hidden">Đăng ký</a>
    </main>
    """
    text, _ = extract_main_content(html, url="https://hcmus.edu.vn/notice")
    assert text is not None
    assert "https://forms.gle/good" in text
    assert target not in text
    assert "foreign.example" not in text


def test_login_wall_detection() -> None:
    login_html = """
    <html>
      <body>
        <form action="/login">
          <input type="text" name="username" />
          <input type="password" name="password" />
        </form>
        <p>Vui lòng đăng nhập để tiếp tục</p>
      </body>
    </html>
    """
    assert is_login_wall(login_html) is True
    text, _ = extract_main_content(login_html)
    assert text is None
