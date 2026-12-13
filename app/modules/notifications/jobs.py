"""Scheduled work of the notifications module that other code registers: the change emails.

Owner: M4 | Layer: L1 | Status: implemented (change emails)
Registered from app/jobs.py; never imported by other modules.
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

from __future__ import annotations

from datetime import datetime

from app.config import Settings
from app.db import get_session_factory
from app.modules.notifications import mail
from app.modules.notifications.mail import StillPlanned


def enabled(settings: Settings) -> bool:
    """[pure] Change emails need the switch-on time and an SMTP relay."""
    return settings.change_email_enabled


def send_change_emails(now: datetime, *, settings: Settings, still_planned: StillPlanned) -> int:
    """[job] Email the unread activity changes that are due. Returns the number of emails sent."""
    if not enabled(settings):
        return 0
    return mail.send_due(
        get_session_factory(),
        now,
        settings=settings,
        limits=mail.load_limits(),
        still_planned=still_planned,
    )
