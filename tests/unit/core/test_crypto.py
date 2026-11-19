"""app.core.crypto: Fernet round trip, key errors, no secret material in errors or logs. No database."""

import logging
import traceback

import pytest
from cryptography.fernet import Fernet

from app.config import Settings
from app.core import crypto
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.errors import CalendarAuthExpiredError, CalendarNotConfiguredError

SECRET = b"1//0g-refresh-token-VERY-SECRET"


def _set_key(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    settings = Settings(_env_file=None, calendar_token_key=key)
    monkeypatch.setattr(crypto, "get_settings", lambda: settings)


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> str:
    value = Fernet.generate_key().decode()
    _set_key(monkeypatch, value)
    return value


def test_round_trip(key: str) -> None:
    assert decrypt_secret(encrypt_secret(SECRET)) == SECRET


@pytest.mark.parametrize(
    "plain", [b"", b"x", "Lịch học Đại học KHTN".encode(), bytes(range(256)) * 40]
)
def test_round_trip_edge_payloads(key: str, plain: bytes) -> None:
    assert decrypt_secret(encrypt_secret(plain)) == plain


def test_token_hides_the_plaintext_and_is_random(key: str) -> None:
    first, second = encrypt_secret(SECRET), encrypt_secret(SECRET)
    assert SECRET not in first
    assert first != second
    assert decrypt_secret(first) == decrypt_secret(second) == SECRET


def test_surrounding_whitespace_in_the_key_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    value = Fernet.generate_key().decode()
    _set_key(monkeypatch, f"  {value}\n")
    assert decrypt_secret(encrypt_secret(SECRET)) == SECRET


def test_missing_key_raises_calendar_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_key(monkeypatch, "")
    for call in (lambda: encrypt_secret(SECRET), lambda: decrypt_secret(b"anything")):
        with pytest.raises(CalendarNotConfiguredError) as caught:
            call()
        assert caught.value.status == 503
        assert "CALENDAR_TOKEN_KEY" in caught.value.message_vi


def test_blank_key_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_key(monkeypatch, "   ")
    with pytest.raises(CalendarNotConfiguredError):
        encrypt_secret(SECRET)


@pytest.mark.parametrize(
    "bad", ["short", "not base64 !!!", "a" * 44, "ký-tự-không-phải-ascii", "=" * 44]
)
def test_malformed_key_raises_calendar_not_configured_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    _set_key(monkeypatch, bad)
    with pytest.raises(CalendarNotConfiguredError) as caught:
        encrypt_secret(SECRET)
    assert "không hợp lệ" in caught.value.message_vi
    assert bad not in caught.value.message_vi
    assert caught.value.__cause__ is None


def test_wrong_key_raises_auth_expired(key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    token = encrypt_secret(SECRET)
    _set_key(monkeypatch, Fernet.generate_key().decode())
    with pytest.raises(CalendarAuthExpiredError) as caught:
        decrypt_secret(token)
    assert caught.value.status == 409


@pytest.mark.parametrize(
    "make_bad",
    [
        lambda token: token[:-4],
        lambda token: token[:20] + (b"A" if token[20:21] != b"A" else b"B") + token[21:],
        lambda token: b"",
        lambda token: b"not a token at all",
        lambda token: b"\xff\xfe\x00",
    ],
)
def test_corrupt_or_tampered_token_raises_auth_expired(key: str, make_bad) -> None:
    with pytest.raises(CalendarAuthExpiredError):
        decrypt_secret(make_bad(encrypt_secret(SECRET)))


def test_str_input_is_rejected_by_encrypt(key: str) -> None:
    with pytest.raises(TypeError):
        encrypt_secret("not bytes")  # type: ignore[arg-type]


def _full_text(exc: BaseException) -> str:
    """Message, repr and complete traceback chain of an exception, as one string."""
    return "".join(traceback.format_exception(exc)) + repr(exc) + str(exc)


def test_errors_never_contain_key_plaintext_or_token(
    key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = encrypt_secret(SECRET)
    leaks = [key, SECRET.decode(), token.decode()]
    collected: list[str] = []

    other = Fernet.generate_key().decode()
    _set_key(monkeypatch, other)
    with pytest.raises(CalendarAuthExpiredError) as wrong_key:
        decrypt_secret(token)
    collected.append(_full_text(wrong_key.value))
    leaks.append(other)

    _set_key(monkeypatch, "bad key " + key[:10])
    with pytest.raises(CalendarNotConfiguredError) as bad_key:
        decrypt_secret(token)
    collected.append(_full_text(bad_key.value))
    leaks.append("bad key " + key[:10])

    for text in collected:
        for leak in leaks:
            assert leak not in text


def test_nothing_is_logged(key: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    token = encrypt_secret(SECRET)
    decrypt_secret(token)
    with pytest.raises(CalendarAuthExpiredError):
        decrypt_secret(b"garbage")
    assert caplog.records == []


def test_settings_default_key_is_empty_and_secret_is_not_shown() -> None:
    assert (
        Settings(_env_file=None, calendar_token_key="").calendar_token_key.get_secret_value() == ""
    )
    shown = Settings(_env_file=None, calendar_token_key="super-secret-value")
    assert "super-secret-value" not in repr(shown)
    assert "super-secret-value" not in str(shown)
    assert "super-secret-value" not in shown.model_dump_json()
