"""Test the transport with local fakes so CI never sends account email."""

import logging
import smtplib
from email.message import EmailMessage
from ssl import SSLContext

import pytest
from pydantic import ValidationError

from app.config import AppEnv, Settings
from app.core import account_mail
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
