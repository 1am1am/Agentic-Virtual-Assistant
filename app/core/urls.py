"""canonicalize_url (the ONLY URL canonicalizer), activity_url, safe_next.

Owner: M1 | Layer: L0 | Status: implemented (T1.4; T1.13: safe_next list extended, CR-40, contract 1.3.2)
Shared platform code (owner M1). Any module may import it.
Contract: docs/03 §4.1; docs/handoff/Module_IO_Rules.md §10.1, §14.3
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

All three functions are ``[pure]``. ``activity_url`` reads the process-wide cached settings
(``PUBLIC_BASE_URL``) because its contract signature has no base-URL parameter.
"""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from app.config import get_settings
from app.core.errors import ValidationError

_DEFAULT_PORTS = {"http": 80, "https": 443}
_TRACKING_PARAMS = frozenset({"fbclid", "gclid"})
_UTM_PREFIX = "utm_"

# docs/handoff/Module_IO_Rules.md §14.3 (CR-40, contract 1.3.2). "/" is matched exactly.
# A segment prefix matches the path itself or anything below it ("/calendar" and "/calendar/x",
# never "/calendarevil"). A plain prefix ends with "/" and needs something after it: these routes
# take an id, so the bare "/confirm" is not a useful place to return to.
_NEXT_SEGMENT_PREFIXES = (
    "/onboarding",
    "/calendar",
    "/tracker",
    "/recommendations",
    "/dashboard",
    "/tasks",
    "/profile",
    "/submit",
    "/regulation",
    "/notifications",
    "/activities",
)
_NEXT_PLAIN_PREFIXES = ("/submissions/", "/confirm/", "/reports/")
_URL_MESSAGE_VI = "Đường dẫn không hợp lệ. Hãy nhập địa chỉ bắt đầu bằng http:// hoặc https://."


def _invalid_url() -> ValidationError:
    return ValidationError(details={"url": _URL_MESSAGE_VI})


def _is_tracking_param(key: str) -> bool:
    lowered = key.lower()
    return lowered.startswith(_UTM_PREFIX) or lowered in _TRACKING_PARAMS


def canonicalize_url(url: str) -> str:
    """Return the canonical form of an http(s) URL; the key for duplicate detection.

    [pure] Lowercases scheme and host; drops the default port (80/443), the fragment, ``utm_*``
    (any case), ``fbclid`` and ``gclid``; sorts the remaining query parameters; drops a trailing
    ``/`` except for the root path (an empty path becomes ``/``). Userinfo and percent-encoding
    of the path are kept as given. Query values are re-encoded, so the result is stable:
    ``canonicalize_url(canonicalize_url(x)) == canonicalize_url(x)``.
    Raises ``ValidationError`` (details key ``url``) for empty input, whitespace or control
    characters, a scheme other than http/https, a missing host or a bad port. It does NOT block
    private addresses (SSRF protection belongs to M9).

    >>> canonicalize_url("HTTPS://Example.com:443/a/?b=2&utm_source=x&a=1#top")
    'https://example.com/a?a=1&b=2'
    >>> canonicalize_url("http://example.com")
    'http://example.com/'
    """
    text = url.strip()
    if not text or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise _invalid_url()
    try:
        parts = urlsplit(text)
        port = parts.port
        hostname = parts.hostname
    except ValueError:
        raise _invalid_url() from None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not hostname:
        raise _invalid_url()

    host = f"[{hostname}]" if ":" in hostname else hostname  # IPv6 literal
    userinfo, at, _ = parts.netloc.rpartition("@")
    netloc = f"{userinfo}{at}{host}"
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"

    path = parts.path.rstrip("/") or "/"
    pairs = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not _is_tracking_param(key)
    ]
    query = urlencode(sorted(pairs))
    return urlunsplit((scheme, netloc, path, query, ""))


def activity_url(activity_id: UUID) -> str:
    """Return the absolute link to an activity page: ``PUBLIC_BASE_URL/activities/<id>``.

    [pure] A trailing ``/`` on the configured base is ignored.

    >>> from uuid import UUID
    >>> activity_url(UUID(int=1)).endswith("/activities/00000000-0000-0000-0000-000000000001")
    True
    """
    base = get_settings().public_base_url.rstrip("/")
    return f"{base}/activities/{activity_id}"


def _has_forbidden_char(path: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in path)


def safe_next(path: str | None, default: str) -> str:
    """Return ``path`` if it is a safe internal return path, else ``default`` (open-redirect guard).

    [pure] Accepted: a path starting with a single ``/`` (query string and fragment allowed) whose
    path part is ``/``; or ``/onboarding``, ``/calendar``, ``/tracker``, ``/recommendations``,
    ``/dashboard``, ``/tasks``, ``/profile``, ``/submit``, ``/regulation``, ``/notifications``,
    ``/activities`` (each itself or anything below it); or starts with ``/submissions/``,
    ``/confirm/`` or ``/reports/``. Rejected: ``None``, empty, ``//host``, absolute URLs,
    backslashes, control characters, ``.``/``..`` segments and encoded dots, slashes or
    backslashes (``%2e``, ``%2f``, ``%5c``). ``default`` is returned as given.

    >>> safe_next("/calendar?x=1", "/")
    '/calendar?x=1'
    >>> safe_next("/dashboard?x=1", "/")
    '/dashboard?x=1'
    >>> safe_next("/dashboardevil", "/")
    '/'
    >>> safe_next("//evil.com", "/")
    '/'
    >>> safe_next("https://evil.com", "/onboarding")
    '/onboarding'
    """
    if not path or not path.startswith("/") or path.startswith("//") or _has_forbidden_char(path):
        return default
    try:
        parts = urlsplit(path)
    except ValueError:
        return default
    if parts.scheme or parts.netloc:
        return default
    url_path = parts.path
    lowered = url_path.lower()
    if any(token in lowered for token in ("%2e", "%2f", "%5c")):
        return default
    if any(segment in (".", "..") for segment in url_path.split("/")):
        return default
    if url_path == "/":
        return path
    for prefix in _NEXT_SEGMENT_PREFIXES:
        if url_path == prefix or url_path.startswith(prefix + "/"):
            return path
    if url_path.startswith(_NEXT_PLAIN_PREFIXES):
        return path
    return default
