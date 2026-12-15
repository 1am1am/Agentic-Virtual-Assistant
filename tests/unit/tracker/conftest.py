"""Fixtures of the tracker tests (M8): see tests/m8_support.py."""

from uuid import UUID

from sqlalchemy.orm import Session

from app.models.tracker import Participation
from tests.m8_support import clock, db, env  # noqa: F401


def mark_attended(session: Session, participation_id: UUID) -> None:
    """Set the status directly: evidence tests do not depend on the activity's start time."""
    session.get(Participation, participation_id).status = "attended"
    session.flush()
