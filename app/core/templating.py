"""The one shared Jinja2 environment: templates directory, autoescape, CSRF token in every context.

Owner: M1 | Layer: L0 | Status: implemented (T1.5 chunk B; T1.7 chunk B: layout context for base.html)
Shared platform code (owner M1). Every module's ``web.py`` renders through ``templates``.
Contract: docs/modules/Frontend_and_User_Interface.md §5 (autoescape, no ``|safe`` on user text)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Lives in ``app/core`` (not ``app/web``) because ``app/core`` must not import upward. Template
filters (``vn_datetime``, ``field_label``, ...) and the ``regulation_footer`` global are registered on
``templates.env`` by ``app/main.py`` (``create_app``); until then ``regulation_footer()`` returns ``None``.

Every template also gets ``is_authenticated`` (the session names a user) and ``current_path`` (for the active
navigation link). Starlette lets a context processor override the route's own context, so the processors
only ever set the keys named here; a route must not pass a key of the same name.

Every template gets ``csrf_token`` (the session's token, or ``""`` when there is no valid session)
and ``csrf_field_name``. In a form: ``<input type="hidden" name="{{ csrf_field_name }}" value="{{ csrf_token }}">``.
For HTMX, ``base.html`` (T1.7) puts the header on ``<body>``:
``<body hx-headers='{{ {"X-CSRF-Token": csrf_token}|tojson }}'>``.
"""

import hashlib
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from starlette.requests import Request
from starlette.templating import Jinja2Templates

from app.core.deps import get_app_settings
from app.core.security import CSRF_FIELD_NAME, SessionData, csrf_token, read_session

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "web" / "templates"
STATIC_DIR = Path(__file__).resolve().parents[1] / "web" / "static"


@lru_cache(maxsize=256)
def _static_file_hash(rel_path: str, mtime_ns: int) -> str:
    del mtime_ns
    return hashlib.sha256((STATIC_DIR / rel_path).read_bytes()).hexdigest()[:10]


def asset_url(path: str) -> str:
    """Append a content-hash ``?v=`` query param to ``/static/...`` URLs for cache-busting."""
    if not isinstance(path, str) or not path.startswith("/static/"):
        return path
    rel = path.removeprefix("/static/").split("?", 1)[0].split("#", 1)[0]
    if not rel:
        return path
    static_root = STATIC_DIR.resolve()
    target = (STATIC_DIR / rel).resolve()
    try:
        target.relative_to(static_root)
    except ValueError:
        return path
    if not target.is_file():
        return path
    version = _static_file_hash(rel, target.stat().st_mtime_ns)
    sep = "&" if "?" in path else "?"
    return f"{path}{sep}v={version}"


def _asset_versions(directory: Path) -> dict[str, str]:
    """Fingerprint first-party styles and scripts once per process, including in production."""
    return {
        file.name: sha256(file.read_bytes()).hexdigest()[:12]
        for pattern in ("css/*.css", "js/*.js")
        for file in directory.glob(pattern)
    }


def _session_of(request: Request) -> SessionData | None:
    """Return the session of this request, or ``None`` (no cookie, forged, expired or no SECRET_KEY).

    Uses ``request.state.session`` when a route or ``require_user`` already set it (a session that was
    issued during THIS request is not in the cookie yet), else decodes the cookie. A broken configuration
    (no SECRET_KEY) gives ``None`` instead of crashing, because this also runs while an error page is rendered.
    """
    session = getattr(request.state, "session", None)
    if session is None:
        try:
            session = read_session(request, get_app_settings(request))
        except RuntimeError:
            session = None
    return session


def csrf_context(request: Request) -> dict[str, str]:
    """Template context processor: ``csrf_token`` and ``csrf_field_name`` (``""`` without a valid session)."""
    session = _session_of(request)
    return {
        "csrf_token": csrf_token(session) if session is not None else "",
        "csrf_field_name": CSRF_FIELD_NAME,
    }


def _user_initials(display_name: str | None) -> str:
    """Return 1-2 uppercase initials for the circle avatar (Vietnamese names use last 2 words)."""
    cleaned = (display_name or "").strip()
    if not cleaned:
        return ""
    if "@" in cleaned and " " not in cleaned:
        local = cleaned.split("@", 1)[0]
        letters = "".join(ch for ch in local if ch.isalnum())
        return letters[:2].upper()
    parts = [
        "".join(ch for ch in part if ch.isalnum())
        for part in cleaned.split()
        if not (part.startswith("(") and part.endswith(")"))
    ]
    parts = [part for part in parts if part]
    if not parts:
        letters = "".join(ch for ch in cleaned if ch.isalnum())
        return letters[:2].upper()
    if len(parts) >= 2:
        return (parts[-2][0] + parts[-1][0]).upper()
    return parts[0][:2].upper()


def layout_context(request: Request) -> dict[str, bool | str]:
    """Template context processor for ``base.html``: auth flags, current path and avatar identity.

    ``is_authenticated`` only says that the session names a user; the login check itself is
    ``require_user`` (a deleted or deactivated user is rejected there, not here).
    """
    session = _session_of(request)
    display_name = getattr(request.state, "user_display_name", None) or ""
    return {
        "is_authenticated": session is not None and session.user_id is not None,
        "is_admin": getattr(request.state, "user_role", None) == "admin",
        "current_path": request.url.path,
        "user_display_name": display_name,
        "user_initials": _user_initials(display_name),
    }


def _no_regulation() -> None:
    """Default for the ``regulation_footer`` global; ``app/main.py`` replaces it with the real lookup."""
    return None


templates = Jinja2Templates(
    directory=TEMPLATES_DIR, context_processors=[csrf_context, layout_context]
)
templates.env.globals.setdefault("regulation_footer", _no_regulation)
templates.env.globals["asset_versions"] = _asset_versions(TEMPLATES_DIR.parent / "static")
templates.env.globals["asset_url"] = asset_url
