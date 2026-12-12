"""`/sources` lists a link as processed only when its activity is published now (2026-12-10).

Owner: M9 | Layer: test
"""

from types import SimpleNamespace
from uuid import UUID

import pytest

from app.contracts.enums import ActivityStatus
from app.modules.ingestion import web
from app.modules.ingestion.content import NotFoundError
from app.modules.ingestion.sources import LinkState

PUBLISHED = UUID("11111111-1111-1111-1111-111111111111")
PENDING = UUID("22222222-2222-2222-2222-222222222222")
REJECTED = UUID("33333333-3333-3333-3333-333333333333")
DELETED = UUID("44444444-4444-4444-4444-444444444444")


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    statuses = {
        PUBLISHED: ActivityStatus.PUBLISHED,
        PENDING: ActivityStatus.PENDING_REVIEW,
        REJECTED: ActivityStatus.REJECTED,
    }
    seen: list[UUID] = []

    def get_activity_for_admin(db: object, activity_id: UUID) -> SimpleNamespace:
        seen.append(activity_id)
        if activity_id not in statuses:
            raise NotFoundError("gone")
        return SimpleNamespace(status=statuses[activity_id])

    monkeypatch.setattr(web._catalog_service, "get_activity_for_admin", get_activity_for_admin)
    return seen


def test_only_links_whose_activity_is_published_now_are_flagged(reads: list[UUID]) -> None:
    states = {
        "auto": LinkState("auto_published", activity_id=PUBLISHED),
        "approved": LinkState("sent", activity_id=PUBLISHED),
        "waiting": LinkState("sent", activity_id=PENDING),
        "rejected": LinkState("sent", activity_id=REJECTED),
        "deleted": LinkState("auto_published", activity_id=DELETED),
        "sent_no_activity": LinkState("sent"),
        "hidden": LinkState("auto_skipped", reason_vi="x", hidden=True),
    }
    flagged = web._with_published_flags(None, states)  # type: ignore[arg-type]
    assert {url for url, state in flagged.items() if state.published} == {"auto", "approved"}
    # Everything else is unchanged.
    assert flagged["waiting"] == states["waiting"]
    assert flagged["hidden"] == states["hidden"]
    # Each activity is read once, links without an activity are not read.
    assert sorted(reads) == sorted([PUBLISHED, PENDING, REJECTED, DELETED])


def test_no_links_reads_nothing(reads: list[UUID]) -> None:
    assert web._with_published_flags(None, {}) == {}  # type: ignore[arg-type]
    assert reads == []
