"""M1 mailbox proof, password recovery and account settings routes."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.config import Settings
from app.contracts.common import CurrentUser
from app.core import timeutil
from app.core.account_mail import mailbox_address, notify_password_change
from app.core.accounts import (
    auth_policy,
    challenge_account,
    consume_challenge,
    new_password_error,
    session_is_active,
    set_password,
)
from app.core.auth_routes import (
    AuthRoute,
    _redirect,
    _render_form,
    check_request_budget,
    display_name_error,
    queue_challenge_email,
)
from app.core.deps import get_app_settings, get_db, require_user
from app.core.errors import UnauthenticatedError
from app.core.security import (
    MAX_PASSWORD_LENGTH,
    clear_session,
    email_error,
    hash_password,
    normalize_email,
    read_session,
    valid_auth_handle,
    verify_password,
)
from app.models.platform import User

router = APIRouter(route_class=AuthRoute)
_FORGOT = "/forgot-password"
_SIGNUP = "/register/confirm"
_RESET = "/reset-password"
_VERIFY = "/account/verify-email"
_ACCOUNT = "/account"
_UNAVAILABLE = "Email tài khoản chưa sẵn sàng. Vui lòng liên hệ nhóm vận hành CampusQuest."
_REQUESTED = "Nếu tài khoản đủ điều kiện, CampusQuest sẽ gửi hướng dẫn đến email bạn đã nhập."
_INVALID_CODE = "Mã không hợp lệ hoặc đã hết hạn. Hãy yêu cầu gửi mã mới."


def _mail_form(
    request: Request,
    settings: Settings,
    path: str,
    *,
    error: str | None = None,
    notice: str | None = None,
    status: int = 200,
) -> Response:
    return _render_form(
        request,
        settings,
        "auth/mail_action.html",
        {
            "action": path,
            "error_vi": error,
            "notice_vi": notice,
            "mail_ready": bool(settings.auth_smtp_host),
            "unavailable_vi": _UNAVAILABLE,
            "password_min": auth_policy().new_password_min_length,
        },
        status=status,
    )


@router.get(_FORGOT)
def forgot_page(request: Request, settings: Settings = Depends(get_app_settings)) -> Response:
    return _mail_form(request, settings, _FORGOT)


@router.post(_FORGOT)
def forgot(
    request: Request,
    background: BackgroundTasks,
    email: str = Form(""),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    if not settings.auth_smtp_host:
        return _mail_form(request, settings, _FORGOT, status=503)
    address = normalize_email(email)
    if email_error(address) or mailbox_address(address) is None:
        return _mail_form(
            request, settings, _FORGOT, error="Nhập một địa chỉ email hợp lệ.", status=422
        )
    queue_challenge_email(request, db, settings, background, "reset", address)
    return _mail_form(request, settings, _FORGOT, notice=_REQUESTED)


@router.get(_SIGNUP)
def signup_page(request: Request, settings: Settings = Depends(get_app_settings)) -> Response:
    return _mail_form(request, settings, _SIGNUP)


@router.post(_SIGNUP)
def finish_signup(
    request: Request,
    auth_code: str = Form(""),
    display_name: str = Form(""),
    password: str = Form(""),
    password_confirmation: str = Form(""),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    if not settings.auth_smtp_host:
        return _mail_form(request, settings, _SIGNUP, status=503)
    check_request_budget(request, db, settings, "email-code")
    name = display_name.strip()
    if error := display_name_error(name) or new_password_error(password, password_confirmation):
        return _mail_form(request, settings, _SIGNUP, error=error, status=422)
    code = auth_code.strip()
    challenge = consume_challenge(db, "signup", code) if valid_auth_handle(code) else None
    if challenge is None or challenge.email is None:
        return _mail_form(request, settings, _SIGNUP, error=_INVALID_CODE, status=422)
    address = challenge.email
    now = timeutil.now()
    user = User(
        email=address,
        display_name=name or None,
        password_hash=hash_password(password),
        role="user",
        email_verified_at=now,
        password_changed_at=now,
    )
    try:
        with db.begin_nested():
            db.add(user)
    except IntegrityError:
        if db.scalar(select(User.id).where(User.email == address)) is None:
            raise
        db.commit()
        return _mail_form(request, settings, _SIGNUP, error=_INVALID_CODE, status=422)
    db.commit()
    return _redirect(request, "/login?registered=1")


@router.get(_RESET)
def reset_page(request: Request, settings: Settings = Depends(get_app_settings)) -> Response:
    return _mail_form(request, settings, _RESET)


@router.post(_RESET)
def reset_password(
    request: Request,
    background: BackgroundTasks,
    auth_code: str = Form(""),
    password: str = Form(""),
    password_confirmation: str = Form(""),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    if not settings.auth_smtp_host:
        return _mail_form(request, settings, _RESET, status=503)
    check_request_budget(request, db, settings, "email-code")
    if error := new_password_error(password, password_confirmation):
        return _mail_form(request, settings, _RESET, error=error, status=422)
    code = auth_code.strip()
    user = challenge_account(db, "reset", code) if valid_auth_handle(code) else None
    if (
        user is None
        or not user.is_active
        or user.role != "user"
        or user.email_verified_at is None
        or consume_challenge(db, "reset", code) is None
    ):
        return _mail_form(request, settings, _RESET, error=_INVALID_CODE, status=422)
    address = user.email
    set_password(db, user, password)
    db.commit()
    background.add_task(notify_password_change, settings, address)
    response = _redirect(request, "/login?password_changed=1")
    clear_session(response, settings)
    return response


def _account_user(db: Session, current_id: UUID) -> User:
    user = db.get(User, current_id)
    if user is None or not user.is_active:
        raise UnauthenticatedError()
    return user


def _locked_account(request: Request, db: Session, current_id: UUID, settings: Settings) -> User:
    user = db.scalar(select(User).where(User.id == current_id).with_for_update())
    session = read_session(request, settings)
    if user is None or session is None or not session_is_active(db, session, user):
        raise UnauthenticatedError()
    return user


def _account_form(
    request: Request,
    settings: Settings,
    user: User,
    *,
    error: str | None = None,
    error_area: Literal["profile", "password", "email"] | None = None,
    submitted_name: str | None = None,
    notice: str | None = None,
    status: int = 200,
) -> Response:
    return _render_form(
        request,
        settings,
        "auth/account.html",
        {
            "account_email": user.email,
            "display_name": submitted_name
            if submitted_name is not None
            else user.display_name or "",
            "role": user.role,
            "verified_at": user.email_verified_at,
            "created_at": user.created_at,
            "password_changed_at": user.password_changed_at,
            "password_min": auth_policy().new_password_min_length,
            "mail_ready": bool(settings.auth_smtp_host),
            "change_email_on": settings.change_email_enabled,
            "email_change_notices": user.email_change_notices,
            "discord_settings_enabled": getattr(
                request.app.state, "discord_settings_enabled", False
            ),
            "error_vi": error,
            "error_area": error_area,
            "notice_vi": notice,
        },
        status=status,
    )


@router.get(_ACCOUNT)
def account_page(
    request: Request,
    current: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    updated: bool = False,
) -> Response:
    user = _account_user(db, current.id)
    return _account_form(
        request, settings, user, notice="Đã lưu thông tin tài khoản." if updated else None
    )


@router.post(_ACCOUNT)
def update_account(
    request: Request,
    display_name: str = Form(""),
    current: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    user = _locked_account(request, db, current.id, settings)
    name = display_name.strip()
    if error := display_name_error(name):
        return _account_form(
            request,
            settings,
            user,
            error=error,
            error_area="profile",
            submitted_name=display_name,
            status=422,
        )
    user.display_name = name or None
    db.commit()
    return _redirect(request, "/account?updated=1")


@router.post("/account/email-notices")
def update_email_notices(
    request: Request,
    email_change_notices: str = Form(""),
    current: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    """Save the opt-out of change emails. An unticked checkbox sends no field at all."""
    user = _locked_account(request, db, current.id, settings)
    user.email_change_notices = email_change_notices == "1"
    db.commit()
    return _redirect(request, "/account?updated=1")


@router.post("/account/password")
def change_password(
    request: Request,
    background: BackgroundTasks,
    current_password: str = Form(""),
    password: str = Form(""),
    password_confirmation: str = Form(""),
    current: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    check_request_budget(request, db, settings, "account-password")
    user = _locked_account(request, db, current.id, settings)
    if len(current_password) > MAX_PASSWORD_LENGTH or not verify_password(
        current_password, user.password_hash
    ):
        return _account_form(
            request,
            settings,
            user,
            error="Mật khẩu hiện tại không đúng.",
            error_area="password",
            status=422,
        )
    if error := new_password_error(password, password_confirmation):
        return _account_form(
            request, settings, user, error=error, error_area="password", status=422
        )
    recipient = user.email if user.email_verified_at is not None else None
    set_password(db, user, password)
    db.commit()
    if recipient is not None:
        background.add_task(notify_password_change, settings, recipient)
    response = _redirect(request, "/login?password_changed=1")
    clear_session(response, settings)
    return response


@router.post("/account/email")
def request_verification(
    request: Request,
    background: BackgroundTasks,
    current: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    user = _account_user(db, current.id)
    if not settings.auth_smtp_host:
        return _account_form(
            request, settings, user, error=_UNAVAILABLE, error_area="email", status=503
        )
    if email_error(user.email) or mailbox_address(user.email) is None:
        return _account_form(
            request,
            settings,
            user,
            error="Liên hệ nhóm vận hành để xác minh email này.",
            error_area="email",
            status=422,
        )
    queue_challenge_email(request, db, settings, background, "verify", user.email, user.id)
    return _mail_form(
        request, settings, _VERIFY, notice="Nếu email cần xác minh, CampusQuest sẽ gửi mã xác minh."
    )


@router.get(_VERIFY)
def verification_page(
    request: Request,
    current: CurrentUser = Depends(require_user),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    return _mail_form(request, settings, _VERIFY)


@router.post(_VERIFY)
def verify_email(
    request: Request,
    auth_code: str = Form(""),
    current: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    if not settings.auth_smtp_host:
        return _mail_form(request, settings, _VERIFY, status=503)
    check_request_budget(request, db, settings, "email-code")
    user = _locked_account(request, db, current.id, settings)
    code = auth_code.strip()
    if not valid_auth_handle(code) or not consume_challenge(db, "verify", code, user_id=user.id):
        return _mail_form(request, settings, _VERIFY, error=_INVALID_CODE, status=422)
    user.email_verified_at = timeutil.now()
    db.commit()
    return _redirect(request, "/account?updated=1")
