"""Read public Catalog IDs for Discord feed reconciliation."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.contracts.enums import ActivityStatus
from app.modules.catalog.storage import CATALOG_MODELS


def page_publication_ids(
    db: Session, since: datetime, after: tuple[datetime, UUID] | None = None, *, limit: int = 100
) -> list[tuple[datetime, UUID]]:
    """Find published activities for an external feed audit without projecting private rows."""
    activity = CATALOG_MODELS.Activity
    published_at = func.coalesce(activity.confirmed_at, activity.created_at)
    stmt = select(published_at, activity.id).where(
        activity.status == ActivityStatus.PUBLISHED.value, published_at >= since
    )
    if after is not None:
        when, activity_id = after
        stmt = stmt.where(
            or_(published_at > when, and_(published_at == when, activity.id > activity_id))
        )
    rows = db.execute(stmt.order_by(published_at, activity.id).limit(limit)).all()
    return [(when, activity_id) for when, activity_id in rows]
