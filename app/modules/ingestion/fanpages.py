"""The fanpage list of the Facebook crawler, edited by admins on /admin/crawler (Plan 4B).

Owner: M9 | Layer: L5 | Status: implemented (2026-12-10)
The crawler (`workers/facebook_crawler`, a separate program) reads one fanpage link per line from
`pages.txt`. The app edits that same file: `CRAWLER_PAGES_FILE`, or the repository copy
`workers/facebook_crawler/pages.txt` when the app runs from the repository. On the VPS the app
container and the crawler container both mount `workers/facebook_crawler/docker-data/pages.txt`
(docker-compose.prod.yml, docker-compose.vps.yml).

File format (the crawler's `read_pages`): one link per line, optionally `| N` posts per run; lines
starting with `#` and blank lines are ignored. Edits keep every other line as it is and write the
file in place (same inode), so a single-file bind mount keeps seeing the new content.
"""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from app.core.errors import ValidationError

REPO_PAGES_FILE = Path(__file__).resolve().parents[3] / "workers" / "facebook_crawler" / "pages.txt"
MAX_PAGES = 100

INVALID_URL_VI = (
    "Link chưa đúng. Dán link fanpage dạng https://www.facebook.com/ten-trang "
    "hoặc https://www.facebook.com/profile.php?id=123."
)
DUPLICATE_VI = "Fanpage này đã có trong danh sách."
TOO_MANY_VI = f"Danh sách đã đủ {MAX_PAGES} fanpage. Xóa bớt trang không còn dùng trước khi thêm."
NOT_FOUND_VI = "Fanpage này không có trong danh sách."
NO_FILE_VI = "Chưa có tệp danh sách fanpage của crawler trên máy chủ (CRAWLER_PAGES_FILE)."
UNREADABLE_VI = (
    "Không đọc hoặc ghi được tệp danh sách fanpage trên máy chủ (CRAWLER_PAGES_FILE): "
    "đường dẫn là một thư mục hoặc ứng dụng không có quyền. Người quản trị máy chủ cần sửa tệp này."
)

_HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com", "fb.com"}
_NAME = re.compile(r"^[A-Za-z0-9.\-]{2,80}$")
# Facebook paths that are not a page of their own.
_RESERVED = {
    "groups",
    "events",
    "watch",
    "photo",
    "photo.php",
    "story.php",
    "permalink.php",
    "share",
    "sharer",
    "login",
    "marketplace",
    "hashtag",
    "search",
    "pages",
    "reel",
    "home.php",
}

_lock = threading.Lock()


@dataclass(frozen=True)
class Fanpage:
    """One fanpage line of the crawler file: the link and its own posts-per-run, if written."""

    url: str
    max_posts: int | None = None


def normalize_page_url(raw: str) -> str:
    """[pure] The canonical link of a fanpage, or `ValidationError` (Vietnamese message).

    >>> normalize_page_url("facebook.com/osa.hcmus/")
    'https://www.facebook.com/osa.hcmus'
    >>> normalize_page_url("https://m.facebook.com/profile.php?id=61583699079021&ref=x")
    'https://www.facebook.com/profile.php?id=61583699079021'
    >>> normalize_page_url("https://www.facebook.com/VNUHCM.US?locale=vi_VN")
    'https://www.facebook.com/VNUHCM.US'
    >>> for bad in ["", "https://example.com/abc", "https://www.facebook.com/groups/123",
    ...             "https://www.facebook.com/abc/posts/1", "https://www.facebook.com/profile.php"]:
    ...     try:
    ...         normalize_page_url(bad)
    ...     except ValidationError:
    ...         print("rejected")
    rejected
    rejected
    rejected
    rejected
    rejected
    """
    text = (raw or "").strip()
    if not text or any(ch.isspace() for ch in text) or "|" in text:
        raise ValidationError(INVALID_URL_VI)
    if "://" not in text:
        text = "https://" + text
    parts = urllib.parse.urlsplit(text)
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in {"http", "https"} or host not in _HOSTS:
        raise ValidationError(INVALID_URL_VI)
    segments = [s for s in parts.path.split("/") if s]
    if segments == ["profile.php"]:
        ids = urllib.parse.parse_qs(parts.query).get("id", [])
        if len(ids) == 1 and ids[0].isdigit() and 5 <= len(ids[0]) <= 25:
            return f"https://www.facebook.com/profile.php?id={ids[0]}"
        raise ValidationError(INVALID_URL_VI)
    if len(segments) != 1 or segments[0].lower() in _RESERVED or not _NAME.match(segments[0]):
        raise ValidationError(INVALID_URL_VI)
    return f"https://www.facebook.com/{segments[0]}"


def _key(url: str) -> str:
    """Comparison key: Facebook page names are not case-sensitive."""
    try:
        return normalize_page_url(url).lower()
    except ValidationError:
        return url.strip().lower()


def parse_pages(text: str) -> list[Fanpage]:
    """[pure] The fanpages of a crawler file, in file order (same rules as the crawler).

    >>> parse_pages("# ghi chu\\n\\nhttps://www.facebook.com/a\\nhttps://www.facebook.com/b | 30\\n")
    [Fanpage(url='https://www.facebook.com/a', max_posts=None), Fanpage(url='https://www.facebook.com/b', max_posts=30)]
    """
    pages: list[Fanpage] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        url, _, count = line.partition("|")
        url = url.strip()
        if "facebook.com" not in url:
            continue
        pages.append(Fanpage(url, int(count.strip()) if count.strip().isdigit() else None))
    return pages


def with_page_added(text: str, url: str) -> str:
    """[pure] `text` with the fanpage `url` appended; every other line is kept.

    >>> with_page_added("# list\\nhttps://www.facebook.com/osa.hcmus", "facebook.com/lib.hcmus/")
    '# list\\nhttps://www.facebook.com/osa.hcmus\\nhttps://www.facebook.com/lib.hcmus\\n'
    """
    canonical = normalize_page_url(url)
    pages = parse_pages(text)
    if any(_key(page.url) == canonical.lower() for page in pages):
        raise ValidationError(DUPLICATE_VI)
    if len(pages) >= MAX_PAGES:
        raise ValidationError(TOO_MANY_VI)
    body = text if not text or text.endswith("\n") else text + "\n"
    return f"{body}{canonical}\n"


def with_page_removed(text: str, url: str) -> str:
    """[pure] `text` without the line(s) of the fanpage `url`; comments and other lines are kept.

    >>> with_page_removed("# list\\nhttps://www.facebook.com/a | 30\\nhttps://www.facebook.com/b\\n",
    ...                   "https://www.facebook.com/A")
    '# list\\nhttps://www.facebook.com/b\\n'
    """
    target = _key(url)
    kept: list[str] = []
    removed = False
    for line in text.splitlines():
        stripped = line.strip()
        is_page = bool(stripped) and not stripped.startswith("#")
        if is_page and _key(stripped.partition("|")[0]) == target:
            removed = True
            continue
        kept.append(line)
    if not removed:
        raise ValidationError(NOT_FOUND_VI)
    return "\n".join(kept) + "\n" if kept else ""


def pages_file(configured: str = "") -> Path:
    """The crawler file the app edits: `CRAWLER_PAGES_FILE`, else the repository copy."""
    return Path(configured) if configured.strip() else REPO_PAGES_FILE


@dataclass(frozen=True)
class FanpageFile:
    """What /admin/crawler shows: the fanpages, or why the file cannot be used (Vietnamese)."""

    pages: list[Fanpage] | None
    problem_vi: str | None = None


def read_fanpages(path: Path) -> FanpageFile:
    """[file] The fanpages of `path`; a missing or unusable file is reported, never raised.

    A single-file bind mount whose host file did not exist makes Docker create a DIRECTORY there,
    and a file owned by another user cannot be read: both used to end in a 500 page (2026-12-12).
    """
    try:
        return FanpageFile(parse_pages(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return FanpageFile(None, NO_FILE_VI)
    except (OSError, UnicodeDecodeError):
        return FanpageFile(None, UNREADABLE_VI)


def _rewrite(path: Path, change: object) -> None:
    """[file] Apply `change(text) -> text` to `path` under a lock, writing in place."""
    with _lock:
        try:
            handle = path.open("r+", encoding="utf-8")
        except FileNotFoundError as exc:
            raise ValidationError(NO_FILE_VI) from exc
        except OSError as exc:
            raise ValidationError(UNREADABLE_VI) from exc
        with handle:
            try:
                new_text = change(handle.read())  # type: ignore[operator]
            except UnicodeDecodeError as exc:
                raise ValidationError(UNREADABLE_VI) from exc
            handle.seek(0)
            handle.write(new_text)
            handle.truncate()


def add_fanpage(path: Path, url: str) -> None:
    """[file] Add a fanpage to the crawler file (`ValidationError` with a Vietnamese message)."""
    _rewrite(path, lambda text: with_page_added(text, url))


def remove_fanpage(path: Path, url: str) -> None:
    """[file] Remove a fanpage from the crawler file (`ValidationError` when it is not there)."""
    _rewrite(path, lambda text: with_page_removed(text, url))


# --- display names (admin sets them on /admin/crawler; 2026-12-14) ---------------------------------
# A fanpage id ("osa.hcmus", "61583699079021") is what the crawler sends; it rarely matches the
# page's real name, so an admin can set the name students see. The names live in a small JSON file
# next to the crawler file (same mounted folder on the VPS); the crawler never reads it.

NAMES_FILE_NAME = "fanpage-names.json"
MAX_NAME_CHARS = 80
NAME_TOO_LONG_VI = f"Tên hiển thị tối đa {MAX_NAME_CHARS} ký tự."


def page_id_of(url: str) -> str:
    """[pure] The id the crawler sends for a fanpage link (workers/facebook_crawler payload.py).

    >>> page_id_of("https://www.facebook.com/osa.hcmus"), page_id_of(
    ...     "https://www.facebook.com/profile.php?id=61583699079021")
    ('osa.hcmus', '61583699079021')
    """
    parts = urllib.parse.urlsplit(normalize_page_url(url))
    ids = urllib.parse.parse_qs(parts.query).get("id")
    if ids:
        return ids[0]
    return parts.path.strip("/")


def names_file(pages_path: Path) -> Path:
    """The display-name file beside the crawler file."""
    return pages_path.with_name(NAMES_FILE_NAME)


def read_names(path: Path) -> dict[str, str]:
    """[file] page id -> display name; a missing or unreadable file gives no names (never raises)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v.strip()}


def clean_name(name: str) -> str | None:
    """[pure] The trimmed display name, None to clear it, or `ValidationError` when too long.

    >>> clean_name("  Phòng Công tác Sinh viên  "), clean_name("   ")
    ('Phòng Công tác Sinh viên', None)
    """
    value = " ".join((name or "").split())
    if not value:
        return None
    if len(value) > MAX_NAME_CHARS:
        raise ValidationError(NAME_TOO_LONG_VI)
    return value


def set_name(pages_path: Path, url: str, name: str) -> None:
    """[file] Set (or clear, with an empty name) the display name of a listed fanpage."""
    value = clean_name(name)
    listed = read_fanpages(pages_path)
    if listed.pages is None:
        raise ValidationError(listed.problem_vi or NO_FILE_VI)
    page_id = page_id_of(url)
    if not any(_key(page.url) == _key(url) for page in listed.pages):
        raise ValidationError(NOT_FOUND_VI)
    path = names_file(pages_path)
    with _lock:
        names = read_names(path)
        if value is None:
            names.pop(page_id, None)
        else:
            names[page_id] = value
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(names, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            raise ValidationError(UNREADABLE_VI) from exc
