"""Các crawler. Chỉ dùng nguồn hợp lệ:
- facebook_graph_page: Graph API chính thức, cho Page mà nhóm quản lý (cần Page access token).
- web: trang web thường, luôn tôn trọng robots.txt và có delay giữa các request.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from collections.abc import Callable, Iterator
from html.parser import HTMLParser

from .config_store import GlobalSettings, Source

Fetch = Callable[[str, dict], bytes]  # (url, headers) -> body; tách ra để test được


def default_fetch(url: str, headers: dict) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


class CrawlError(Exception):
    pass


# ---------------- Facebook Graph API ----------------
GRAPH_VERSION = os.getenv("FB_GRAPH_VERSION", "v21.0")
GRAPH_FIELDS = "id,message,created_time,permalink_url"


def graph_token() -> str | None:
    return os.getenv("FB_PAGE_ACCESS_TOKEN") or None


def crawl_graph_page(
    src: Source, settings: GlobalSettings, fetch: Fetch, should_stop: Callable[[], bool]
) -> Iterator[dict]:
    token = graph_token()
    if not token:
        raise CrawlError("Chưa đặt biến môi trường FB_PAGE_ACCESS_TOKEN")
    params = urllib.parse.urlencode(
        {
            "fields": GRAPH_FIELDS,
            "limit": min(src.max_items, 100),
            "access_token": token,
        }
    )
    url: str | None = (
        f"https://graph.facebook.com/{GRAPH_VERSION}/{urllib.parse.quote(src.target)}/posts?{params}"
    )
    count = 0
    while url and count < src.max_items and not should_stop():
        try:
            body = json.loads(fetch(url, {"User-Agent": settings.user_agent}))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise CrawlError(f"Graph API lỗi {e.code}: {detail}") from e
        if "error" in body:
            raise CrawlError(f"Graph API lỗi: {body['error'].get('message')}")
        for post in body.get("data", []):
            yield {"source": "facebook_graph_page", "page_id": src.target, **post}
            count += 1
            if count >= src.max_items:
                break
        url = body.get("paging", {}).get("next")
        if url:
            time.sleep(settings.request_delay_sec)


# ---------------- Web (tôn trọng robots.txt) ----------------
class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ""
        self.links: list[str] = []
        self.text: list[str] = []
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        elif tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip and data.strip():
            self.text.append(data.strip())


def crawl_web(
    src: Source, settings: GlobalSettings, fetch: Fetch, should_stop: Callable[[], bool]
) -> Iterator[dict]:
    start = src.target
    parsed = urllib.parse.urlparse(start)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise CrawlError("URL không hợp lệ (cần http:// hoặc https://)")

    robots = urllib.robotparser.RobotFileParser()
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        robots.parse(
            fetch(robots_url, {"User-Agent": settings.user_agent})
            .decode("utf-8", "replace")
            .splitlines()
        )
    except Exception:
        robots.parse([])  # không có robots.txt => cho phép

    delay = max(settings.request_delay_sec, robots.crawl_delay(settings.user_agent) or 0)
    queue, seen, count = [start], {start}, 0
    while queue and count < src.max_items and not should_stop():
        url = queue.pop(0)
        if not robots.can_fetch(settings.user_agent, url):
            continue
        try:
            html = fetch(url, {"User-Agent": settings.user_agent}).decode("utf-8", "replace")
        except Exception as e:  # trang lỗi thì bỏ qua, không dừng cả job
            yield {"source": "web", "url": url, "error": str(e)}
            continue
        p = _PageParser()
        p.feed(html)
        yield {
            "source": "web",
            "url": url,
            "title": p.title.strip(),
            "text": " ".join(p.text)[:20000],
        }
        count += 1
        if src.follow_links:
            for href in p.links:
                link = urllib.parse.urljoin(url, href).split("#")[0]
                if urllib.parse.urlparse(link).netloc == parsed.netloc and link not in seen:
                    seen.add(link)
                    queue.append(link)
        if queue:
            time.sleep(delay)


CRAWLERS = {
    "facebook_graph_page": crawl_graph_page,
    "web": crawl_web,
}
