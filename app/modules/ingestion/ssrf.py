"""SSRF guard and URL validation (spec §6.6.1, docs/modules/M09 §7, §9).

Owner: M9 | Layer: L5 | Status: implemented (T9.2)
Private to this module: other modules must not import it.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.parse
from collections.abc import Callable, Sequence

import app.core.errors as _core_errors
import app.core.urls as _core_urls
from app.modules.ingestion.content import (
    _FallbackAppError,
    load_ingestion_config,
    raise_app_error,
)


class _FallbackBlockedUrlError(_FallbackAppError):
    code = "BLOCKED_URL"
    default_status = 422


class _FallbackUnsupportedSourceError(_FallbackAppError):
    code = "UNSUPPORTED_SOURCE"
    default_status = 422


BlockedUrlError: type[Exception] = getattr(
    _core_errors, "BlockedUrlError", _FallbackBlockedUrlError
)
UnsupportedSourceError: type[Exception] = getattr(
    _core_errors, "UnsupportedSourceError", _FallbackUnsupportedSourceError
)

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_ALLOWED_PORTS = frozenset({None, 80, 443})
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_TRACKING_QUERY_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "mc_cid",
        "mc_eid",
    }
)


def _fallback_canonicalize_url(url: str) -> str:
    """Deterministic URL canonicalizer used until M1's app.core.urls is implemented (T1.4)."""
    if not isinstance(url, str):
        raise_app_error(BlockedUrlError, "Đường dẫn không hợp lệ.")
    cleaned = url.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned) or "\\" in cleaned:
        raise_app_error(BlockedUrlError, "Đường dẫn không hợp lệ.")
    try:
        parts = urllib.parse.urlsplit(cleaned)
    except ValueError:
        raise_app_error(BlockedUrlError, "Đường dẫn không hợp lệ.")

    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES or not parts.netloc:
        raise_app_error(
            BlockedUrlError,
            "Chỉ hỗ trợ đường dẫn http:// hoặc https:// công khai.",
        )
    try:
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        raise_app_error(BlockedUrlError, "Đường dẫn có cổng hoặc tên miền không hợp lệ.")
    if not hostname:
        raise_app_error(BlockedUrlError, "Đường dẫn thiếu tên miền.")

    host_lower = hostname.lower().rstrip(".")
    if ":" in host_lower and not host_lower.startswith("["):
        netloc = f"[{host_lower}]"
    else:
        netloc = host_lower
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{netloc}:{port}"

    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    query_pairs = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_QUERY_PARAMS
    ]
    query_pairs.sort()
    query = urllib.parse.urlencode(query_pairs, doseq=True)
    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def canonicalize_input_url(url: str) -> str:
    """Canonicalize a URL using M1's `app.core.urls.canonicalize_url` (IO rules §10.1)."""
    core_fn = getattr(_core_urls, "canonicalize_url", None)
    if callable(core_fn):
        try:
            return str(core_fn(url))
        except Exception as exc:
            raise_app_error(
                BlockedUrlError,
                getattr(exc, "message_vi", "Đường dẫn không hợp lệ."),
            )
    return _fallback_canonicalize_url(url)


def match_unsupported_domain(
    hostname: str,
    unsupported_domains: Sequence[str] | None = None,
) -> str | None:
    """[pure] Return the matched unsupported base domain if `hostname` belongs to it, else None.

    >>> match_unsupported_domain("www.facebook.com")
    'facebook.com'
    >>> match_unsupported_domain("fit.hcmus.edu.vn") is None
    True
    """
    host = hostname.strip().lower().rstrip(".")
    if not host:
        return None
    domains = (
        tuple(d.lower().strip() for d in unsupported_domains)
        if unsupported_domains is not None
        else load_ingestion_config().unsupported_domains
    )
    for domain in domains:
        if host == domain or host.endswith(f".{domain}"):
            return domain
    return None


def is_ip_blocked(ip_raw: str) -> bool:
    """[pure] Return True if the IPv4/IPv6 address is private, loopback, link-local, reserved or non-global.

    >>> is_ip_blocked("127.0.0.1")
    True
    >>> is_ip_blocked("10.0.0.1")
    True
    >>> is_ip_blocked("192.168.1.1")
    True
    >>> is_ip_blocked("169.254.169.254")
    True
    >>> is_ip_blocked("::1")
    True
    >>> is_ip_blocked("::ffff:127.0.0.1")
    True
    >>> is_ip_blocked("8.8.8.8")
    False
    """
    cleaned = ip_raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if "%" in cleaned:
        # Zone index on link-local IPv6 (e.g. fe80::1%eth0) is always non-public.
        return True
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return True

    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    ):
        return True

    return bool(isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT_NET)


def default_dns_resolver(hostname: str) -> list[str]:
    """Resolve `hostname` to all IPv4 and IPv6 addresses via `socket.getaddrinfo`."""
    infos = socket.getaddrinfo(hostname, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and isinstance(sockaddr[0], str):
            ips.append(sockaddr[0])
    return ips


def validate_url_for_fetch(
    url: str,
    *,
    resolver: Callable[[str], Sequence[str]] | None = None,
    unsupported_domains: Sequence[str] | None = None,
) -> str:
    """Validate and canonicalize a URL for server-side fetching.

    - Rejects non-http(s) schemes (`file://`, `ftp://`, `javascript:`, etc.) with `BlockedUrlError`.
    - Rejects non-standard ports (only 80 and 443 are permitted) with `BlockedUrlError`.
    - Rejects unsupported domains (Facebook, Zalo, etc.) with `UnsupportedSourceError`.
    - Resolves DNS and blocks any private, loopback, link-local, multicast or reserved IPv4/IPv6
      with `BlockedUrlError`.
    """
    if not isinstance(url, str) or not url.strip():
        raise_app_error(BlockedUrlError, "Đường dẫn không hợp lệ.")
    raw = url.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw) or "\\" in raw:
        raise_app_error(BlockedUrlError, "Đường dẫn chứa ký tự không hợp lệ.")

    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        raise_app_error(BlockedUrlError, "Đường dẫn không hợp lệ.")

    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise_app_error(
            BlockedUrlError,
            "Chỉ hỗ trợ đường dẫn http:// hoặc https:// công khai.",
        )

    if parsed.username is not None or parsed.password is not None:
        raise_app_error(BlockedUrlError, "Đường dẫn không được chứa thông tin xác thực.")

    try:
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise_app_error(BlockedUrlError, "Đường dẫn có cổng hoặc tên miền không hợp lệ.")

    if not hostname:
        raise_app_error(BlockedUrlError, "Đường dẫn thiếu tên miền.")

    if port not in _ALLOWED_PORTS:
        raise_app_error(
            BlockedUrlError,
            "Cổng kết nối không được phép (chỉ hỗ trợ cổng 80 và 443).",
        )

    host_clean = hostname.strip().lower().rstrip(".")
    if host_clean in ("localhost", "localhost.localdomain") or host_clean.endswith(
        (".local", ".internal", ".localhost")
    ):
        raise_app_error(
            BlockedUrlError,
            "Đường dẫn trỏ tới máy cục bộ hoặc mạng nội bộ bị chặn.",
        )

    matched_unsupported = match_unsupported_domain(host_clean, unsupported_domains)
    if matched_unsupported is not None:
        raise_app_error(
            UnsupportedSourceError,
            "Trang này (Facebook/Zalo/…) không hỗ trợ đọc tự động. Hãy dán nội dung thông báo.",
        )

    # Check if hostname is already an IP literal
    try:
        ipaddress.ip_address(host_clean)
        is_literal_ip = True
    except ValueError:
        is_literal_ip = False

    if is_literal_ip:
        if is_ip_blocked(host_clean):
            raise_app_error(
                BlockedUrlError,
                "Địa chỉ IP nội bộ hoặc đặc biệt bị chặn để bảo mật (SSRF).",
            )
    else:
        resolve_fn = resolver or default_dns_resolver
        try:
            resolved_ips = list(resolve_fn(host_clean))
        except OSError:
            raise_app_error(
                BlockedUrlError,
                "Không thể phân giải tên miền của đường dẫn này.",
            )
        if not resolved_ips:
            raise_app_error(
                BlockedUrlError,
                "Không thể phân giải địa chỉ IP cho tên miền này.",
            )
        for ip_str in resolved_ips:
            if is_ip_blocked(ip_str):
                raise_app_error(
                    BlockedUrlError,
                    "Tên miền phân giải ra địa chỉ IP nội bộ bị chặn (SSRF).",
                )

    return canonicalize_input_url(raw)
