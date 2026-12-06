"""expire_tasks: hourly and at start-up (T9.8).

Owner: M9 | Layer: L5 | Status: implemented (T9.8)
Scheduled / background work. Registered from app/jobs.py; never imported by other modules.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §7
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

import app.modules.catalog.service as _catalog_service
from app.contracts.enums import (
    PipelineOutcomeKind,
    RejectReason,
    TaskStatus,
    VerificationTaskType,
)
from app.db import get_session_factory
from app.models.verification import VerificationTask
from app.modules.verification.tasks import (
    dismiss_notifications_for_tasks,
    sync_submission_outcomes_for_activity,
)

logger = logging.getLogger(__name__)

_session_factory_override: Callable[[], Session] | None = None

_REJECT_ON_EXPIRY_TYPES = frozenset(
    {
        VerificationTaskType.UNCERTAIN_FIELDS.value,
        VerificationTaskType.POSSIBLE_DUPLICATE.value,
    }
)


def _bind_verification_job_session_factory(
    factory: Callable[[], Session] | None,
) -> None:
    """Bind a custom session factory for testing `expire_tasks` without changing its public signature."""
    global _session_factory_override
    _session_factory_override = factory


def _open_job_session() -> Session:
    if _session_factory_override is not None:
        return _session_factory_override()
    return get_session_factory()()


def _expire_tasks_in_session(db: Session, now: datetime) -> int:
    """Expire open verification tasks with `expires_at <= now` inside an existing `Session`."""
    stmt = (
        select(VerificationTask)
        .where(
            VerificationTask.status == TaskStatus.OPEN.value,
            VerificationTask.expires_at <= now,
        )
        .order_by(VerificationTask.expires_at.asc())
    )
    due_tasks = list(db.scalars(stmt).all())
    if not due_tasks:
        return 0

    rejected_activities: set[UUID] = set()
    expired_rows: list[VerificationTask] = []

    for task in due_tasks:
        try:
            task.status = TaskStatus.EXPIRED.value
            if task.type in _REJECT_ON_EXPIRY_TYPES and task.activity_id not in rejected_activities:
                rejected_activities.add(task.activity_id)
                try:
                    _catalog_service.reject_activity(
                        db,
                        None,
                        task.activity_id,
                        RejectReason.EXPIRED,
                    )
                except Exception:
                    logger.warning(
                        "expire_tasks: reject_activity skipped/failed for activity_id=%s",
                        task.activity_id,
                    )
            expired_rows.append(task)
        except Exception:
            logger.exception("expire_tasks: failed expiring task_id=%s", task.id)

    db.flush()
    if expired_rows:
        dismiss_notifications_for_tasks(db, expired_rows)
        for task in expired_rows:
            if task.raw_announcement_id is None:
                continue
            if task.type in _REJECT_ON_EXPIRY_TYPES:
                sync_submission_outcomes_for_activity(
                    db,
                    raw_ids=[task.raw_announcement_id],
                    source_activity_id=task.activity_id,
                    new_kind=PipelineOutcomeKind.FAILED,
                    result_activity_id=None,
                    message_vi="Yêu cầu xác nhận đã hết hạn và bản nháp đã được đóng.",
                )
            elif task.type == VerificationTaskType.CONFLICTING_UPDATE.value:
                sync_submission_outcomes_for_activity(
                    db,
                    raw_ids=[task.raw_announcement_id],
                    source_activity_id=task.activity_id,
                    new_kind=PipelineOutcomeKind.MERGED,
                    result_activity_id=task.activity_id,
                    message_vi="Yêu cầu xác nhận cập nhật đã hết hạn; giữ nguyên thông tin hoạt động hiện tại.",
                )
    return len(expired_rows)


_expire_tasks_in_session.__module__ = "app.modules.verification.tasks"
expire_tasks_in_session = _expire_tasks_in_session


def expire_tasks(now: datetime) -> int:
    """[job] Expire open verification tasks past `expires_at` (hourly and at start-up).

    - `uncertain_fields` / `possible_duplicate` -> `catalog.reject_activity(reason=expired)`
    - `conflicting_update` -> existing values kept
    - `report_resolution` -> banner stays
    """
    try:
        with _open_job_session() as db:
            count = expire_tasks_in_session(db, now)
            db.commit()
            return count
    except Exception:
        logger.exception("expire_tasks job failed")
        return 0
