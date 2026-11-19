"""app.core.events: publish/subscribe, dispatch only after the outermost commit, rollback and
SAVEPOINT handling, handler isolation.

No PostgreSQL needed: Session events do not depend on the database, so each test uses a throwaway
in-memory SQLite engine (with the documented pysqlite SAVEPOINT workaround). The SQLAlchemy behavior
the bus relies on (after_commit on SAVEPOINT release, after_rollback for SAVEPOINTs, close() hooks)
is pinned here: if a SQLAlchemy upgrade changes it, these tests fail.
"""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.events import (
    ActivityCancelled,
    ActivityPublished,
    DomainEvent,
    UserContextChanged,
)
from app.core.events import clear_subscribers, publish, subscribe
from app.core.timeutil import frozen_clock

MOMENT = datetime(2026, 11, 18, 3, 0, tzinfo=UTC)
A1, A2, A3 = (UUID(int=i) for i in (1, 2, 3))
USER = UUID(int=99)


def _published(activity_id: UUID) -> ActivityPublished:
    return ActivityPublished(activity_id=activity_id, actor_user_id=None)


def _cancelled(activity_id: UUID) -> ActivityCancelled:
    return ActivityCancelled(activity_id=activity_id, revision_id=UUID(int=7), actor_user_id=None)


@pytest.fixture(autouse=True)
def _isolated_bus() -> Iterator[None]:
    clear_subscribers()
    yield
    clear_subscribers()


@pytest.fixture
def engines() -> Iterator[list[Engine]]:
    created: list[Engine] = []
    yield created
    for engine in created:
        engine.dispose()


@pytest.fixture
def make_session(engines: list[Engine]):
    """Factory for sessions on independent in-memory databases (so a handler can use its own)."""

    def factory() -> Session:
        engine = create_engine("sqlite://")

        @event.listens_for(engine, "connect")
        def _connect(dbapi_connection, _record):  # pysqlite SAVEPOINT workaround (SQLAlchemy docs)
            dbapi_connection.isolation_level = None

        @event.listens_for(engine, "begin")
        def _begin(connection):
            connection.exec_driver_sql("BEGIN")

        engines.append(engine)
        session = sessionmaker(bind=engine)()
        session.execute(text("SELECT 1"))  # open the transaction
        return session

    return factory


@pytest.fixture
def db(make_session) -> Iterator[Session]:
    session = make_session()
    yield session
    session.close()


class Recorder:
    """A handler that remembers what it received."""

    def __init__(self) -> None:
        self.received: list[DomainEvent] = []

    def __call__(self, evt: DomainEvent) -> None:
        self.received.append(evt)

    @property
    def ids(self) -> list[UUID]:
        return [getattr(e, "activity_id") for e in self.received]


# ----------------------------------------------------------------------------- publish


def test_publish_queues_without_dispatching_or_committing(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    publish(db, _published(A1))
    assert recorder.received == []
    assert len(db.info["events"]) == 1


def test_publish_stamps_an_aware_utc_occurred_at_without_changing_the_original() -> None:
    original = _published(A1)
    assert original.occurred_at is None
    session = sessionmaker(bind=create_engine("sqlite://"))()
    with frozen_clock(MOMENT):
        publish(session, original)
    queued = session.info["events"][0].event
    session.close()
    assert queued.occurred_at == MOMENT
    assert queued.occurred_at.utcoffset() == timedelta(0)
    assert original.occurred_at is None  # frozen DTO untouched; publish copies


def test_publish_replaces_an_occurred_at_set_by_the_publisher(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    early = ActivityPublished(
        activity_id=A1, actor_user_id=None, occurred_at=datetime(2000, 1, 1, tzinfo=UTC)
    )
    with frozen_clock(MOMENT):
        publish(db, early)
    db.commit()
    assert recorder.received[0].occurred_at == MOMENT


# ----------------------------------------------------------------------------- after commit


def test_dispatch_happens_only_after_commit_and_exactly_once(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    publish(db, _published(A1))
    assert recorder.received == []
    db.flush()
    assert recorder.received == []  # a flush is not a commit
    db.commit()
    assert recorder.ids == [A1]
    db.execute(text("SELECT 1"))
    db.commit()
    assert recorder.ids == [A1]  # a second commit does not re-dispatch


def test_handlers_never_see_a_missing_occurred_at(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    with frozen_clock(MOMENT):
        publish(db, _published(A1))
    db.commit()
    (received,) = recorder.received
    assert received.occurred_at == MOMENT
    assert received.occurred_at.tzinfo is not None


def test_events_keep_publish_order_and_handlers_keep_subscription_order(db: Session) -> None:
    calls: list[str] = []
    subscribe(ActivityPublished, lambda e: calls.append(f"h1:{e.activity_id.int}"))
    subscribe(ActivityPublished, lambda e: calls.append(f"h2:{e.activity_id.int}"))
    subscribe(ActivityCancelled, lambda e: calls.append(f"cancel:{e.activity_id.int}"))
    publish(db, _published(A1))
    publish(db, _cancelled(A2))
    publish(db, _published(A3))
    db.commit()
    assert calls == ["h1:1", "h2:1", "cancel:2", "h1:3", "h2:3"]


def test_dispatch_matches_the_exact_event_class(db: Session) -> None:
    published, cancelled, base = Recorder(), Recorder(), Recorder()
    subscribe(ActivityPublished, published)
    subscribe(ActivityCancelled, cancelled)
    subscribe(DomainEvent, base)  # base-class subscription does not receive subclasses
    publish(db, _cancelled(A1))
    db.commit()
    assert published.received == []
    assert cancelled.ids == [A1]
    assert base.received == []


def test_event_without_subscribers_is_dropped_quietly(db: Session) -> None:
    publish(db, UserContextChanged(user_id=USER, reason="profile"))
    db.commit()
    assert "events" not in db.info


def test_commit_with_nothing_queued_is_fine(db: Session) -> None:
    db.commit()


def test_subscribing_the_same_handler_twice_is_a_noop(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    subscribe(ActivityPublished, recorder)
    publish(db, _published(A1))
    db.commit()
    assert recorder.ids == [A1]


def test_clear_subscribers_removes_everything(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    clear_subscribers()
    publish(db, _published(A1))
    db.commit()
    assert recorder.received == []


def test_sessions_are_independent(make_session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    first, second = make_session(), make_session()
    publish(first, _published(A1))
    second.commit()
    assert recorder.received == []  # another session's commit does not flush my queue
    first.commit()
    assert recorder.ids == [A1]
    first.close()
    second.close()


# ----------------------------------------------------------------------------- rollback / close


def test_rollback_drops_the_queue(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    publish(db, _published(A1))
    db.rollback()
    db.execute(text("SELECT 1"))
    db.commit()
    assert recorder.received == []


def test_events_published_after_a_rollback_still_work(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    publish(db, _published(A1))
    db.rollback()
    publish(db, _published(A2))
    db.commit()
    assert recorder.ids == [A2]


def test_close_without_commit_drops_the_queue_even_if_the_session_is_reused(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    publish(db, _published(A1))
    db.close()
    db.execute(text("SELECT 1"))
    db.commit()
    assert recorder.received == []


# ----------------------------------------------------------------------------- SAVEPOINTs (IO-48)


def test_savepoint_release_does_not_dispatch_early(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    with db.begin_nested():
        publish(db, _published(A1))
    assert recorder.received == []  # released, but the outer transaction is still open
    db.commit()
    assert recorder.ids == [A1]


def test_rolled_back_savepoint_drops_only_its_own_events(db: Session) -> None:
    """The pipeline scenario: activity 1 ok, activity 2 fails, activity 3 ok."""
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    with db.begin_nested():
        publish(db, _published(A1))
    with pytest.raises(RuntimeError), db.begin_nested():
        publish(db, _published(A2))
        raise RuntimeError("activity 2 failed")
    with db.begin_nested():
        publish(db, _published(A3))
    db.commit()
    assert recorder.ids == [A1, A3]


def test_events_published_in_the_outer_transaction_survive_a_savepoint_rollback(
    db: Session,
) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    publish(db, _published(A1))  # outermost
    savepoint = db.begin_nested()
    publish(db, _published(A2))
    savepoint.rollback()
    publish(db, _published(A3))  # outermost again
    db.commit()
    assert recorder.ids == [A1, A3]


def test_event_from_a_released_inner_savepoint_is_dropped_with_its_outer_savepoint(
    db: Session,
) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    outer = db.begin_nested()
    inner = db.begin_nested()
    publish(db, _published(A1))
    inner.commit()  # released; the event now depends on the outer savepoint
    outer.rollback()
    db.commit()
    assert recorder.received == []


def test_session_rollback_with_open_savepoints_drops_everything(db: Session) -> None:
    recorder = Recorder()
    subscribe(ActivityPublished, recorder)
    publish(db, _published(A1))
    db.begin_nested()
    publish(db, _published(A2))
    db.rollback()
    db.execute(text("SELECT 1"))
    db.commit()
    assert recorder.received == []


# ----------------------------------------------------------------------------- handler isolation


def test_failing_handler_is_logged_and_the_others_still_run(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    before, after = Recorder(), Recorder()

    def boom(_evt: ActivityPublished) -> None:
        raise RuntimeError("secret-looking message")

    subscribe(ActivityPublished, before)
    subscribe(ActivityPublished, boom)
    subscribe(ActivityPublished, after)
    publish(db, _published(A1))
    with caplog.at_level(logging.ERROR, logger="app.core.events"):
        db.commit()  # must not raise
    assert before.ids == [A1]
    assert after.ids == [A1]
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    message = record.getMessage()
    assert "boom" in message
    assert "ActivityPublished" in message
    assert "RuntimeError" in message
    assert "secret-looking message" not in message  # the message line carries class names only
    assert record.exc_info is not None  # the traceback is attached for debugging


def test_a_failing_handler_does_not_stop_later_events(db: Session) -> None:
    later = Recorder()

    def boom(_evt: ActivityPublished) -> None:
        raise ValueError("x")

    subscribe(ActivityPublished, boom)
    subscribe(ActivityCancelled, later)
    publish(db, _published(A1))
    publish(db, _cancelled(A2))
    db.commit()
    assert later.ids == [A2]


def test_commit_never_raises_because_of_a_handler(db: Session) -> None:
    def boom(_evt: ActivityPublished) -> None:
        raise Exception("handler bug")

    subscribe(ActivityPublished, boom)
    publish(db, _published(A1))
    db.commit()
    assert "events" not in db.info


def test_a_handler_can_publish_on_its_own_session(db: Session, make_session) -> None:
    """IO-51: handlers open a new session, commit, and their own events are delivered too."""
    follow_up = Recorder()
    subscribe(UserContextChanged, follow_up)

    def on_published(_evt: ActivityPublished) -> None:
        own = make_session()
        publish(own, UserContextChanged(user_id=USER, reason="scores"))
        own.commit()
        own.close()

    subscribe(ActivityPublished, on_published)
    publish(db, _published(A1))
    db.commit()
    assert [e.reason for e in follow_up.received if isinstance(e, UserContextChanged)] == ["scores"]
    assert follow_up.received[0].occurred_at is not None
