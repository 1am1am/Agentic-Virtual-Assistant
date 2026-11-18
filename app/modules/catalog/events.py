"""Build catalog events; real M1 publish owns queuing, stamping and dispatch.

Owner: M6. No session listeners or subscriber execution live here.
"""

from uuid import UUID

from app.contracts.activity import RevisionDTO
from app.contracts.events import ActivityCancelled, ActivityChanged


def _build_activity_changed(
    activity_id: UUID, revision: RevisionDTO, actor_user_id: UUID | None
) -> ActivityChanged:
    """Build a detached event for every nonempty revision (IO §7.2).

    occurred_at stays None for M1 to stamp. Neither classification flag suppresses
    this event; subscribers use the flags to decide their own work.
    """
    if not revision.changes:
        raise ValueError("ActivityChanged requires a nonempty revision")
    return ActivityChanged(
        activity_id=activity_id,
        revision_id=revision.id,
        changed_fields=[change.field for change in revision.changes],
        changes=[change.model_copy(deep=True) for change in revision.changes],
        significant=revision.is_significant,
        drl_relevant=revision.drl_relevant,
        summary_vi=revision.change_summary,
        actor_user_id=actor_user_id,
    )


def _build_activity_cancelled(
    activity_id: UUID, revision_id: UUID, actor_user_id: UUID | None
) -> ActivityCancelled:
    """Build a detached event for activity cancellation (docs/03 §5, IO §7.1).

    occurred_at stays None for M1 to stamp. Emits ActivityCancelled only.
    """
    return ActivityCancelled(
        activity_id=activity_id,
        revision_id=revision_id,
        actor_user_id=actor_user_id,
    )
