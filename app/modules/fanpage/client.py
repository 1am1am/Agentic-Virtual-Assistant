"""HTTP client cho bot cao fanpage (app/api_server.py).

Owner: nhom bot cao | Layer: L4 | Status: thu nghiem
Chi doc/ghi qua API cua bot; khong dung database cua CampusQuest. Moi loi mang tra ve
`ScraperUnavailableError` voi `message_vi` de trang hien thong bao, khong vo trang.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlparse

from app.config import get_settings

TIMEOUT_S = 5
MAX_POSTS_LIMIT = 100
_SAFE_FILE = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")
_SAFE_SLUG = re.compile(r"^[A-Za-z0-9._-]+$")


class ScraperUnavailableError(Exception):
    """Bot cao khong tra loi hoac tra loi loi."""

    def __init__(self, message_vi: str) -> None:
        super().__init__(message_vi)
        self.message_vi = message_vi


@dataclass(frozen=True)
class ScraperConfig:
    base_url: str
    api_key: str


def get_config() -> ScraperConfig:
    s = get_settings()
    return ScraperConfig(
        base_url=s.scraper_api_url.rstrip("/"), api_key=s.scraper_api_key.get_secret_value()
    )


def is_facebook_url(url: str) -> bool:
    """Link http(s) toi facebook.com hoac mot ten mien con.

    >>> is_facebook_url("https://www.facebook.com/sab.ctda")
    True
    >>> is_facebook_url("https://facebook.com.evil.io/a")
    False
    >>> is_facebook_url("javascript:alert(1)")
    False
    """
    try:
        u = urlparse(url.strip())
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and (
        host == "facebook.com" or host.endswith(".facebook.com")
    )


def is_safe_file_path(rel: str) -> bool:
    """Duong dan file tuong doi an toan de chuyen tiep (khong '..', khong file noi bo '_...').

    >>> is_safe_file_path("sab.ctda/images/avatar.jpg")
    True
    >>> is_safe_file_path("../api_server.py")
    False
    >>> is_safe_file_path("_jobs.json")
    False
    """
    return bool(_SAFE_FILE.match(rel)) and ".." not in rel and not rel.startswith("_")


def is_safe_slug(slug: str) -> bool:
    """Ten thu muc trang hop le.

    >>> is_safe_slug("sab.ctda"), is_safe_slug("../x"), is_safe_slug("_logs")
    (True, False, False)
    """
    return bool(_SAFE_SLUG.match(slug)) and slug not in (".", "..") and not slug.startswith("_")


def _request(
    method: str, path: str, body: dict[str, Any] | None = None, cfg: ScraperConfig | None = None
) -> Any:
    cfg = cfg or get_config()
    if not cfg.api_key:
        raise ScraperUnavailableError("Chưa cấu hình SCRAPER_API_KEY trong .env.")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        cfg.base_url + path,
        data=data,
        method=method,
        headers={
            "X-API-Key": cfg.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise ScraperUnavailableError(
                "Bot cào từ chối API key. Kiểm tra SCRAPER_API_KEY."
            ) from None
        if exc.code == 404:
            raise ScraperUnavailableError("Không tìm thấy dữ liệu trên bot cào.") from None
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error")
        except ValueError:
            detail = None
        raise ScraperUnavailableError(detail or f"Bot cào báo lỗi {exc.code}.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ScraperUnavailableError(
            f"Không kết nối được bot cào tại {cfg.base_url}. Hãy chạy: python app/api_server.py"
        ) from None


def submit_job(url: str, max_posts: int) -> dict[str, Any]:
    """Giao viec cao mot fanpage; tra ve job (id, page, status) hoac loi trong 'error'."""
    data = _request(
        "POST", "/jobs", {"url": url, "max_posts": max(1, min(max_posts, MAX_POSTS_LIMIT))}
    )
    return (data.get("jobs") or [{}])[0]


def list_jobs(limit: int = 8) -> list[dict[str, Any]]:
    return list(_request("GET", "/jobs").get("jobs", []))[:limit]


def list_pages() -> list[dict[str, Any]]:
    return list(_request("GET", "/pages").get("pages", []))


def page_posts(slug: str) -> dict[str, Any]:
    if not is_safe_slug(slug):
        raise ScraperUnavailableError("Không tìm thấy dữ liệu trên bot cào.")
    return dict(_request("GET", f"/pages/{quote(slug)}/posts"))


def fetch_file(rel: str) -> tuple[bytes, str]:
    """Tai anh/HTML tu bot (kem API key o phia server), tra ve (noi dung, content-type)."""
    if not is_safe_file_path(rel):
        raise ScraperUnavailableError("Không tìm thấy dữ liệu trên bot cào.")
    cfg = get_config()
    req = urllib.request.Request(
        cfg.base_url + "/files/" + quote(rel), headers={"X-API-Key": cfg.api_key}
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return resp.read(), resp.headers.get_content_type()
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ScraperUnavailableError("Không tải được tệp từ bot cào.") from None
