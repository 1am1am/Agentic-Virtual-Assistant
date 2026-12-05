"""Event bus: publish() queues on the session, dispatch after commit, subscribe().

Owner: M1 | Layer: L0 | Status: implemented (T1.4)
Shared platform code (owner M1). Any module may import it.
Contract: docs/03 §4.1, §5; docs/handoff/Module_IO_Rules.md §7, §10.1 (IO-46, IO-48, IO-51)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

How it works
- ``publish(db, event)`` stamps ``occurred_at`` and appends the event to ``db.info["events"]``.
  Nothing runs yet and nothing is committed.
- When the OUTERMOST transaction of that session commits, every queued event is dispatched, in
  publish order, to the handlers registered with ``subscribe`` (matched on the exact event class).
- Dropped, never dispatched: events of a rolled-back transaction, events of a rolled-back SAVEPOINT
  (``Session.begin_nested()``, used per activity by the pipeline, IO-48) including SAVEPOINTs
  nested inside it, and events still queued when the session is closed.
- A failing handler is logged and the remaining handlers still run; ``commit()`` never raises
  because of a handler.
- Dispatch is synchronous: it runs inside the caller's ``commit()``. Handlers open their own
  session (IO-51) and must be quick; slow work belongs in a background task.

Verified behavior of SQLAlchemy 2.1 that the design relies on (pinned by tests/unit/core/test_events.py):
``after_commit`` also fires on a SAVEPOINT release, but then ``in_nested_transaction()`` is True;
``after_rollback`` also fires for SAVEPOINT rollbacks; ``close()`` fires only ``after_transaction_end``.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session, SessionTransaction

from app.contracts.events import DomainEvent
from app.core.timeutil import now

logger = logging.getLogger(__name__)

_QUEUE_KEY = "events"

# event class -> handlers in subscription order. Filled at start-up by each module's register().
_subscribers: dict[type[DomainEvent], list[Callable[[Any], None]]] = {}


@dataclass(frozen=True)
class _Pending:
    """A queued event and the SAVEPOINT that was active when it was published (None = outermost)."""

    event: DomainEvent
    savepoint: SessionTransaction | None


def subscribe[E: DomainEvent](event_type: type[E], handler: Callable[[E], None]) -> None:
    """Register ``handler`` for events of exactly ``event_type`` (subclasses do not match).

    Called from each module's ``register()`` at start-up (IO-51). Registering the same
    (event type, handler) pair twice is a no-op, so calling ``create_app()`` repeatedly (tests)
    does not run a handler twice.
    """
    handlers = _subscribers.setdefault(event_type, [])
    if handler not in handlers:
        handlers.append(handler)


def clear_subscribers() -> None:
    """Test hook: forget every registered handler."""
    _subscribers.clear()


def publish(db: Session, event: DomainEvent) -> None:
    """[service] Queue ``event`` on ``db``; it is dispatched after the outermost commit (IO-46).

    Sets ``occurred_at`` to ``timeutil.now()`` with ``model_copy`` (any value the publisher set is
    replaced), so handlers always see an aware UTC value. Does not commit and does not run any
    handler. The queued event is dropped if the transaction or the active SAVEPOINT rolls back.
    """
    stamped = event.model_copy(update={"occurred_at": now()})
    queue: list[_Pending] = db.info.setdefault(_QUEUE_KEY, [])
    queue.append(_Pending(stamped, db.get_nested_transaction()))


def discard_pending_events(
    db: Session,
    event_type: type[DomainEvent],
    *,
    activity_id: object | None = None,
) -> int:
    """Remove uncommitted events of ``event_type`` (optionally matching ``activity_id``) from ``db``."""
    info = getattr(db, "info", None)
    if not isinstance(info, dict):
        return 0
    queue: list[_Pending] | None = info.get(_QUEUE_KEY)
    if not queue:
        return 0
    kept: list[_Pending] = []
    removed = 0
    for item in queue:
        if type(item.event) is event_type and (
            activity_id is None or getattr(item.event, "activity_id", None) == activity_id
        ):
            removed += 1
            continue
        kept.append(item)
    info[_QUEUE_KEY] = kept
    return removed


def _is_within(transaction: SessionTransaction | None, ancestor: SessionTransaction) -> bool:
    """True if ``transaction`` is ``ancestor`` or nested (at any depth) inside it."""
    while transaction is not None:
        if transaction is ancestor:
            return True
        transaction = transaction.parent
    return False


def _handler_name(handler: Callable[..., Any]) -> str:
    return (
        f"{getattr(handler, '__module__', '?')}.{getattr(handler, '__qualname__', repr(handler))}"
    )


def _dispatch(pending: list[_Pending]) -> None:
    """Call every handler of every event; an exception in one handler never stops the others."""
    for item in pending:
        for handler in list(_subscribers.get(type(item.event), ())):
            try:
                handler(item.event)
            except Exception as exc:
                # Class names only in the message; the traceback is attached for debugging.
                # Handlers must keep secrets out of their exception messages (IO-56).
                logger.error(
                    "event handler failed: handler=%s event=%s error=%s",
                    _handler_name(handler),
                    type(item.event).__name__,
                    type(exc).__name__,
                    exc_info=True,
                )


@event.listens_for(Session, "after_commit")
def _on_after_commit(session: Session) -> None:
    """Dispatch the queue when the OUTERMOST transaction commits (ignore SAVEPOINT releases)."""
    if session.in_nested_transaction():
        return
    pending: list[_Pending] | None = session.info.pop(_QUEUE_KEY, None)
    if not pending:
        return
    try:
        _dispatch(pending)
    except Exception:  # defensive: an exception here would propagate out of commit()
        logger.exception("event dispatch failed")


@event.listens_for(Session, "after_soft_rollback")
def _on_soft_rollback(session: Session, previous_transaction: SessionTransaction) -> None:
    """Drop the events queued inside a rolled-back SAVEPOINT (and SAVEPOINTs nested in it)."""
    if not previous_transaction.nested:
        return  # outermost rollback: _on_transaction_end clears the whole queue
    queue: list[_Pending] | None = session.info.get(_QUEUE_KEY)
    if queue:
        session.info[_QUEUE_KEY] = [
            item for item in queue if not _is_within(item.savepoint, previous_transaction)
        ]


@event.listens_for(Session, "after_transaction_end")
def _on_transaction_end(session: Session, transaction: SessionTransaction) -> None:
    """When the outermost transaction ends, whatever is still queued was never committed.

    After a commit the queue is already empty. After a rollback or ``close()`` the leftovers are
    dropped, so a session that is reused later cannot dispatch stale events.
    """
    if transaction.parent is None:
        session.info.pop(_QUEUE_KEY, None)
