"""encrypt_secret / decrypt_secret with Fernet (CALENDAR_TOKEN_KEY).

Owner: M1 | Layer: L0 | Status: implemented (T1.4)
Shared platform code (owner M1). Any module may import it.
Contract: docs/03 §4.1; docs/handoff/Module_IO_Rules.md §10.1
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Used by M7 to store Google refresh tokens encrypted (AGENTS.md §4 rule 8). Nothing in this file
logs, and no error message or traceback contains the key, the plaintext or the token. Generate a
key with:
``python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"``
Tokens carry no expiry (no TTL): a token stays valid until the key changes.
"""

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings
from app.core.errors import CalendarAuthExpiredError, CalendarNotConfiguredError

_KEY_MISSING_VI = (
    "Chưa cấu hình khóa mã hóa lịch (CALENDAR_TOKEN_KEY). "
    "Hãy tạo khóa theo hướng dẫn trong .env.example rồi khởi động lại ứng dụng."
)
_KEY_INVALID_VI = (
    "Khóa mã hóa lịch (CALENDAR_TOKEN_KEY) không hợp lệ. "
    "Khóa phải là chuỗi base64 an toàn cho URL dài 32 byte do Fernet tạo ra."
)


def _fernet() -> Fernet:
    """Build a Fernet from CALENDAR_TOKEN_KEY or raise CalendarNotConfiguredError (503).

    The key is read from the cached settings on every call (cheap), so tests can swap it.
    """
    key = get_settings().calendar_token_key.get_secret_value().strip()
    if not key:
        raise CalendarNotConfiguredError(_KEY_MISSING_VI)
    try:
        return Fernet(key.encode("ascii"))
    except ValueError:  # wrong length / not base64 / non-ASCII; the library message is not shown
        raise CalendarNotConfiguredError(_KEY_INVALID_VI) from None


def encrypt_secret(plain: bytes) -> bytes:
    """Encrypt ``plain`` with the configured Fernet key; the result is a url-safe base64 token.

    Raises ``CalendarNotConfiguredError`` if the key is missing or malformed. The same plaintext
    gives a different token every time (random IV).
    """
    return _fernet().encrypt(plain)


def decrypt_secret(token: bytes) -> bytes:
    """Decrypt a token made by ``encrypt_secret``.

    Raises ``CalendarNotConfiguredError`` if the key is missing or malformed, and
    ``CalendarAuthExpiredError`` (409, "reconnect") if the token is corrupt, tampered with or was
    made with another key.
    """
    fernet = _fernet()
    try:
        return fernet.decrypt(token)
    except InvalidToken:
        raise CalendarAuthExpiredError() from None
