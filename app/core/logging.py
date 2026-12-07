"""Logging configuration. Never log passwords, cookies, tokens, keys, prompts or busy intervals.

Owner: M1 | Layer: L0 | Status: implemented (T1.5 chunk B)
Shared platform code (owner M1). Any module may import it.
Contract: docs/01 §8 (Logging), §9 (secrets are never logged); docs/modules/M01_Platform_and_LLM_Gateway.md §8
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

How it protects secrets (defense in depth, the first line is "do not log them")
- ``RedactingFormatter`` runs ``redact()`` over the FINAL text of every record, i.e. the message
  AND the traceback (exception messages can hold input values, e.g. a pydantic error holds the
  rejected password). It masks values of sensitive keys (``password=...``, ``"token": "..."``),
  whole ``Cookie`` / ``Authorization`` headers, OAuth query parameters (``?code=...&state=...``:
  uvicorn's access log prints the OAuth callback URL) and a few secret SHAPES (Argon2 hashes,
  Fernet tokens, Google API keys and access tokens, passwords inside database URLs).
- uvicorn's own handlers are removed so its access and error logs go through the same formatter.
- Every line carries the request ID (``request_id_var``, set by the request-ID middleware).
Redaction is a safety net with false positives on purpose; it is not a licence to log secrets.
"""

import logging
import re
import sys
from contextvars import ContextVar

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"
REDACTED = "[REDACTED]"

# Whole header lines: everything after the name is masked (cookies hold several values).
_HEADER_RE = re.compile(
    r"(?im)\b(authorization|proxy-authorization|cookie|set-cookie|x-goog-api-key|x-csrf-token)"
    r"""(["']?\s*[:=]\s*)[^\r\n]*"""
)
# key=value, key: value, "key": "value", 'key': 'value'.
_KEY_VALUE_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|secret_key|client_secret|calendar_token_key|token|"
    r"access_token|refresh_token|id_token|csrf_token|api_key|apikey|cq_session|auth_code|"
    r"auth_smtp_password|current_password|password_confirmation)\b"
    r"""(["']?\s*[:=]\s*)(\[REDACTED\]|"[^"]*"|'[^']*'|[^\s,;&)}\]]+)"""
)
_DISCORD_CALLBACK_QUERY_RE = re.compile(r"(/settings/discord/callback)\?[^\s\"']*")

# Sensitive query parameters; "code", "state" and "key" only count inside a URL query.
_QUERY_RE = re.compile(
    r"(?i)(?<=[?&])(code|state|key|token|access_token|refresh_token|id_token|client_secret|"
    r"email|auth_code|password|current_password|password_confirmation)"
    r"""=(?:\[REDACTED\]|[^&\s"']*)"""
)
_BEARER_RE = re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._~+/=-]+")
_DB_URL_RE = re.compile(r"(://[^:/\s@]+:)[^@\s]+@")
_SECRET_SHAPES_RE = re.compile(
    r"\$argon2[a-z]*\$[^\s\"']+"  # Argon2 hash
    r"|\bgAAAA[A-Za-z0-9_=-]{20,}"  # Fernet token
    r"|\bAIza[0-9A-Za-z_-]{20,}"  # Google API key
    r"|\bya29\.[0-9A-Za-z_-]+"  # Google OAuth access token
)


def redact(text: str) -> str:
    """[pure] Mask secrets in ``text`` (see the module docstring for what is recognised).

    >>> redact("login failed password=hunter2 user=a")
    'login failed password=[REDACTED] user=a'
    >>> redact("GET /calendar/oauth/callback?code=4/abc&state=xyz HTTP/1.1")
    'GET /calendar/oauth/callback?code=[REDACTED]&state=[REDACTED] HTTP/1.1'
    >>> redact("nothing secret here")
    'nothing secret here'
    """
    text = _DISCORD_CALLBACK_QUERY_RE.sub(r"\1", text)
    text = _HEADER_RE.sub(rf"\1\2{REDACTED}", text)
    text = _KEY_VALUE_RE.sub(rf"\1\2{REDACTED}", text)
    text = _QUERY_RE.sub(rf"\1={REDACTED}", text)
    text = _BEARER_RE.sub(rf"\1 {REDACTED}", text)
    text = _DB_URL_RE.sub(rf"\1{REDACTED}@", text)
    return _SECRET_SHAPES_RE.sub(REDACTED, text)


class RequestIdFilter(logging.Filter):
    """Adds ``record.request_id`` (the current request's ID, or ``-`` outside a request)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get() or "-"
        return True


class RedactingFormatter(logging.Formatter):
    """Formatter that redacts the whole output, including the traceback."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


class _StdoutHandler(logging.StreamHandler):
    """Stream handler that looks ``sys.stdout`` up at every emit.

    A handler that keeps the stream it saw at creation breaks when something replaces
    ``sys.stdout`` later (pytest's capture does, per test). Same trick as the standard library's
    ``logging._StderrHandler``.
    """

    def __init__(self) -> None:
        logging.Handler.__init__(self)

    @property
    def stream(self):
        return sys.stdout


def configure_logging(level: str | int = "INFO") -> None:
    """Send all logs to stdout through the redacting formatter. Safe to call many times.

    Replaces the handler of an earlier call (no duplicates), takes over uvicorn's loggers (so
    its access log is redacted too) and keeps ``httpx`` at WARNING (its INFO lines print full
    request URLs, which can carry ``?key=...``).
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, _StdoutHandler):
            root.removeHandler(handler)
    handler = _StdoutHandler()
    handler.addFilter(RequestIdFilter())
    handler.setFormatter(RedactingFormatter(LOG_FORMAT))
    root.addHandler(handler)
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
    for name in ("httpx", "httpx2", "httpcore", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
