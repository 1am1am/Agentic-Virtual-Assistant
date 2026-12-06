"""Imports every model module so Alembic sees all tables.

Owner: M1 | Layer: L0 | Status: implemented (T1.3)
Package marker.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from app.models import (
    calendar,
    catalog,
    discord,
    drl_eval,
    extraction,
    ingestion,
    notifications,
    platform,
    profile,
    recommendation,
    regulation,
    tracker,
    verification,
)
from app.models.base import Base

__all__ = [
    "Base",
    "calendar",
    "catalog",
    "discord",
    "drl_eval",
    "extraction",
    "ingestion",
    "notifications",
    "platform",
    "profile",
    "recommendation",
    "regulation",
    "tracker",
    "verification",
]
