"""Main-content extraction, text validation/hashing and publish-date detection.

Owner: M9 | Layer: L5 | Status: implemented (T9.1, T9.2)
Private to this module: other modules must not import it.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as _dataclass_field
from datetime import UTC, date, datetime, time
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

import trafilatura
import yaml
from bs4 import BeautifulSoup, Tag

import app.core.errors as _core_errors
from app.contracts.activity import ActivityEdit
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    FetchStatus,
    RawStatus,
)
from app.contracts.ingestion import PipelineOutcome, SubmissionDTO
from app.core.timeutil import LOCAL_TZ
from app.core.timeutil import now as _timeutil_now
from app.core.timeutil import to_local as _timeutil_to_local
from app.core.urls import canonicalize_url
from app.models.ingestion import RawAnnouncement
from app.modules.quality.guardrails import prepare_untrusted_text

_REPO_ROOT = Path(__file__).resolve().parents[3]
_INGESTION_CONFIG_PATH = _REPO_ROOT / "data" / "config" / "ingestion.yaml"


class _FallbackAppError(Exception):
    """Fallback AppError when app.core.errors is still a skeleton (T1.4 pending)."""

    code: str = "INTERNAL"
    default_status: int = 500

    def __init__(
        self,
        message_vi: str,
        *,
        code: str | None = None,
        status: int | None = None,
        details: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message_vi)
        self.code = code or self.__class__.code
        self.message_vi = message_vi
        self.status = status if status is not None else self.__class__.default_status
        self.details = details


class _FallbackNotFoundError(_FallbackAppError):
    code = "NOT_FOUND"
    default_status = 404


class _FallbackTextTooShortError(_FallbackAppError):
    code = "TEXT_TOO_SHORT"
    default_status = 422


class _FallbackTextTooLongError(_FallbackAppError):
    code = "TEXT_TOO_LONG"
    default_status = 422


class _FallbackValidationError(_FallbackAppError):
    code = "VALIDATION_ERROR"
    default_status = 422


NotFoundError: type[Exception] = getattr(_core_errors, "NotFoundError", _FallbackNotFoundError)
TextTooShortError: type[Exception] = getattr(
    _core_errors, "TextTooShortError", _FallbackTextTooShortError
)
TextTooLongError: type[Exception] = getattr(
    _core_errors, "TextTooLongError", _FallbackTextTooLongError
)
ValidationError: type[Exception] = getattr(
    _core_errors, "ValidationError", _FallbackValidationError
)


def current_utc_now() -> datetime:
    """Return timezone-aware UTC `now()` from `app.core.timeutil.now()`."""
    return _timeutil_now()


def local_today_date() -> date:
    """Return current local date in `Asia/Ho_Chi_Minh`."""
    return _timeutil_to_local(_timeutil_now()).date()


def row_to_submission_dto(row: RawAnnouncement) -> SubmissionDTO:
    """Convert a `RawAnnouncement` ORM row to `SubmissionDTO`."""
    outcomes: list[PipelineOutcome] = []
    for item in row.outcome or []:
        if isinstance(item, PipelineOutcome):
            outcomes.append(item)
        elif isinstance(item, dict):
            outcomes.append(PipelineOutcome.model_validate(item))
    return SubmissionDTO(
        raw_announcement_id=row.id,
        status=RawStatus(row.status),
        fetch_status=FetchStatus(row.fetch_status),
        fetch_error_vi=row.fetch_error,
        outcomes=outcomes,
    )


def raise_app_error(
    err_cls: type[Exception],
    message_vi: str,
    *,
    details: dict[str, str] | None = None,
) -> Any:
    """Instantiate and raise an AppError subclass across skeleton/real M1 implementations."""
    try:
        if details is not None:
            raise err_cls(message_vi=message_vi, details=details)
        raise err_cls(message_vi=message_vi)
    except TypeError:
        try:
            if details is not None:
                raise err_cls(message_vi, details=details)
            raise err_cls(message_vi)
        except TypeError:
            raise err_cls(message_vi) from None


@dataclass(frozen=True)
class IngestionLimits:
    """Limits configured in data/config/ingestion.yaml."""

    text_min_chars: int = 30
    text_max_chars: int = 20000
    fetched_min_chars: int = 100
    timeout_seconds: int = 10
    max_bytes: int = 2097152
    max_redirects: int = 3


_DEFAULT_PREFERRED_REGISTRATION_HOSTS = (
    "forms.gle",
    "docs.google.com",
    "bit.ly",
    "tinyurl.com",
    "go.sabies.vn",
    "link.hcmus.edu.vn",
    "byvn.net",
    "sites.google.com",
)


@dataclass(frozen=True)
class RegistrationEnrichmentConfig:
    """Configuration for read-only first-page enrichment of registration links."""

    enabled: bool = True
    max_links: int = 1
    max_chars: int = 2500
    preferred_hosts: tuple[str, ...] = _DEFAULT_PREFERRED_REGISTRATION_HOSTS


@dataclass(frozen=True)
class IngestionConfig:
    """Parsed configuration from data/config/ingestion.yaml."""

    unsupported_domains: tuple[str, ...]
    limits: IngestionLimits
    user_agent: str
    registration_link_labels: tuple[str, ...] = ()
    registration_pointer_labels: tuple[str, ...] = ()
    registration_link_exclusions: tuple[str, ...] = ()
    registration_enrichment: RegistrationEnrichmentConfig = _dataclass_field(
        default_factory=RegistrationEnrichmentConfig
    )


@lru_cache(maxsize=1)
def load_ingestion_config(path: Path | None = None) -> IngestionConfig:
    """Load ingestion configuration from YAML (`data/config/ingestion.yaml`)."""
    target = path or _INGESTION_CONFIG_PATH
    with target.open("r", encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f) or {}
    raw_limits = raw.get("limits") or {}
    limits = IngestionLimits(
        text_min_chars=int(raw_limits.get("text_min_chars", 30)),
        text_max_chars=int(raw_limits.get("text_max_chars", 20000)),
        fetched_min_chars=int(raw_limits.get("fetched_min_chars", 100)),
        timeout_seconds=int(raw_limits.get("timeout_seconds", 10)),
        max_bytes=int(raw_limits.get("max_bytes", 2097152)),
        max_redirects=int(raw_limits.get("max_redirects", 3)),
    )
    domains = tuple(
        str(d).strip().lower() for d in (raw.get("unsupported_domains") or []) if str(d).strip()
    )
    user_agent = str(
        raw.get("user_agent") or "CampusQuestBot/1.0 (university course project)"
    ).strip()
    raw_enrich = raw.get("registration_enrichment") or {}
    raw_hosts = raw_enrich.get("preferred_hosts")
    preferred_hosts = (
        tuple(str(h).strip().lower() for h in raw_hosts if str(h).strip())
        if raw_hosts is not None
        else _DEFAULT_PREFERRED_REGISTRATION_HOSTS
    )
    registration_enrichment = RegistrationEnrichmentConfig(
        enabled=bool(raw_enrich.get("enabled", True)),
        max_links=max(0, int(raw_enrich.get("max_links", 1))),
        max_chars=max(0, int(raw_enrich.get("max_chars", 2500))),
        preferred_hosts=preferred_hosts,
    )
    return IngestionConfig(
        unsupported_domains=domains,
        limits=limits,
        user_agent=user_agent,
        registration_link_labels=tuple(raw.get("registration_link_labels") or ()),
        registration_pointer_labels=tuple(raw.get("registration_pointer_labels") or ()),
        registration_link_exclusions=tuple(raw.get("registration_link_exclusions") or ()),
        registration_enrichment=registration_enrichment,
    )


def compute_content_hash(normalized_text: str) -> str:
    """[pure] Compute lower-case hex SHA-256 hash of normalized announcement text.

    >>> len(compute_content_hash("Hội thảo AI Khoa CNTT năm 2026"))
    64
    """
    return hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()


def normalize_and_validate_text(
    text: str,
    *,
    min_chars: int | None = None,
    max_chars: int | None = None,
) -> tuple[str, str]:
    """[pure] Normalize untrusted announcement text, validate length, and return (text, sha256).

    Raises `TextTooShortError` if cleaned text is shorter than `min_chars` (default 30) and
    `TextTooLongError` if cleaned text exceeds `max_chars` (default 20,000).

    >>> norm, digest = normalize_and_validate_text("Thông báo tổ chức Hội thảo Trí tuệ nhân tạo tại Hội trường I")
    >>> norm.startswith("Thông báo") and len(digest) == 64
    True
    """
    cfg = load_ingestion_config()
    effective_min = min_chars if min_chars is not None else cfg.limits.text_min_chars
    effective_max = max_chars if max_chars is not None else cfg.limits.text_max_chars

    if not isinstance(text, str):
        raise_app_error(
            TextTooShortError,
            f"Nội dung thông báo quá ngắn (tối thiểu {effective_min} ký tự).",
        )

    # Clean without truncating at effective_max first so we can detect over-limit inputs honestly.
    cleaned = prepare_untrusted_text(text, max_chars=effective_max + 1000)
    if len(cleaned) < effective_min:
        raise_app_error(
            TextTooShortError,
            f"Nội dung thông báo quá ngắn (tối thiểu {effective_min} ký tự).",
        )
    if len(cleaned) > effective_max:
        raise_app_error(
            TextTooLongError,
            f"Nội dung thông báo vượt quá giới hạn cho phép (tối đa {effective_max} ký tự).",
        )
    normalized = unicodedata.normalize("NFC", cleaned).strip()
    return normalized, compute_content_hash(normalized)


_LOGIN_WALL_PATTERNS = re.compile(
    r"(đăng\s+nhập\s+để\s+tiếp\s+tục|vui\s+lòng\s+đăng\s+nhập|log\s*in\s+to\s+continue|"
    r"sign\s+in\s+to\s+continue|yêu\s+cầu\s+đăng\s+nhập|bạn\s+cần\s+đăng\s+nhập)",
    re.IGNORECASE,
)

_VN_DATE_PATTERNS = (
    # e.g. "Ngày đăng: 15/11/2026", "Cập nhật: 15-11-2026"
    re.compile(
        r"(?:ngày\s+đăng|đăng\s+ngày|cập\s+nhật|ngày\s+ban\s+hành|published)"
        r"[^\d]{0,20}(?P<day>\d{1,2})[/-](?P<month>\d{1,2})[/-](?P<year>20\d{2})",
        re.IGNORECASE,
    ),
    # ISO date in text/meta: "2026-11-15"
    re.compile(r"\b(?P<year>20\d{2})-(?P<month>0[1-9]|1[0-2])-(?P<day>0[1-9]|[12]\d|3[01])\b"),
    # Standalone Vietnamese date: "ngày 15 tháng 11 năm 2026"
    re.compile(
        r"ngày\s+(?P<day>\d{1,2})\s+tháng\s+(?P<month>\d{1,2})\s+năm\s+(?P<year>20\d{2})",
        re.IGNORECASE,
    ),
)


def _try_parse_iso_or_dmy(raw: str | None) -> date | None:
    if not raw or not isinstance(raw, str):
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for pattern in _VN_DATE_PATTERNS:
        m = pattern.search(raw)
        if m:
            try:
                return date(int(m.group("year")), int(m.group("month")), int(m.group("day")))
            except ValueError:
                continue
    return None


def detect_published_date(html: str, extracted_text: str | None = None) -> date | None:
    """[pure] Detect publication date from HTML metadata, time tags, or Vietnamese date labels.

    >>> detect_published_date('<html><head><meta property="article:published_time" content="2026-11-15T08:00:00Z"></head></html>')
    datetime.date(2026, 11, 15)
    """
    if not html:
        return None

    try:
        meta = trafilatura.extract_metadata(html)
        if meta and getattr(meta, "date", None):
            parsed = _try_parse_iso_or_dmy(str(meta.date))
            if parsed is not None:
                return parsed
    except Exception:
        pass

    soup = BeautifulSoup(html, "html.parser")
    meta_Names = (
        {"property": "article:published_time"},
        {"name": "pubdate"},
        {"name": "publishdate"},
        {"name": "date"},
        {"itemprop": "datePublished"},
    )
    for attrs in meta_Names:
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            parsed = _try_parse_iso_or_dmy(str(tag.get("content")))
            if parsed is not None:
                return parsed

    for time_tag in soup.find_all("time"):
        dt_attr = time_tag.get("datetime")
        if dt_attr:
            parsed = _try_parse_iso_or_dmy(str(dt_attr))
            if parsed is not None:
                return parsed
        parsed = _try_parse_iso_or_dmy(time_tag.get_text(" ", strip=True))
        if parsed is not None:
            return parsed

    search_space = (extracted_text or "") + "\n" + soup.get_text(" ", strip=True)[:3000]
    for pattern in _VN_DATE_PATTERNS[:1]:
        m = pattern.search(search_space)
        if m:
            try:
                return date(int(m.group("year")), int(m.group("month")), int(m.group("day")))
            except ValueError:
                continue
    return None


def is_login_wall(html: str, extracted_text: str | None = None) -> bool:
    """[pure] Return True if the HTML page appears to be a login wall rather than an article.

    >>> is_login_wall('<html><body><form><input type="password" name="pw"></form><p>Vui lòng đăng nhập</p></body></html>')
    True
    """
    if not html:
        return False
    soup = BeautifulSoup(html, "html.parser")
    has_password_input = (
        soup.find("input", attrs={"type": re.compile(r"^password$", re.I)}) is not None
    )
    body_text = (extracted_text or soup.get_text(" ", strip=True)).strip()
    if has_password_input and len(body_text) < 600:
        return True
    return bool(len(body_text) < 250 and _LOGIN_WALL_PATTERNS.search(body_text))


_BOILERPLATE_TAGS = ("script", "style", "noscript", "nav", "footer", "header", "aside", "template")
_HIDDEN_LINK_STYLE = re.compile(r"\b(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)
_PRIVATE_LINK_PARAMS = frozenset(
    {
        "access_token",
        "auth",
        "email",
        "id_token",
        "key",
        "password",
        "session",
        "signature",
        "token",
    }
)


def _registration_target(href: str, article_url: str | None) -> str | None:
    """Resolve an HTML link without fetching it or rewriting its path and query."""
    if (
        not href
        or href.startswith(("#", "//"))
        or any(
            char.isspace() or char in '\\<>"' or unicodedata.category(char) in {"Cc", "Cf"}
            for char in href
        )
    ):
        return None
    try:
        raw_target = urlsplit(href)
        if raw_target.scheme and not raw_target.netloc:
            return None
        target = urljoin(article_url or "", href)
        canonicalize_url(target)
    except (ValueError, _core_errors.ValidationError):
        return None
    parts = urlsplit(target)
    host = (parts.hostname or "").rstrip(".")
    if (
        parts.username is not None
        or parts.password is not None
        or parts.port not in (None, 80, 443)
        or (":" not in host and "." not in host)
        or host.endswith((".local", ".internal", ".localhost"))
        or "%" in host
    ):
        return None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if host.rsplit(".", 1)[-1].isdigit():
            return None  # Browsers also interpret shortened and integer IPv4 hosts.
    else:
        if not address.is_global or address.is_multicast:
            return None
    for key, _ in parse_qsl(parts.query):
        lowered = key.casefold()
        if lowered in _PRIVATE_LINK_PARAMS or lowered.startswith(("entry.", "x-amz-")):
            return None
    return target


def _previous_link_text(anchor: Tag) -> str:
    """Read visible context before a generic link without borrowing a sibling's label."""
    fragments = []
    for sibling in anchor.previous_siblings:
        if isinstance(sibling, Tag) and (sibling.name == "a" or sibling.find("a")):
            break
        fragments.append(sibling.get_text(" ", strip=True))
    return " ".join(reversed(fragments))


def _html_with_registration_links(
    html: str, url: str | None, cfg: IngestionConfig
) -> tuple[str, set[str]]:
    """Expose registration targets as text beside their anchors in the original HTML."""
    if not cfg.registration_link_labels:
        return html, set()
    labels = "|".join(re.escape(label.casefold()) for label in cfg.registration_link_labels)
    pattern = re.compile(rf"(?<!\w)(?:{labels})(?!\w)")
    exclusions = tuple(label.casefold() for label in cfg.registration_link_exclusions)
    soup = BeautifulSoup(html, "html.parser")
    main = soup.find("main") or soup.find("article") or soup.find("body") or soup
    added: set[str] = set()
    for anchor in main.find_all("a", href=True):
        if any(
            node.name in _BOILERPLATE_TAGS
            or node.has_attr("hidden")
            or node.get("aria-hidden") == "true"
            or _HIDDEN_LINK_STYLE.search(str(node.get("style", "")))
            for node in (anchor, *anchor.parents)
        ):
            continue
        label = " ".join(unicodedata.normalize("NFC", anchor.get_text()).casefold().split())
        context = (
            _previous_link_text(anchor).casefold()
            if label in cfg.registration_pointer_labels
            else label
        )
        if not pattern.search(context) or any(excluded in context for excluded in exclusions):
            continue
        href = anchor.get("href")
        if not isinstance(href, str):
            continue
        target = _registration_target(href.strip(" "), url)
        if target is None or target in anchor.get_text():
            continue
        snippet = f"({target})"
        anchor.append(f" {snippet}")
        added.add(snippet)
    return (str(soup), added) if added else (html, added)


def _extract_article_text(html: str, url: str | None, min_chars: int) -> str | None:
    """Extract main article text with the existing boilerplate-stripping fallback."""
    try:
        extracted = trafilatura.extract(
            html,
            url=url,
            include_comments=False,
            include_tables=True,
            no_fallback=False,
        )
    except Exception:
        extracted = None

    if not extracted or len(extracted.strip()) < min_chars:
        soup = BeautifulSoup(html, "html.parser")
        for elem in soup.find_all(_BOILERPLATE_TAGS):
            elem.decompose()
        main = soup.find("article") or soup.find("main") or soup.find("body") or soup
        fallback = main.get_text("\n", strip=True)
        if len(fallback) > len((extracted or "").strip()):
            return fallback
    return extracted


def extract_main_content(
    html: str,
    *,
    url: str | None = None,
    max_chars: int | None = None,
) -> tuple[str | None, date | None]:
    """[pure] Extract main article text and optional publish date from HTML.

    Uses Trafilatura or BeautifulSoup fallback. Registration targets stay beside their
    anchors when the visible article passes the normal length and login-wall checks.

    >>> text, pub = extract_main_content('<html><body><article><h1>Hội thảo Khoa học 2026</h1><p>Đăng ngày 15/11/2026 tại Hội trường I cơ sở Nguyễn Văn Cừ.</p></article></body></html>')
    >>> "Hội thảo Khoa học 2026" in (text or "") and pub == date(2026, 11, 15)
    True
    """
    if not html or not html.strip():
        return None, None

    cfg = load_ingestion_config()
    limit = max_chars if max_chars is not None else cfg.limits.text_max_chars

    extracted = _extract_article_text(html, url, cfg.limits.fetched_min_chars)
    if is_login_wall(html, extracted) or not extracted:
        return None, None

    cleaned = prepare_untrusted_text(extracted, max_chars=limit)
    if not cleaned:
        return None, None

    pub_date = detect_published_date(html, cleaned)
    if len(cleaned) >= cfg.limits.fetched_min_chars:
        enriched_html, additions = _html_with_registration_links(html, url, cfg)
        if additions:
            enriched_text = _extract_article_text(enriched_html, url, cfg.limits.fetched_min_chars)
            if enriched_text:
                enriched = prepare_untrusted_text(enriched_text, max_chars=limit + 1)
                original_text = enriched
                for snippet in additions:
                    original_text = original_text.replace(snippet, "")
                # The links may change Trafilatura's article selection. Keep the original
                # extraction unless the same visible text and order survived enrichment.
                if len(enriched) <= limit and original_text.split() == cleaned.split():
                    cleaned = enriched
    return cleaned, pub_date


_FORM_DATE_LABELS = {
    ActivityField.START: "Thời gian bắt đầu",
    ActivityField.END: "Thời gian kết thúc",
    ActivityField.REGISTRATION_DEADLINE: "Hạn đăng ký",
}


def parse_form_datetime(value: str, field: ActivityField) -> tuple[datetime | None, bool]:
    """Parse user-entered local time to UTC, using IO-33 for date-only values."""
    if not value:
        return None, False
    try:
        if len(value) == 10:
            clock = time.min if field == ActivityField.START else time(23, 59)
            local = datetime.combine(date.fromisoformat(value), clock, tzinfo=LOCAL_TZ)
            return local.astimezone(UTC), False
        if len(value) < 16 or value[10] not in "T " or value[13] != ":":
            raise ValueError("Expected an ISO date and time")
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=LOCAL_TZ)
        return parsed.astimezone(UTC), True
    except (ValueError, OverflowError) as exc:
        message = f"{_FORM_DATE_LABELS[field]} không đúng định dạng."
        raise ValidationError(message, details={field.value: message}) from exc


def schedule_input(form: Mapping[str, Any], key: str, field: ActivityField) -> str:
    """Compose the separate date and optional time, accepting legacy ISO inputs too."""
    value = str(form.get(key) or "").strip()
    clock = str(form.get(f"{key}_time") or "").strip()
    if not clock:
        return value
    if not value:
        message = "Hãy chọn ngày trước khi nhập giờ."
        raise ValidationError(message, details={field.value: message})
    return f"{value}T{clock}"


def parse_activity_edit_from_form(form: Mapping[str, Any]) -> ActivityEdit:
    """Parse HTML manual activity form fields into an `ActivityEdit`."""
    kwargs: dict[str, Any] = {}
    for key in (
        "title",
        "summary",
        "organizer",
        "location_text",
        "campus_code",
        "online_platform",
        "registration_url",
        "required_evidence",
    ):
        if key in form:
            val = str(form.get(key) or "").strip()
            kwargs[key] = val or None

    if "format" in form:
        val = str(form.get("format") or "").strip()
        if val:
            try:
                kwargs["format"] = ActivityFormat(val)
            except ValueError:
                raise_app_error(
                    ValidationError,
                    "Hình thức hoạt động không hợp lệ.",
                    details={ActivityField.FORMAT.value: "Hình thức không hợp lệ."},
                )
    for key, field in (
        ("start_at", ActivityField.START),
        ("end_at", ActivityField.END),
        ("registration_deadline", ActivityField.REGISTRATION_DEADLINE),
    ):
        if value := schedule_input(form, key, field):
            parsed, has_time = parse_form_datetime(value, field)
            kwargs[key] = parsed
            if field == ActivityField.START:
                kwargs["start_has_time"] = has_time

    return ActivityEdit(**kwargs)


def preserve_activity_form_values(
    form: Mapping[str, Any],
    *,
    existing: Any | None = None,
) -> SimpleNamespace:
    """Build a template-safe namespace preserving raw submitted form values on ValidationError (#48)."""
    data: dict[str, Any] = {}
    for key in (
        "title",
        "summary",
        "organizer",
        "format",
        "location_text",
        "campus_code",
        "online_platform",
        "start_at",
        "end_at",
        "registration_deadline",
        "registration_url",
        "required_evidence",
    ):
        if key in form:
            data[key] = str(form.get(key) or "").strip()
        elif existing is not None:
            data[key] = getattr(existing, key, None)
        else:
            data[key] = None
    # Preserve the submitted precision, including a blank date paired with a time.
    for key in ("start_at", "end_at", "registration_deadline"):
        if key in form or f"{key}_time" in form:
            day, _, clock = str(form.get(key) or "").strip().replace(" ", "T").partition("T")
            data[key] = day
            data[f"{key}_time"] = str(form.get(f"{key}_time", clock) or "").strip()
    data["start_has_time"] = (
        bool(data["start_at_time"])
        if "start_at_time" in data
        else getattr(existing, "start_has_time", True)
    )
    if existing is not None and hasattr(existing, "field_sources"):
        data["field_sources"] = existing.field_sources
    return SimpleNamespace(**data)
