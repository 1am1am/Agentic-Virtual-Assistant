"""Routes /login, /register, /logout, /health, /dev/llm-logs.

Owner: M1 | Layer: L0 | Status: partial (T1.5 chunk C: /login, /register, /logout; /health is in app/main.py; /dev/llm-logs comes with T1.6; bug bash #13: register lands on /onboarding)
Shared platform code (owner M1). Any module may import it.
Contract: docs/03 §8 (HTML routes); docs/handoff/Module_IO_Rules.md IO-16, §14.1, §14.3, IO-65; docs/modules/M01_Platform_and_LLM_Gateway.md §7
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Behaviour
- Register: email lowercased and stripped, password 8 to 128 characters, optional display name.
  A duplicate email is a field error (422), found through the UNIQUE constraint inside a SAVEPOINT,
  so two simultaneous registrations cannot both succeed. Success logs the user in (new session).
- Login: unknown email, wrong password, deactivated account and an absurdly long password all give
  the same 422 text and take about the same time (``dummy_verify``). 5 consecutive wrong passwords
  lock the account 15 minutes: that attempt and every attempt during the lock raise
  ``RateLimitedError`` (429). The counter is committed BEFORE raising, because ``get_db`` rolls the
  transaction back on an error. Success resets the counter, re-hashes an outdated hash, and starts a
  NEW session (new CSRF token).
- Redirect after login: ``safe_next(next, "/")`` (option B of IO §14.3; the home route of M7 decides
  about onboarding, IO-16). Redirect after register: ``safe_next(next, "/onboarding")``, because a
  brand-new account is never onboarded (bug bash #13, decision 2026-11-26); a safe ``next`` still
  wins. ``app/core`` imports no module: the path is a constant. HTMX requests get ``HX-Redirect``
  instead of a 303.
- Logout: POST only (CSRF-checked), needs a logged-in user, clears the cookie, goes to /login.
- The form pages are sent with ``Cache-Control: no-store`` (they contain a CSRF token).

Known and accepted (localhost app): a locked account answers 429 while an unknown email never does,
and the register form says when an email is taken, so both reveal that an email has an account.
Nothing here logs an email, a password, a hash or a cookie.
"""

from fastapi import APIRouter, Depends, Form, Query, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.responses import RedirectResponse, Response

from app.config import Settings
from app.core import timeutil
from app.core.deps import get_app_settings, get_db, require_user
from app.core.errors import RateLimitedError
from app.core.middleware import LOGIN_PATH, is_htmx
from app.core.security import (
    MAX_EMAIL_LENGTH,
    MAX_PASSWORD_LENGTH,
    LockState,
    after_failure,
    after_success,
    clear_session,
    dummy_verify,
    email_error,
    ensure_session,
    hash_password,
    is_locked,
    issue_session,
    lock_minutes_left,
    needs_rehash,
    normalize_email,
    password_error,
    verify_password,
)
from app.core.templating import templates
from app.core.urls import safe_next
from app.models.platform import User

REGISTER_HOME = "/onboarding"  # where a new account lands when the form carries no safe ``next``

router = APIRouter()

MAX_DISPLAY_NAME_LENGTH = 100
LOGIN_FAILED_VI = "Email hoặc mật khẩu không đúng. Vui lòng kiểm tra lại."
EMAIL_TAKEN_VI = "Email này đã được đăng ký. Hãy đăng nhập hoặc dùng email khác."
DISPLAY_NAME_TOO_LONG_VI = (
    f"Tên hiển thị quá dài (tối đa {MAX_DISPLAY_NAME_LENGTH} ký tự). Vui lòng nhập tên ngắn hơn."
)


def locked_message_vi(minutes: int) -> str:
    """[pure] The 429 message: what happened and what to do.

    >>> locked_message_vi(15)
    'Bạn đã nhập sai mật khẩu quá nhiều lần. Vui lòng thử lại sau 15 phút.'
    """
    return f"Bạn đã nhập sai mật khẩu quá nhiều lần. Vui lòng thử lại sau {minutes} phút."


# ---------------------------------------------------------------------------- helpers


def _render_form(
    request: Request,
    settings: Settings,
    template: str,
    context: dict[str, object],
    *,
    status: int = 200,
) -> Response:
    """Render a form page with a CSRF token, starting an anonymous session if there is none.

    The token must be known BEFORE rendering, but a new session is only a ``Set-Cookie`` header, so
    the session is made on a throwaway response, put on ``request.state`` (the template context
    reads it from there) and its cookie header is copied to the real response.
    """
    holder = Response()
    request.state.session = ensure_session(request, holder, settings)
    response = templates.TemplateResponse(
        request, template, context, status_code=status, headers={"Cache-Control": "no-store"}
    )
    for key, value in holder.raw_headers:
        if key == b"set-cookie":
            response.raw_headers.append((key, value))
    return response


def _redirect(request: Request, target: str) -> Response:
    """303 for a normal form post, 200 + ``HX-Redirect`` for HTMX (IO-64)."""
    if is_htmx(request):
        return Response(status_code=200, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


def _login_form(
    request: Request,
    settings: Settings,
    *,
    email: str,
    next_path: str,
    error_vi: str | None,
    status: int,
) -> Response:
    context = {"email": email, "next": safe_next(next_path, ""), "error_vi": error_vi}
    return _render_form(request, settings, "auth/login.html", context, status=status)


# ------------------------------------------------------------------------------- login


@router.get("/login")
def login_page(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    next_path: str | None = Query(None, alias="next"),
) -> Response:
    """The login form. ``?next=`` is kept only if ``safe_next`` accepts it."""
    return _login_form(
        request, settings, email="", next_path=next_path or "", error_vi=None, status=200
    )


@router.post("/login")
def login(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    next_path: str = Form("", alias="next"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    """Check the credentials, apply the lockout, start a session, redirect to ``next`` or ``/``."""
    address = normalize_email(email)
    now = timeutil.now()

    def failed() -> Response:
        return _login_form(
            request,
            settings,
            email=address,
            next_path=next_path,
            error_vi=LOGIN_FAILED_VI,
            status=422,
        )

    user = None
    if len(address) <= MAX_EMAIL_LENGTH:
        user = db.scalar(select(User).where(User.email == address))
    if user is None or len(password) > MAX_PASSWORD_LENGTH:
        dummy_verify(password[:MAX_PASSWORD_LENGTH])  # same time as a wrong password
        return failed()

    if is_locked(user.locked_until, now):
        raise RateLimitedError(locked_message_vi(lock_minutes_left(user.locked_until, now)))

    password_ok = verify_password(password, user.password_hash)
    if not user.is_active:
        return failed()  # verified above only to keep the timing; a deactivated user never logs in
    if not password_ok:
        state = after_failure(LockState(user.failed_login_count, user.locked_until), now)
        user.failed_login_count = state.failed_count
        user.locked_until = state.locked_until
        db.commit()  # get_db would roll this back when we raise below
        if is_locked(state.locked_until, now):
            raise RateLimitedError(locked_message_vi(lock_minutes_left(state.locked_until, now)))
        return failed()

    reset = after_success()
    user.failed_login_count = reset.failed_count
    user.locked_until = reset.locked_until
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user_id = user.id
    db.commit()  # stored before the response leaves (see the note in app/core/deps.py)
    response = _redirect(request, safe_next(next_path, "/"))
    issue_session(response, settings, user_id=user_id)
    return response


# ----------------------------------------------------------------------------- register


def _register_form(
    request: Request,
    settings: Settings,
    *,
    email: str,
    display_name: str,
    next_path: str,
    errors: dict[str, str],
    status: int,
) -> Response:
    context = {
        "email": email,
        "display_name": display_name,
        "next": safe_next(next_path, ""),
        "errors": errors,
    }
    return _render_form(request, settings, "auth/register.html", context, status=status)


@router.get("/register")
def register_page(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    next_path: str | None = Query(None, alias="next"),
) -> Response:
    """The registration form."""
    return _register_form(
        request,
        settings,
        email="",
        display_name="",
        next_path=next_path or "",
        errors={},
        status=200,
    )


@router.post("/register")
def register(
    request: Request,
    email: str = Form(""),
    display_name: str = Form(""),
    password: str = Form(""),
    next_path: str = Form("", alias="next"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    """Create the account, log the user in, go to ``next`` or ``/onboarding``. Field errors give a 422."""
    address = normalize_email(email)
    name = display_name.strip()
    errors: dict[str, str] = {}
    if message := email_error(address):
        errors["email"] = message
    if message := password_error(password):
        errors["password"] = message
    if len(name) > MAX_DISPLAY_NAME_LENGTH:
        errors["display_name"] = DISPLAY_NAME_TOO_LONG_VI

    user_id = None
    if not errors:
        user = User(email=address, password_hash=hash_password(password), display_name=name or None)
        try:
            with db.begin_nested():  # SAVEPOINT: a duplicate must not poison the outer transaction
                db.add(user)
        except IntegrityError:
            if db.scalar(select(User.id).where(User.email == address)) is None:
                raise  # not a duplicate email: a real problem, let it be a 500
            errors["email"] = EMAIL_TAKEN_VI
        else:
            user_id = user.id
    if errors or user_id is None:
        return _register_form(
            request,
            settings,
            email=address,
            display_name=name,
            next_path=next_path,
            errors=errors,
            status=422,
        )

    db.commit()
    response = _redirect(request, safe_next(next_path, REGISTER_HOME))
    issue_session(response, settings, user_id=user_id)
    return response


# ------------------------------------------------------------------------------- logout


@router.post("/logout", dependencies=[Depends(require_user)])
def logout(request: Request, settings: Settings = Depends(get_app_settings)) -> Response:
    """End the session: clear the cookie and go to the login page."""
    response = _redirect(request, LOGIN_PATH)
    clear_session(response, settings)
    return response
