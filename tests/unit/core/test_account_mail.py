"""Test the transport with local fakes so CI never sends account email."""

import logging
import smtplib
from email.message import EmailMessage
from ssl import SSLContext

import pytest
from pydantic import ValidationError

from app.config import AppEnv, Settings
from app.core import account_mail
from app.core.account_mail import SendOutcome, send_mail
from app.core.accounts import new_password_error

_RECIPIENT = "student@example.test"
_CONFIG = {
    "auth_smtp_host": "smtp.example.test",
    "auth_mail_from": "campusquest@example.test",
    "public_base_url": "https://campusquest.example.test",
}


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil@example.test",
        "https://campusquest.example.test/somewhere",
        "https://campusquest.example.test/?token=x",
        "https://campusquest.example.test/#somewhere",
    ],
)
def test_mail_links_require_an_origin_without_userinfo_path_or_query(origin: str) -> None:
    with pytest.raises(ValidationError, match="PUBLIC_BASE_URL"):
        Settings(_env_file=None, **(_CONFIG | {"public_base_url": origin}))


def test_cleartext_relay_is_local_only_and_cannot_receive_credentials() -> None:
    with pytest.raises(ValidationError, match="Plain account SMTP"):
        Settings(_env_file=None, auth_smtp_mode="plain", **_CONFIG)
    with pytest.raises(ValidationError, match="Plain account SMTP"):
        Settings(
            _env_file=None,
            auth_smtp_mode="plain",
            auth_smtp_username="test",
            auth_smtp_password="x" * 24,
            **(_CONFIG | {"auth_smtp_host": "127.0.0.1"}),
        )
    local = Settings(
        _env_file=None,
        auth_smtp_mode="plain",
        app_env=AppEnv.DEVELOPMENT,
        **(_CONFIG | {"auth_smtp_host": "127.0.0.1"}),
    )
    assert local.auth_smtp_mode == "plain"


def test_starttls_precedes_auth_and_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    actions: list[str] = []

    class Relay:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def starttls(self, *, context: SSLContext) -> None:
            assert context.check_hostname
            actions.append("tls")

        def login(self, username: str, password: str) -> None:
            assert username and password
            actions.append("login")

        def send_message(self, message: EmailMessage) -> None:
            assert str(message["To"]) == _RECIPIENT and message.get_payload().strip() == "test"
            actions.append("send")

    settings = Settings(
        _env_file=None,
        auth_smtp_username="auth-smtp-user",
        auth_smtp_password="x" * 26,
        **_CONFIG,
    )
    monkeypatch.setattr(account_mail.smtplib, "SMTP", lambda *_args, **_kwargs: Relay())
    account_mail.deliver_account_message(settings, _RECIPIENT, "subject", "test")
    assert actions == ["tls", "login", "send"]


def test_delivery_error_does_not_leak_credentials_or_recipient(monkeypatch, caplog) -> None:
    marker = "x" * 43

    def fail(*_args, **_kwargs):
        raise smtplib.SMTPException(f"recipient {_RECIPIENT} code {marker}")

    settings = Settings(_env_file=None, **_CONFIG)
    monkeypatch.setattr(account_mail.smtplib, "SMTP", fail)
    with caplog.at_level(logging.WARNING):
        account_mail.deliver_account_message(settings, _RECIPIENT, "subject", "test")
    assert (
        "SMTPException" in caplog.text
        and _RECIPIENT not in caplog.text
        and marker not in caplog.text
    )


def test_new_password_keeps_passphrases_and_rejects_short_common_or_mismatched_values() -> None:
    assert new_password_error("sinh viên học cùng nhau", "sinh viên học cùng nhau") is None
    assert new_password_error("Mk-8kyTu", "Mk-8kyTu") is None  # 8 characters is enough
    assert new_password_error("z" * 7, "z" * 7)
    assert new_password_error("12345678", "12345678")  # common short password
    assert new_password_error("Password123", "Password123")
    assert new_password_error("PASSWORDPASSWORD", "PASSWORDPASSWORD")
    assert new_password_error("passphrase one and two", "passphrase one and three")


# --- send_mail outcomes --------------------------------------------------------------------------


def _relay(
    monkeypatch: pytest.MonkeyPatch,
    *,
    on_send: Exception | None = None,
    on_exit: Exception | None = None,
) -> list[EmailMessage]:
    """Replace SMTP with a fake that can fail while sending or while closing."""
    sent: list[EmailMessage] = []

    class Relay:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            if on_exit is not None:
                raise on_exit
            return False

        def starttls(self, *, context: SSLContext) -> None:
            pass

        def send_message(self, message: EmailMessage) -> None:
            if on_send is not None:
                raise on_send
            sent.append(message)

    monkeypatch.setattr(account_mail.smtplib, "SMTP", lambda *_args, **_kwargs: Relay())
    return sent


def _settings() -> Settings:
    return Settings(_env_file=None, **_CONFIG)


def test_send_mail_reports_success_and_keeps_vietnamese_text(monkeypatch) -> None:
    sent = _relay(monkeypatch)
    outcome = send_mail(_settings(), _RECIPIENT, "Đổi giờ:\r\nNgày hội", "Địa điểm mới")
    assert outcome is SendOutcome.SENT
    (message,) = sent
    assert str(message["Subject"]) == "Đổi giờ: Ngày hội"
    assert message.get_content().strip() == "Địa điểm mới"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (smtplib.SMTPRecipientsRefused({_RECIPIENT: (550, b"no")}), SendOutcome.PERMANENT),
        (smtplib.SMTPRecipientsRefused({_RECIPIENT: (450, b"busy")}), SendOutcome.TEMPORARY),
        (smtplib.SMTPDataError(554, b"rejected"), SendOutcome.PERMANENT),
        (smtplib.SMTPDataError(451, b"later"), SendOutcome.TEMPORARY),
        (smtplib.SMTPSenderRefused(550, b"no", "campusquest@example.test"), SendOutcome.TEMPORARY),
        (smtplib.SMTPAuthenticationError(535, b"bad"), SendOutcome.TEMPORARY),
        (smtplib.SMTPServerDisconnected(), SendOutcome.TEMPORARY),
        (TimeoutError(), SendOutcome.TEMPORARY),
    ],
)
def test_send_mail_classifies_delivery_errors(monkeypatch, error, expected) -> None:
    _relay(monkeypatch, on_send=error)
    assert send_mail(_settings(), _RECIPIENT, "subject", "test") is expected


def test_send_mail_does_not_connect_for_an_unusable_address(monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError("must not connect")

    monkeypatch.setattr(account_mail.smtplib, "SMTP", fail)
    assert send_mail(_settings(), "not an address", "subject", "test") is SendOutcome.PERMANENT


def test_an_error_after_acceptance_still_counts_as_sent(monkeypatch) -> None:
    sent = _relay(monkeypatch, on_exit=smtplib.SMTPResponseException(421, b"closing"))
    assert send_mail(_settings(), _RECIPIENT, "subject", "test") is SendOutcome.SENT
    assert len(sent) == 1
