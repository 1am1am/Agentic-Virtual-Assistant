"""FastAPI dependencies: get_db, require_user (docs/03 §4.1).

Owner: M1 | Layer: L0 | Status: implemented (T1.5 chunk B: get_db, require_user, csrf_protect)
Shared platform code (owner M1). Any module may import it.
Contract: docs/03 §4.1; docs/handoff/Module_IO_Rules.md §3, §10.1 (IO-06, IO-44, IO-65)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Three dependencies
- ``get_db``: one session per request; commit when the route returns, roll back when it raises,
  always close. Routes that must be sure the data is stored BEFORE the response leaves (login,
  register) call ``db.commit()`` themselves: newer FastAPI versions may run the code after
  ``yield`` once the response has been sent (verify with the FastAPI docs, "dependencies with yield").
- ``require_user``: the logged-in ``CurrentUser`` or ``UnauthenticatedError``. The error handler
  (``core.middleware``) turns that into 303 to ``/login`` (HTML) or ``HX-Redirect`` (HTMX), with a
  validated ``next`` (IO §14.3). It opens its OWN short read-only session because the contract
  signature has no ``db`` parameter. ``main.py`` attaches it to every module router.
- ``csrf_protect``: attached to the whole app; checks every POST/PUT/PATCH/DELETE (IO-65).
"""

import inspect
from collections.abc import Callable, Iterator
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.contracts.common import CurrentUser
from app.core.accounts import session_is_active
from app.core.errors import AppError, UnauthenticatedError, ValidationError
from app.core.security import CSRF_FIELD_NAME, CSRF_HEADER_NAME, read_session, verify_csrf
from app.db import get_session_factory
from app.models.platform import User

CSRF_FAILED_VI = "Phiên làm việc không hợp lệ hoặc đã hết hạn. Vui lòng tải lại trang rồi thử lại."

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
_FORM_CONTENT_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")


def get_app_settings(request: Request) -> Settings:
    """Return the settings ``create_app`` stored on the app (tests pass their own), else the global."""
    return getattr(request.app.state, "settings", None) or get_settings()


def get_db() -> Iterator[Session]:
    """[dependency] Yield a session; commit on success, roll back on error, always close."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def require_user(request: Request) -> CurrentUser:
    """[dependency] Return the logged-in user, or raise ``UnauthenticatedError``.

    Unauthenticated when: no cookie, a forged or expired cookie, an anonymous session, a user that
    no longer exists, or a deactivated user (``is_active`` false). Stores the session on
    ``request.state.session`` so templates can print the CSRF token without decoding it again.
    """
    session = read_session(request, get_app_settings(request))
    if session is None or session.user_id is None:
        raise UnauthenticatedError()
    with get_session_factory()() as db:
        user = db.get(User, session.user_id)
        if user is None or not session_is_active(db, session, user):
            raise UnauthenticatedError()
        current = CurrentUser(id=user.id, email=user.email, display_name=user.display_name)
        user_role = user.role
        request.state.account_created_at = user.created_at
    request.state.session = session
    request.state.user_role = user_role
    request.state.user_display_name = current.display_name or current.email
    return current


def require_admin(
    request: Request,
    current: CurrentUser = Depends(require_user),
) -> CurrentUser:
    """[dependency] Require an authenticated user with ``role == 'admin'`` (403 otherwise)."""
    role = getattr(request.state, "user_role", None)
    if role is None:
        with get_session_factory()() as db:
            user = db.get(User, current.id)
            role = user.role if user is not None else "user"
        request.state.user_role = role
    if role != "admin":
        raise AppError(
            "forbidden",
            "Bạn không có quyền truy cập khu vực quản trị.",
            status=403,
        )
    return current


def _call_user_override(override: Callable[..., Any], request: Request) -> Any:
    """Invoke a ``require_user`` override with ``request`` when it accepts one, else 0 args."""
    sig = inspect.signature(override)
    params = list(sig.parameters.values())
    positional = [
        p
        for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    needs_request = (
        any(p.name == "request" for p in positional)
        or any(p.default is inspect.Parameter.empty for p in positional)
        or (not positional and any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params))
    )
    if needs_request:
        return override(request)
    return override()


def optional_user(request: Request) -> CurrentUser | None:
    """[dependency] Return the logged-in user, or ``None`` when unauthenticated.

    Honours ``app.dependency_overrides[require_user]`` so tests that authenticate via
    overriding ``require_user`` behave identically on public/optional-auth routes.
    """
    override = request.app.dependency_overrides.get(require_user)
    try:
        if override is not None:
            return _call_user_override(override, request)
        return require_user(request)
    except UnauthenticatedError:
        return None


async def csrf_protect(request: Request) -> None:
    """[dependency] Reject an unsafe request whose CSRF token is missing or wrong (IO-65).

    - GET, HEAD, OPTIONS, TRACE are not checked.
    - No valid session at all (no cookie, expired, forged) raises ``UnauthenticatedError``: the
      user is sent to ``/login`` (HTMX: ``HX-Redirect``), which is the right answer to "session
      expired" (Frontend doc §8).
    - The token comes from the ``X-CSRF-Token`` header (HTMX), else from the ``csrf_token`` form
      field (only for form content types; JSON bodies are not read, so they need the header).
    - A wrong or missing token raises ``ValidationError`` (422): IO §8.1 has no CSRF-specific code.
    Starlette caches the parsed form on the request, so ``Form(...)`` parameters of the route still
    work after this dependency has read the form.
    """
    if request.method in _SAFE_METHODS:
        return
    # Only the registered Discord webhook authenticates by Ed25519 in place of a browser session.
    discord_endpoint = getattr(request.app.state, "discord_interactions_endpoint", None)
    if discord_endpoint is not None and request.scope.get("endpoint") is discord_endpoint:
        return
    # Plan 4B: machine endpoints that authenticate by HMAC (registered by their module's configure).
    if request.scope.get("endpoint") in getattr(request.app.state, "csrf_exempt_endpoints", ()):
        return
    session = read_session(request, get_app_settings(request))
    if session is None:
        raise UnauthenticatedError()
    submitted = request.headers.get(CSRF_HEADER_NAME)
    if not submitted and request.headers.get("content-type", "").lower().startswith(
        _FORM_CONTENT_TYPES
    ):
        form = await request.form()
        value = form.get(CSRF_FIELD_NAME)
        submitted = value if isinstance(value, str) else None
    if not verify_csrf(session, submitted):
        raise ValidationError(CSRF_FAILED_VI, details={CSRF_FIELD_NAME: CSRF_FAILED_VI})
