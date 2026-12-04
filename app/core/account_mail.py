"""Account mail over configured SMTP. Logs include neither recipients nor message bodies."""

import logging
import smtplib
import ssl
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from uuid import UUID

from sqlalchemy import select

from app.config import Settings
from app.core.accounts import Purpose, auth_policy, replace_challenge
from app.db import get_session_factory
from app.models.platform import User

logger = logging.getLogger(__name__)

_DESTINATIONS: dict[Purpose, tuple[str, str]] = {
    "signup": ("/register/confirm", "Hoàn tất đăng ký CampusQuest"),
    "reset": ("/reset-password", "Đặt lại mật khẩu CampusQuest"),
    "verify": ("/account/verify-email", "Xác minh email CampusQuest"),
}


def mailbox_address(value: str) -> Address | None:
    """Accept one ASCII addr-spec suitable for SMTP, with no display name or header syntax."""

    if (
        not value.isascii()
        or not value
        or any(ord(char) <= 32 or ord(char) == 127 for char in value)
    ):
        return None
    try:
        address = Address(addr_spec=value)
    except (ValueError, HeaderParseError):
        return None
    return address if address.addr_spec == value else None


def deliver_account_message(settings: Settings, recipient: str, subject: str, body: str) -> None:
    """Send a plain-text account message. A delivery error is logged by class only."""

    address = mailbox_address(recipient)
    if address is None:
        return
    try:
        mail = EmailMessage()
        mail["From"] = settings.auth_mail_from
        mail["To"] = address
        mail["Subject"] = subject
        mail.set_content(body)
        tls = ssl.create_default_context()
        dest = (settings.auth_smtp_host, settings.auth_smtp_port)
        if settings.auth_smtp_mode == "tls":
            connection = smtplib.SMTP_SSL(*dest, timeout=5, context=tls)
        else:
            connection = smtplib.SMTP(*dest, timeout=5)
        with connection:
            if settings.auth_smtp_mode == "starttls":
                connection.starttls(context=tls)
            if settings.auth_smtp_username:
                connection.login(
                    settings.auth_smtp_username, settings.auth_smtp_password.get_secret_value()
                )
            connection.send_message(mail)
    except (OSError, ValueError, smtplib.SMTPException, HeaderParseError) as exc:
        logger.warning("account email delivery failed: %s", type(exc).__name__)


def send_challenge(
    settings: Settings, purpose: Purpose, address: str, owner_id: UUID | None = None
) -> None:
    """Background task. Check eligibility and commit the proof before any message is sent."""

    if not settings.auth_smtp_host:
        return
    try:
        with get_session_factory()() as db, db.begin():
            user = db.scalar(select(User).where(User.email == address).with_for_update())
            if purpose == "signup":
                if user is not None:
                    return
            elif (
                user is None
                or not user.is_active
                or (purpose == "reset" and (user.role != "user" or user.email_verified_at is None))
                or (
                    purpose == "verify"
                    and (user.id != owner_id or user.email_verified_at is not None)
                )
            ):
                return
            user_id = user.id if user is not None else None
            handle = replace_challenge(db, purpose, address, user_id)
    except Exception as exc:
        logger.warning("account email could not be prepared: %s", type(exc).__name__)
        return

    path, subject = _DESTINATIONS[purpose]
    link = f"{settings.public_base_url.rstrip('/')}{path}#{handle}"
    policy = auth_policy()
    minutes = {
        "signup": policy.signup_minutes,
        "reset": policy.reset_minutes,
        "verify": policy.verify_minutes,
    }
    deliver_account_message(
        settings,
        address,
        subject,
        f"{subject}\n\n{link}\n\n"
        f"Bạn cũng có thể nhập mã này vào biểu mẫu: {handle}\n"
        f"Mã có hiệu lực trong {minutes[purpose]} phút và chỉ dùng một lần.\n"
        "Nếu bạn không yêu cầu thao tác này, hãy bỏ qua thư.\n",
    )


def notify_password_change(settings: Settings, address: str) -> None:
    """Notify the verified mailbox after credentials have changed."""

    if settings.auth_smtp_host:
        deliver_account_message(
            settings,
            address,
            "Mật khẩu CampusQuest đã được thay đổi",
            "Một mật khẩu mới đã được đặt cho tài khoản CampusQuest của bạn.\n"
            "Nếu bạn không thực hiện, hãy dùng trang Quên mật khẩu hoặc liên hệ nhóm vận hành.\n",
        )
