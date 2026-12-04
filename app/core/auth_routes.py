"""M1 browser routes for login, registration and logout."""

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException
from starlette.responses import RedirectResponse, Response

from app.config import AppEnv, Settings
from app.core import timeutil
from app.core.account_mail import mailbox_address, send_challenge
from app.core.accounts import (
    Purpose,
    allow_request,
    auth_policy,
    end_session,
    start_session,
    take_attempt,
)
from app.core.deps import get_app_settings, get_db, optional_user, require_user
from app.core.errors import AppError, RateLimitedError
from app.core.middleware import LOGIN_PATH, is_htmx, render_error
from app.core.security import (
    MAX_EMAIL_LENGTH,
    MAX_PASSWORD_LENGTH,
    LockState,
    after_failure,
    clear_session,
    dummy_verify,
    email_error,
    ensure_session,
    hash_password,
    is_locked,
    issue_session,
    needs_rehash,
    normalize_email,
    password_error,
    read_session,
    verify_password,
)
from app.core.templating import templates
from app.core.urls import safe_next
from app.models.platform import User

logger = logging.getLogger(__name__)

REGISTER_HOME = "/onboarding"
MAX_DISPLAY_NAME_LENGTH = 100
LOGIN_FAILED_VI = "Email hoặc mật khẩu không đúng. Vui lòng kiểm tra lại."
EMAIL_TAKEN_VI = "Email này đã được đăng ký. Hãy đăng nhập hoặc dùng email khác."
DISPLAY_NAME_TOO_LONG_VI = (
    f"Tên hiển thị quá dài (tối đa {MAX_DISPLAY_NAME_LENGTH} ký tự). Vui lòng nhập tên ngắn hơn."
)
_AUTH_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_MAIL_UNAVAILABLE = "Đăng ký qua email đang tạm ngừng. Vui lòng liên hệ nhóm vận hành CampusQuest."


class AuthRoute(APIRoute):
    """Keep auth forms out of caches and exception values out of Uvicorn tracebacks."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handle = super().get_route_handler()

        async def protect(request: Request) -> Response:
            try:
                response = await handle(request)
            except (AppError, RequestValidationError, HTTPException):
                raise
            except Exception as exc:
                logger.error("account request failed: %s", type(exc).__name__)
                response = render_error(request, status=500, message_vi=AppError.DEFAULT_MESSAGE_VI)
            for name, value in _AUTH_HEADERS.items():
                response.headers[name] = value
            return response

        return protect


router = APIRouter(route_class=AuthRoute)


def display_name_error(name: str) -> str | None:
    if len(name) > MAX_DISPLAY_NAME_LENGTH:
        return DISPLAY_NAME_TOO_LONG_VI
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        return "Tên hiển thị có ký tự không hợp lệ."
    return None


def check_request_budget(request: Request, db: Session, settings: Settings, operation: str) -> None:
    """Limit transport-validated client IPs without probing the supplied account."""

    ip = request.client.host if request.client else "unknown"
    if not allow_request(db, settings.secret_key, ip, operation):
        raise RateLimitedError("Bạn thao tác quá nhanh. Hãy đợi một chút rồi thử lại.")


def queue_challenge_email(
    request: Request,
    db: Session,
    settings: Settings,
    background: BackgroundTasks,
    purpose: Purpose,
    address: str,
    user_id: UUID | None = None,
) -> None:
    """Hit the same limits for any address and perform delivery after the response."""

    ip = request.client.host if request.client else "unknown"
    if not allow_request(db, settings.secret_key, ip, "account-mail"):
        return
    cooldown = timedelta(seconds=auth_policy().email_cooldown_seconds)
    allowed = take_attempt(db, settings.secret_key, f"mail:{purpose}:{address}", 1, cooldown)
    db.commit()
    if allowed:
        background.add_task(send_challenge, settings, purpose, address, user_id)


def _render_form(
    request: Request,
    settings: Settings,
    template: str,
    context: dict[str, object],
    *,
    status: int = 200,
) -> Response:
    """Keep verified and anonymous sessions, and replace a rejected login session."""

    holder = Response()
    if getattr(request.state, "session", None) is None:
        session = ensure_session(request, holder, settings)
        if session.user_id is not None and optional_user(request) is None:
            session = issue_session(holder, settings)
        request.state.session = session
    response = templates.TemplateResponse(request, template, context, status_code=status)
    for key, value in holder.raw_headers:
        if key == b"set-cookie":
            response.raw_headers.append((key, value))
    return response


def _redirect(request: Request, target: str) -> Response:
    """303 for a normal form post, or 200 with HX-Redirect for HTMX (IO-64)."""

    if is_htmx(request):
        return Response(status_code=200, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


@router.get("/login")
def login_page(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    next_path: str | None = Query(None, alias="next"),
    registered: bool = False,
    password_changed: bool = False,
) -> Response:
    notice = None
    if password_changed:
        notice = "Mật khẩu đã được cập nhật. Hãy đăng nhập lại."
    elif registered:
        notice = "Đã tạo tài khoản. Hãy đăng nhập để bắt đầu."
    return _render_form(
        request,
        settings,
        "auth/login.html",
        {"email": "", "next": safe_next(next_path, ""), "notice_vi": notice},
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
    check_request_budget(request, db, settings, "login")
    address = normalize_email(email)
    now = timeutil.now()
    user = None
    if len(address) <= MAX_EMAIL_LENGTH and len(password) <= MAX_PASSWORD_LENGTH:
        user = db.scalar(select(User).where(User.email == address).with_for_update())
    if user is None or not user.is_active or is_locked(user.locked_until, now):
        dummy_verify(password[:MAX_PASSWORD_LENGTH])
    elif verify_password(password, user.password_hash):
        user.failed_login_count = 0
        user.locked_until = None
        if needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)
        previous = read_session(request, settings)
        if previous is not None and previous.user_id == user.id:
            end_session(db, previous)
        user_id, handle = user.id, start_session(db, user)
        db.commit()
        response = _redirect(request, safe_next(next_path, "/"))
        issue_session(response, settings, user_id=user_id, handle=handle)
        return response
    else:
        state = after_failure(LockState(user.failed_login_count, user.locked_until), now)
        user.failed_login_count = state.failed_count
        user.locked_until = state.locked_until
    db.commit()
    return _render_form(
        request,
        settings,
        "auth/login.html",
        {
            "email": address[:MAX_EMAIL_LENGTH],
            "next": safe_next(next_path, ""),
            "error_vi": LOGIN_FAILED_VI,
        },
        status=422,
    )


def _register_form(
    request: Request,
    settings: Settings,
    *,
    email: str = "",
    display_name: str = "",
    next_path: str | None = None,
    errors: dict[str, str] | None = None,
    status: int = 200,
    notice_vi: str | None = None,
) -> Response:
    return _render_form(
        request,
        settings,
        "auth/register.html",
        {
            "email": email,
            "display_name": display_name,
            "next": safe_next(next_path, ""),
            "errors": errors or {},
            "notice_vi": notice_vi,
            "email_signup": bool(settings.auth_smtp_host),
            "unavailable_vi": (
                _MAIL_UNAVAILABLE
                if settings.app_env == AppEnv.PRODUCTION and not settings.auth_smtp_host
                else None
            ),
        },
        status=status,
    )


@router.get("/register")
def register_page(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    next_path: str | None = Query(None, alias="next"),
) -> Response:
    return _register_form(request, settings, next_path=next_path)


@router.post("/register")
def register(
    request: Request,
    background: BackgroundTasks,
    email: str = Form(""),
    display_name: str = Form(""),
    password: str = Form(""),
    next_path: str = Form("", alias="next"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    address = normalize_email(email)
    if settings.auth_smtp_host:
        if email_error(address) or mailbox_address(address) is None:
            return _register_form(
                request, settings, errors={"email": "Nhập một địa chỉ email hợp lệ."}, status=422
            )
        queue_challenge_email(request, db, settings, background, "signup", address)
        return _register_form(
            request,
            settings,
            notice_vi="Nếu email có thể đăng ký, CampusQuest sẽ gửi mã để bạn hoàn tất.",
        )
    if settings.app_env == AppEnv.PRODUCTION:
        return _register_form(request, settings, status=503)

    check_request_budget(request, db, settings, "local-signup")
    name = display_name.strip()
    errors = {}
    if message := email_error(address):
        errors["email"] = message
    if message := password_error(password):
        errors["password"] = message
    if message := display_name_error(name):
        errors["display_name"] = message
    if not errors:
        user = User(
            email=address,
            display_name=name or None,
            password_hash=hash_password(password),
            password_changed_at=timeutil.now(),
            role="user",
        )
        try:
            with db.begin_nested():
                db.add(user)
        except IntegrityError:
            if db.scalar(select(User.id).where(User.email == address)) is None:
                raise
            errors["email"] = EMAIL_TAKEN_VI
        else:
            user_id, handle = user.id, start_session(db, user)
            db.commit()
            response = _redirect(request, safe_next(next_path, REGISTER_HOME))
            issue_session(response, settings, user_id=user_id, handle=handle)
            return response
    return _register_form(
        request,
        settings,
        email=address[:MAX_EMAIL_LENGTH],
        display_name=name[:MAX_DISPLAY_NAME_LENGTH],
        next_path=next_path,
        errors=errors,
        status=422,
    )


@router.post("/logout", dependencies=[Depends(require_user)])
def logout(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> Response:
    session = read_session(request, settings)
    if session is not None:
        end_session(db, session)
        db.commit()
    response = _redirect(request, LOGIN_PATH)
    clear_session(response, settings)
    return response
