"""Synthetic activity and frozen clock for the S05 Tracker integration tests."""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import ActivityStatus, NotificationType
from app.models.catalog import Activity, ActivitySession
from app.models.notifications import Notification
from app.models.profile import Term
from app.modules.tracker import service as tracker


@pytest.fixture
def s05(
    app: FastAPI,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    freeze_now: Callable[..., datetime],
) -> tuple[UUID, UUID, list[UUID], datetime, UUID, UUID]:
    now = freeze_now("2026-12-07T09:00:00+07:00")
    user_id = make_user("tracker-s05@campusquest.test")
    deadline = now + timedelta(days=2)
    with session_factory() as db:
        activity = Activity(
            title="Hoạt động kiểm thử S05",
            status=ActivityStatus.PUBLISHED.value,
            confidence_level="high",
            attendance_requirement="specific_sessions",
            registration_deadline=deadline,
            start_at=now + timedelta(days=4),
            start_has_time=True,
            end_at=now + timedelta(days=6),
        )
        db.add(activity)
        db.flush()
        sessions = [
            ActivitySession(
                activity_id=activity.id,
                label=f"Buổi {position + 1}",
                start_at=activity.start_at + timedelta(days=position),
                start_has_time=True,
                position=position,
            )
            for position in range(2)
        ]
        db.add_all(sessions)
        if db.scalars(select(Term).where(Term.is_current.is_(True))).first() is None:
            db.add(
                Term(
                    code="S05",
                    name="Học kỳ thử S05",
                    start_date=date(2026, 9, 1),
                    end_date=date(2027, 1, 31),
                    is_current=True,
                )
            )
        db.commit()

        participation = tracker.track(db, user_id, activity.id)
        original = db.scalars(
            select(Notification).where(
                Notification.user_id == user_id,
                Notification.activity_id == activity.id,
                Notification.type == NotificationType.REMINDER_DEADLINE.value,
            )
        ).one()
        assert original.due_at == deadline - timedelta(hours=24)
        db.commit()
        return (
            user_id,
            activity.id,
            [row.id for row in sessions],
            deadline,
            participation.id,
            original.id,
        )
