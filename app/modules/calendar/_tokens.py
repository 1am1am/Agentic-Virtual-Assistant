"""Refresh-token helpers shared by service.py and event_sync.py (avoids a circular import).

Owner: M7 | Layer: L2 | Status: implemented (Plan 6 F3)
Private to this module: other modules must not import it.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.contracts.enums import CalendarStatus
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.errors import CalendarAuthExpiredError
from app.models.calendar import CalendarConnection


def decrypt_refresh_token(row: CalendarConnection) -> str:
    """Decrypt the stored refresh token. Never log the result."""
    return decrypt_secret(bytes(row.encrypted_refresh_token)).decode("utf-8")


def maybe_rotate_refresh_token(
    row: CalendarConnection, current_refresh: str, new_refresh: str | None
) -> bool:
    """Store ``new_refresh`` (encrypted) when Google rotated it; return True if it changed."""
    if new_refresh and new_refresh != current_refresh:
        row.encrypted_refresh_token = encrypt_secret(new_refresh.encode("utf-8"))
        return True
    return False


def mark_expired(db: Session, row: CalendarConnection) -> None:
    """Mark the connection expired (the student must reconnect) with a short error code."""
    row.status = CalendarStatus.EXPIRED.value
    row.last_error = CalendarAuthExpiredError.CODE
    db.flush()
