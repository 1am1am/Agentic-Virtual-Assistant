"""URL fetching with SSRF guard, robots.txt, size/redirect limits and main-content extraction.

Owner: M9 | Layer: L5 | Status: implemented (T9.2)
Private to this module: other modules must not import it (public entry: `service.fetch_url`).
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

import urllib.parse
import urllib.robotparser
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import httpx

import app.core.errors as _core_errors
from app.contracts.enums import FetchStatus
from app.contracts.ingestion import FetchResult
from app.modules.ingestion.content import (
    _FallbackAppError,
    extract_main_content,
    is_login_wall,
    load_ingestion_config,
)
from app.modules.ingestion.ssrf import (
    BlockedUrlError,
    UnsupportedSourceError,
    validate_url_for_fetch,
)
from app.modules.quality.guardrails import prepare_untrusted_text


class _FallbackFetchFailedError(_FallbackAppError):
    code = "FETCH_FAILED"
    default_status = 422


FetchFailedError: type[Exception] = getattr(
    _core_errors, "FetchFailedError", _FallbackFetchFailedError
)

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_ALLOWED_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml", "text/plain"})
_LOGIN_PATH_HINTS = ("/login", "/signin", "/sign-in", "/auth/login", "/cas/login", "/sso/login")


def _request_form(url: str) -> str:
    """The URL to send over HTTP: as given, without the fragment.

    The canonical form (`canonicalize_input_url`) drops a trailing "/", and WordPress sites such as
    hcmus.edu.vn answer the slash-less URL with a 301 back to the slash: requesting the canonical
    form looped until "too many redirects". The canonical form stays the reported `final_url`.

    >>> _request_form(" https://hcmus.edu.vn/thong-bao-x/#top ")
    'https://hcmus.edu.vn/thong-bao-x/'
    """
    return urllib.parse.urldefrag(url.strip())[0]


def _looks_like_login_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    path_lower = (parsed.path or "").lower()
    return any(hint in path_lower for hint in _LOGIN_PATH_HINTS)


def _is_allowed_by_robots(
    client: httpx.Client,
    target_url: str,
    user_agent: str,
    timeout: float,
    checked_origins: dict[str, urllib.robotparser.RobotFileParser | None],
) -> bool:
    """Fetch and evaluate `/robots.txt` for `target_url`'s origin (cached per fetch call)."""
    parsed = urllib.parse.urlsplit(target_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in checked_origins:
        robots_url = f"{origin}/robots.txt"
        rp = urllib.robotparser.RobotFileParser()
        try:
            resp = client.get(
                robots_url,
                headers={"User-Agent": user_agent},
                timeout=min(timeout, 5.0),
                follow_redirects=False,
            )
            if resp.status_code == 200 and "text" in (
                resp.headers.get("content-type", "text/plain").lower()
            ):
                rp.parse(resp.text.splitlines())
                checked_origins[origin] = rp
            else:
                checked_origins[origin] = None
        except httpx.HTTPError:
            checked_origins[origin] = None

    parser = checked_origins.get(origin)
    if parser is None:
        return True
    short_agent = user_agent.split("/")[0].strip() or "*"
    return parser.can_fetch(user_agent, target_url) and parser.can_fetch(short_agent, target_url)


def _read_bounded_body(response: httpx.Response, max_bytes: int) -> tuple[bytes | None, bool]:
    """Read up to `max_bytes` from `response`; return `(bytes, too_large)`."""
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                return None, True
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > max_bytes:
            return None, True
        chunks.append(chunk)
    return b"".join(chunks), False


@dataclass(frozen=True)
class DownloadedPage:
    """A page body read through the SSRF guard, robots.txt and the size/redirect limits."""

    body: str
    final_url: str  # canonical form (the duplicate key, IO-36)
    mime_type: str
    fetched_url: str = ""  # the URL really requested last (base for relative links)


def download_page(
    url: str,
    *,
    resolver: Callable[[str], Sequence[str]] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> DownloadedPage | FetchResult:
    """[network] Download one page with every guard of `fetch_url`, without content extraction.

    Returns the decoded body, or the same failed `FetchResult` that `fetch_url` would return
    (unsupported source, SSRF block, robots.txt, redirects, status, content type, size, timeout).
    The source-link monitor (`sources.py`) reads listing pages with it.
    """
    cfg = load_ingestion_config()
    limits = cfg.limits
    timeout = float(limits.timeout_seconds)

    try:
        current_url = validate_url_for_fetch(url, resolver=resolver)
        request_url = _request_form(url)
    except UnsupportedSourceError as exc:
        return FetchResult(
            status=FetchStatus.UNSUPPORTED,
            text=None,
            final_url=None,
            published_date=None,
            error_code="UNSUPPORTED_SOURCE",
            error_vi=getattr(
                exc,
                "message_vi",
                "Trang này (Facebook/Zalo/…) không hỗ trợ đọc tự động. Hãy dán nội dung thông báo.",
            ),
        )
    except BlockedUrlError as exc:
        return FetchResult(
            status=FetchStatus.BLOCKED,
            text=None,
            final_url=None,
            published_date=None,
            error_code="BLOCKED_URL",
            error_vi=getattr(exc, "message_vi", "Đường dẫn không hợp lệ hoặc bị chặn (SSRF)."),
        )
    except Exception:
        return FetchResult(
            status=FetchStatus.BLOCKED,
            text=None,
            final_url=None,
            published_date=None,
            error_code="BLOCKED_URL",
            error_vi="Đường dẫn không hợp lệ.",
        )

    checked_origins: dict[str, urllib.robotparser.RobotFileParser | None] = {}
    client_kwargs: dict[str, object] = {
        "timeout": httpx.Timeout(timeout),
        "follow_redirects": False,
        "headers": {
            "User-Agent": cfg.user_agent,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
        },
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    try:
        with httpx.Client(**client_kwargs) as client:  # type: ignore[arg-type]
            redirects_followed = 0
            while True:
                if not _is_allowed_by_robots(
                    client, request_url, cfg.user_agent, timeout, checked_origins
                ):
                    return FetchResult(
                        status=FetchStatus.BLOCKED,
                        text=None,
                        final_url=current_url,
                        published_date=None,
                        error_code="BLOCKED_URL",
                        error_vi="Trang web này không cho phép đọc tự động theo robots.txt. Hãy dán nội dung thông báo.",
                    )

                with client.stream("GET", request_url) as response:
                    if response.status_code in _REDIRECT_STATUSES:
                        if redirects_followed >= limits.max_redirects:
                            return FetchResult(
                                status=FetchStatus.FAILED,
                                text=None,
                                final_url=current_url,
                                published_date=None,
                                error_code="FETCH_FAILED",
                                error_vi="Đường dẫn chuyển hướng quá nhiều lần. Hãy dán nội dung thông báo.",
                            )
                        location = response.headers.get("location")
                        if not location:
                            return FetchResult(
                                status=FetchStatus.FAILED,
                                text=None,
                                final_url=current_url,
                                published_date=None,
                                error_code="FETCH_FAILED",
                                error_vi="Đường dẫn chuyển hướng không hợp lệ.",
                            )
                        next_raw_url = urllib.parse.urljoin(request_url, location.strip())
                        if _looks_like_login_url(next_raw_url):
                            return FetchResult(
                                status=FetchStatus.FAILED,
                                text=None,
                                final_url=current_url,
                                published_date=None,
                                error_code="FETCH_FAILED",
                                error_vi="Trang yêu cầu đăng nhập hoặc không có nội dung đọc được",
                            )
                        try:
                            current_url = validate_url_for_fetch(next_raw_url, resolver=resolver)
                            request_url = _request_form(next_raw_url)
                        except UnsupportedSourceError as exc:
                            return FetchResult(
                                status=FetchStatus.UNSUPPORTED,
                                text=None,
                                final_url=None,
                                published_date=None,
                                error_code="UNSUPPORTED_SOURCE",
                                error_vi=getattr(
                                    exc,
                                    "message_vi",
                                    "Trang này (Facebook/Zalo/…) không hỗ trợ đọc tự động. Hãy dán nội dung thông báo.",
                                ),
                            )
                        except BlockedUrlError as exc:
                            return FetchResult(
                                status=FetchStatus.BLOCKED,
                                text=None,
                                final_url=None,
                                published_date=None,
                                error_code="BLOCKED_URL",
                                error_vi=getattr(
                                    exc,
                                    "message_vi",
                                    "Đường dẫn chuyển hướng tới địa chỉ nội bộ bị chặn (SSRF).",
                                ),
                            )
                        redirects_followed += 1
                        continue

                    if response.status_code != 200:
                        return FetchResult(
                            status=FetchStatus.FAILED,
                            text=None,
                            final_url=current_url,
                            published_date=None,
                            error_code="FETCH_FAILED",
                            error_vi="Không thể tải trang web này. Hãy dán nội dung thông báo.",
                        )

                    content_type_header = response.headers.get("content-type", "")
                    mime_type = content_type_header.split(";")[0].strip().lower()
                    if mime_type and mime_type not in _ALLOWED_CONTENT_TYPES:
                        return FetchResult(
                            status=FetchStatus.FAILED,
                            text=None,
                            final_url=current_url,
                            published_date=None,
                            error_code="FETCH_FAILED",
                            error_vi="Định dạng trang không phải văn bản hoặc HTML. Hãy dán nội dung thông báo.",
                        )

                    raw_bytes, too_large = _read_bounded_body(response, limits.max_bytes)
                    if too_large or raw_bytes is None:
                        return FetchResult(
                            status=FetchStatus.FAILED,
                            text=None,
                            final_url=current_url,
                            published_date=None,
                            error_code="FETCH_FAILED",
                            error_vi="Nội dung trang vượt quá dung lượng cho phép (2 MB). Hãy dán nội dung thông báo.",
                        )

                    encoding = response.encoding or "utf-8"
                    try:
                        decoded = raw_bytes.decode(encoding, errors="replace")
                    except LookupError:
                        decoded = raw_bytes.decode("utf-8", errors="replace")
                    break
    except httpx.TimeoutException:
        return FetchResult(
            status=FetchStatus.FAILED,
            text=None,
            final_url=current_url,
            published_date=None,
            error_code="FETCH_FAILED",
            error_vi="Quá thời gian kết nối tới trang web (10 giây). Hãy dán nội dung thông báo.",
        )
    except httpx.HTTPError:
        return FetchResult(
            status=FetchStatus.FAILED,
            text=None,
            final_url=current_url,
            published_date=None,
            error_code="FETCH_FAILED",
            error_vi="Không thể kết nối tới trang web. Hãy dán nội dung thông báo.",
        )

    return DownloadedPage(
        body=decoded, final_url=current_url, mime_type=mime_type, fetched_url=request_url
    )


def fetch_url(
    url: str,
    *,
    resolver: Callable[[str], Sequence[str]] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> FetchResult:
    """[service] SSRF-guarded URL fetcher with robots.txt, size/redirect limits and content extraction.

    Takes no `db` (network only). Re-validates every redirect target against the SSRF guard
    and unsupported domain list. Returns a `FetchResult` DTO (§3.3).
    """
    page = download_page(url, resolver=resolver, transport=transport)
    if isinstance(page, FetchResult):
        return page
    limits = load_ingestion_config().limits
    decoded, current_url, mime_type = page.body, page.final_url, page.mime_type

    if mime_type == "text/plain":
        extracted_text: str | None = prepare_untrusted_text(
            decoded, max_chars=limits.text_max_chars
        )
        published_date = None
    else:
        if is_login_wall(decoded):
            return FetchResult(
                status=FetchStatus.FAILED,
                text=None,
                final_url=current_url,
                published_date=None,
                error_code="FETCH_FAILED",
                error_vi="Trang yêu cầu đăng nhập hoặc không có nội dung đọc được",
            )
        extracted_text, published_date = extract_main_content(
            decoded, url=current_url, max_chars=limits.text_max_chars
        )

    if not extracted_text or len(extracted_text.strip()) < limits.fetched_min_chars:
        return FetchResult(
            status=FetchStatus.FAILED,
            text=None,
            final_url=current_url,
            published_date=None,
            error_code="FETCH_FAILED",
            error_vi="Trang yêu cầu đăng nhập hoặc không có nội dung đọc được",
        )

    return FetchResult(
        status=FetchStatus.OK,
        text=extracted_text,
        final_url=current_url,
        published_date=published_date,
        error_code=None,
        error_vi=None,
    )
