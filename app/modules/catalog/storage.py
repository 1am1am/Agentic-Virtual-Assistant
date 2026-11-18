"""Bind the M6 service to the T1.3 models without changing shared metadata."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import add_mapped_attribute, relationship

from app.models.catalog import Activity, ActivityRevision, ActivitySession, ActivitySourceLink


@dataclass(frozen=True)
class _CatalogModelsBundle:
    Activity: type[Any]
    ActivitySession: type[Any]
    ActivitySourceLink: type[Any]
    ActivityRevision: type[Any]
    server_defaults: bool = False


# Inside M6 only. The database still owns FK constraints and deletion cascades.
# These mappings keep a new activity and its staged children in one ORM flush,
# without adding columns, changing any migration or importing another module's ORM.
add_mapped_attribute(
    Activity,
    "sessions",
    relationship(
        ActivitySession,
        order_by=ActivitySession.position,
        cascade="save-update",
        passive_deletes="all",
        lazy="raise",
    ),
)
add_mapped_attribute(
    Activity,
    "source_links",
    relationship(ActivitySourceLink, cascade="save-update", passive_deletes="all", lazy="raise"),
)

CATALOG_MODELS = _CatalogModelsBundle(
    Activity, ActivitySession, ActivitySourceLink, ActivityRevision, server_defaults=True
)
