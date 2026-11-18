"""ORM models: hidden_activities.

Owner: M7 | Layer: data | Status: implemented (T1.3)
SQLAlchemy ORM models of this owner's tables (docs/02). Only the owning module imports them.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

import uuid

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin


class HiddenActivity(CreatedAtMixin, Base):
    """An activity a student hid from their recommendations (docs/02 §4.7).

    Composite primary key `(user_id, activity_id)`: hiding twice is idempotent. When two
    activities are merged, M7 moves these rows (event `ActivityMerged`).
    """

    __tablename__ = "hidden_activities"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    activity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), primary_key=True
    )
