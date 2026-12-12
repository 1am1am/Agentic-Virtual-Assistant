"""Request ID, localhost redirect (127.0.0.1 -> localhost), error rendering.

Owner: M1 | Layer: L0 | Status: implemented (T1.5 chunk B)
Shared platform code (owner M1). Any module may import it.
Contract: docs/01 §8 (Errors: ``X-Request-ID`` on every response); docs/modules/M01_Platform_and_LLM_Gateway.md §8; docs/handoff/Module_IO_Rules.md §8, §14.3
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Pieces
- ``RequestContextMiddleware`` (pure ASGI): makes a NEW request ID per request (an incoming
  ``X-Request-ID`` is ignored, so nobody can spoof or inject into logs), stores it in
  ``scope["state"]`` and ``request_id_var`` (log lines), and adds the ``X-Request-ID`` response header.
- ``LocalhostRedirectMiddleware`` (pure ASGI): ``Host: 127.0.0.1[:port]`` gets a 307 to the same
  URL on ``localhost``, because the cookie and the Google OAuth redirect URI must use one host.
  ``/health`` is exempt so a container health check on 127.0.0.1 keeps working.
- ``register_error_handlers(app)``: one place that turns errors into responses.
  * ``UnauthenticatedError`` -> 303 to ``/login`` (HTML) or 200 + ``HX-Redirect`` (HTMX), with the
    page the user came from as ``next`` when ``safe_next`` accepts it (option B of IO §14.3).
  * any other ``AppError`` -> ``error.html`` (a fragment for HTMX) with ``message_vi``, its details
    and the request ID, using the error's status.
  * unknown path (404), wrong method (405): same page with a Vietnamese message.
  * request validation errors: 422 that lists only the FIELD NAMES, never the submitted values
    (FastAPI's default body would echo a rejected password).
  * any other exception: a generic 500 page; the exception text is never shown to the user.
Order matters: ``app.add_middleware`` makes the LAST added the OUTERMOST, so ``create_app`` adds the
localhost redirect first and the request-ID middleware last. Starlette's own 500 handler sits
outside both, which is why the 500 handler sets the ID header itself.
"""

import logging
from urllib.parse import quote, urlsplit
from uuid import uuid4

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import AppError, NotFoundError, UnauthenticatedError, ValidationError
from app.core.logging import request_id_var
from app.core.templating import templates
from app.core.urls import safe_next

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"
LOGIN_PATH = "/login"
LOCAL_HOST = "localhost"
_HEALTH_PATH = "/health"
_METHOD_NOT_ALLOWED_VI = "Thao tác này không được hỗ trợ cho trang này."
_FIELD_INVALID_VI = "Giá trị này còn thiếu hoặc không hợp lệ."


# ---------------------------------------------------------------------------- middleware


class RequestContextMiddleware:
    """Pure ASGI middleware: request ID in the scope, the log context and the response header."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_var.set(request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                path = scope.get("path", "")
                if path.startswith("/static/"):
                    query = scope.get("query_string", b"")
                    if b"v=" in query:
                        headers.setdefault("cache-control", "public, max-age=31536000, immutable")
                    else:
                        headers.setdefault("cache-control", "no-cache, must-revalidate")
                elif headers.get("content-type", "").startswith("text/html"):
                    headers.setdefault("cache-control", "no-cache, must-revalidate")
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            request_id_var.reset(token)


class LocalhostRedirectMiddleware:
    """Pure ASGI middleware: ``127.0.0.1`` -> ``localhost`` (307, keeps method, path and query)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") != _HEALTH_PATH:
            host, _, port = Headers(scope=scope).get("host", "").partition(":")
            if host == "127.0.0.1":
                location = _localhost_url(scope, port)
                await RedirectResponse(location, status_code=307)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _localhost_url(scope: Scope, port: str) -> str:
    """Build the ``localhost`` URL for the request in ``scope`` (the host is fixed, never echoed)."""
    scheme = scope.get("scheme", "http")
    authority = f"{LOCAL_HOST}:{port}" if port.isdigit() else LOCAL_HOST
    raw_path = scope.get("raw_path")
    path = raw_path.decode("latin-1") if raw_path else quote(scope.get("path", "/"))
    query = scope.get("query_string", b"").decode("latin-1")
    return f"{scheme}://{authority}{path}" + (f"?{query}" if query else "")


# -------------------------------------------------------------------------------- helpers


def is_htmx(request: Request) -> bool:
    """True for a request sent by HTMX (it sets ``HX-Request: true``)."""
    return request.headers.get("hx-request", "").lower() == "true"


def request_id_of(request: Request) -> str:
    """The request ID set by ``RequestContextMiddleware`` (``-`` if the middleware did not run)."""
    return getattr(request.state, "request_id", "-")


def _return_path(request: Request) -> str | None:
    """The page to come back to after login: a GET's own URL, or an HTMX request's current page.

    Only what ``safe_next`` accepts (IO §14.3); anything else, and every non-GET non-HTMX request
    (a POST cannot be replayed with a redirect), gives None.
    """
    if is_htmx(request):
        current = request.headers.get("hx-current-url")
        if not current:
            return None
        try:
            parts = urlsplit(current)
        except ValueError:
            return None
        candidate = parts.path + (f"?{parts.query}" if parts.query else "")
    elif request.method == "GET":
        candidate = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    else:
        return None
    return safe_next(candidate, "") or None


def login_url(next_path: str | None) -> str:
    """``/login`` or ``/login?next=<percent-encoded path>``.

    >>> login_url(None), login_url("/tracker?a=1")
    ('/login', '/login?next=%2Ftracker%3Fa%3D1')
    """
    if not next_path:
        return LOGIN_PATH
    return f"{LOGIN_PATH}?next={quote(next_path, safe='')}"


def login_redirect_response(request: Request) -> Response:
    """303 to the login page, or 200 + ``HX-Redirect`` for HTMX (a 3xx would be followed by XHR)."""
    target = login_url(_return_path(request))
    if is_htmx(request):
        return Response(status_code=200, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


def render_error(
    request: Request, *, status: int, message_vi: str, details: dict[str, str] | None = None
) -> Response:
    """Render ``error.html`` (a fragment for HTMX) with the message, details and request ID."""
    context = {
        "fragment": is_htmx(request),
        "status": status,
        "message_vi": message_vi,
        "details": list(details.values()) if details else [],
        "request_id": request_id_of(request),
    }
    return templates.TemplateResponse(
        request,
        "error.html",
        context,
        status_code=status,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


# ----------------------------------------------------------------------- error handlers


async def _handle_app_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, AppError)
    if exc.code == UnauthenticatedError.CODE:
        return login_redirect_response(request)
    return render_error(request, status=exc.status, message_vi=exc.message_vi, details=exc.details)


async def _handle_http_exception(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code == 404:
        message = NotFoundError.DEFAULT_MESSAGE_VI
    elif exc.status_code == 405:
        message = _METHOD_NOT_ALLOWED_VI
    else:
        message = AppError.DEFAULT_MESSAGE_VI
    response = render_error(request, status=exc.status_code, message_vi=message)
    for name, value in (exc.headers or {}).items():  # e.g. "Allow" on a 405
        response.headers[name] = value
    return response


async def _handle_validation_error(request: Request, exc: Exception) -> Response:
    """422 with the names of the bad fields only. The submitted values are never echoed."""
    assert isinstance(exc, RequestValidationError)
    details = {
        str(error["loc"][-1]) if error.get("loc") else "body": _FIELD_INVALID_VI
        for error in exc.errors()
    }
    return render_error(
        request, status=422, message_vi=ValidationError.DEFAULT_MESSAGE_VI, details=details
    )


async def _handle_unexpected(request: Request, exc: Exception) -> Response:
    """Generic 500. Runs outside RequestContextMiddleware, so it sets the ID header itself."""
    request_id = request_id_of(request)
    token = request_id_var.set(request_id)
    try:
        # Class name only: the exception text may hold user input. The server's own
        # "Exception in ASGI application" traceback (redacted by the log formatter) has the rest.
        logger.error("unhandled error: request_id=%s error=%s", request_id, type(exc).__name__)
    finally:
        request_id_var.reset(token)
    response = render_error(request, status=500, message_vi=AppError.DEFAULT_MESSAGE_VI)
    response.headers[REQUEST_ID_HEADER] = request_id
    return response


def register_error_handlers(app: FastAPI) -> None:
    """Install the handlers described in the module docstring on ``app``."""
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, _handle_unexpected)
