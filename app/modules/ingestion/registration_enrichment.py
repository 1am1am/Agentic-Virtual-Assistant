"""Read-only first-page enrichment for registration links inside announcement text.

Owner: M9 | Layer: L5 | Private to ingestion (`pipeline.py`).
Fetches public registration form/page previews (e.g., Google Forms, school signup pages) with
SSRF + robots.txt guards so AI extraction can recover event dates/locations hidden behind a link
without altering the preserved ``registration_url``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from urllib.parse import urlsplit

from app.contracts.enums import FetchStatus
from app.contracts.ingestion import FetchResult
from app.core.urls import canonicalize_url
from app.modules.ingestion import fetcher as _fetcher
from app.modules.ingestion.content import (
    IngestionConfig,
    load_ingestion_config,
)
from app.modules.quality.guardrails import prepare_untrusted_text

logger = logging.getLogger(__name__)

ENRICHMENT_HEADER = (
    "--- Nội dung trang đầu từ liên kết đăng ký "
    "(chỉ dùng bổ sung thông tin sự kiện, giữ nguyên liên kết đăng ký gốc) ---"
)

_FULL_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_TRAILING_PUNCT = ".,;:!?)]}>\"'"
_BINARY_EXTENSIONS = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".svg",
        ".pdf",
        ".zip",
        ".rar",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".mp4",
    }
)


def _host_matches(host: str, domains: tuple[str, ...]) -> bool:
    normalized = host.strip().lower()
    bare = normalized[4:] if normalized.startswith("www.") else normalized
    return any(
        normalized == domain
        or normalized.endswith(f".{domain}")
        or bare == domain
        or bare.endswith(f".{domain}")
        for domain in domains
    )


def _is_eligible_url(url: str, *, source_canon: str | None, cfg: IngestionConfig) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if _host_matches(host, cfg.unsupported_domains):
        return False
    path_lower = (parsed.path or "").lower()
    if any(path_lower.endswith(ext) for ext in _BINARY_EXTENSIONS):
        return False
    if host == "docs.google.com" and not path_lower.startswith("/forms/"):
        return False
    if source_canon is not None:
        try:
            if canonicalize_url(url) == source_canon:
                return False
        except Exception:
            pass
    return True


def _bare_preferred_regex(hosts: tuple[str, ...]) -> re.Pattern[str] | None:
    if not hosts:
        return None
    escaped = "|".join(re.escape(h) for h in sorted(hosts, key=len, reverse=True))
    return re.compile(
        rf"(?<![:/\w])(?:{escaped})/[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+",
        re.IGNORECASE,
    )


def find_registration_urls(
    raw_text: str,
    *,
    source_url: str | None = None,
    cfg: IngestionConfig | None = None,
) -> list[str]:
    """[pure] Return ranked, deduplicated candidate registration URLs from ``raw_text``."""
    if not raw_text:
        return []
    config = cfg or load_ingestion_config()
    max_links = config.registration_enrichment.max_links
    if not config.registration_enrichment.enabled or max_links <= 0:
        return []

    source_canon: str | None = None
    if source_url:
        try:
            source_canon = canonicalize_url(source_url)
        except Exception:
            source_canon = None

    raw_matches: list[tuple[int, str]] = []
    occupied_spans: list[tuple[int, int]] = []
    for match in _FULL_URL_RE.finditer(raw_text):
        cleaned = match.group(0).rstrip(_TRAILING_PUNCT)
        if cleaned:
            raw_matches.append((match.start(), cleaned))
            occupied_spans.append((match.start(), match.end()))

    bare_re = _bare_preferred_regex(config.registration_enrichment.preferred_hosts)
    if bare_re is not None:
        for match in bare_re.finditer(raw_text):
            if any(start <= match.start() < end for start, end in occupied_spans):
                continue
            cleaned = match.group(0).rstrip(_TRAILING_PUNCT)
            if cleaned:
                raw_matches.append((match.start(), f"https://{cleaned}"))

    labels = list(config.registration_link_labels) + ["form"]
    label_pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(label.casefold()) for label in labels) + r")(?!\w)"
    )
    exclusions = tuple(label.casefold() for label in config.registration_link_exclusions)
    preferred_hosts = config.registration_enrichment.preferred_hosts

    ranked: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for pos, url in sorted(raw_matches, key=lambda item: item[0]):
        if url in seen or not _is_eligible_url(url, source_canon=source_canon, cfg=config):
            continue
        window_start = max(0, pos - 100)
        line_start = raw_text.rfind("\n", window_start, pos)
        prefix_same_line = raw_text[(line_start + 1 if line_start >= 0 else window_start) : pos]
        if any(excl in prefix_same_line.casefold() for excl in exclusions):
            continue

        host = (urlsplit(url).hostname or "").lower()
        has_label = bool(label_pattern.search(prefix_same_line.casefold()))
        is_preferred = _host_matches(host, preferred_hosts)
        if has_label:
            priority = 1
        elif is_preferred:
            priority = 2
        else:
            continue

        seen.add(url)
        ranked.append((priority, pos, url))

    ranked.sort(key=lambda item: (item[0], item[1]))
    return [url for _, _, url in ranked[:max_links]]


def enrich_text_with_registration_page(
    raw_text: str,
    *,
    source_url: str | None = None,
    fetch_fn: Callable[[str], FetchResult] | None = None,
    cfg: IngestionConfig | None = None,
) -> str:
    """Append read-only first-page content of a registration link when safely readable."""
    if not raw_text:
        return raw_text
    config = cfg or load_ingestion_config()
    enrich_cfg = config.registration_enrichment
    if not enrich_cfg.enabled or enrich_cfg.max_links <= 0 or enrich_cfg.max_chars <= 0:
        return raw_text
    if ENRICHMENT_HEADER in raw_text:
        return raw_text

    urls = find_registration_urls(raw_text, source_url=source_url, cfg=config)
    if not urls:
        return raw_text

    budget = config.limits.text_max_chars - len(raw_text) - len(ENRICHMENT_HEADER) - 4
    if budget < config.limits.fetched_min_chars:
        return raw_text

    getter = fetch_fn or _fetcher.fetch_url
    snippets: list[str] = []
    remaining = budget
    for url in urls:
        if remaining <= 0:
            break
        try:
            res = getter(url)
        except Exception as exc:
            logger.warning("registration link fetch failed (%s): %s", url, type(exc).__name__)
            continue
        if res.status != FetchStatus.OK or not res.text:
            continue
        cap = min(enrich_cfg.max_chars, remaining)
        cleaned = prepare_untrusted_text(res.text, max_chars=cap)
        if not cleaned or not cleaned.strip():
            continue
        snippets.append(cleaned.strip())
        remaining -= len(cleaned) + 2

    if not snippets:
        return raw_text

    joined = "\n\n".join(snippets)
    return f"{raw_text}\n\n{ENRICHMENT_HEADER}\n{joined}"
