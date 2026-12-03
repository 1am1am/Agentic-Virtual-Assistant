"""Kiem tra cac ham thuan cua app/modules/fanpage/client.py (khong goi mang).

Owner: nhom bot cao | Layer: test
"""

import pytest

from app.modules.fanpage import client


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://www.facebook.com/sab.ctda", True),
        ("https://facebook.com/profile.php?id=1", True),
        ("http://m.facebook.com/x", True),
        ("https://facebook.com.evil.io/a", False),
        ("https://evilfacebook.com/a", False),
        ("javascript:alert(1)", False),
        ("ftp://facebook.com/a", False),
        ("", False),
    ],
)
def test_is_facebook_url(url: str, ok: bool) -> None:
    assert client.is_facebook_url(url) is ok


@pytest.mark.parametrize(
    ("rel", "ok"),
    [
        ("sab.ctda/images/avatar.jpg", True),
        ("sab.ctda/images/abc_0.jpg", True),
        ("../api_server.py", False),
        ("sab.ctda/../../x", False),
        ("_jobs.json", False),
        ("_logs/x.log", False),
        ("/etc/passwd", False),
        ("a b/c.jpg", False),
    ],
)
def test_is_safe_file_path(rel: str, ok: bool) -> None:
    assert client.is_safe_file_path(rel) is ok


def test_is_safe_slug() -> None:
    assert client.is_safe_slug("sab.ctda")
    assert not client.is_safe_slug("../x")
    assert not client.is_safe_slug("_logs")
    assert not client.is_safe_slug("..")


def test_missing_key_is_a_friendly_error(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = client.ScraperConfig(base_url="http://127.0.0.1:1", api_key="")
    with pytest.raises(client.ScraperUnavailableError) as exc:
        client._request("GET", "/pages", cfg=cfg)
    assert "SCRAPER_API_KEY" in exc.value.message_vi


def test_unreachable_bot_is_a_friendly_error() -> None:
    cfg = client.ScraperConfig(base_url="http://127.0.0.1:1", api_key="k")
    with pytest.raises(client.ScraperUnavailableError) as exc:
        client._request("GET", "/pages", cfg=cfg)
    assert "api_server.py" in exc.value.message_vi
