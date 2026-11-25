"""Opt-in PostgreSQL tests. M1, M9, the gateway and platform templates use test adapters.

Set CAMPUSQUEST_TEST_PG_SOCKET_DIR to the Unix socket directory of a locally
provisioned test cluster (port 5432, PostgreSQL 16 with pgvector). The local
postgres role must allow passwordless connections and creation of throwaway
databases. Each case migrates and drops only its own uniquely named database.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Empty, Queue
from time import monotonic, perf_counter, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
import yaml
from alembic.config import Config
from jinja2 import Environment
from sqlalchemy import URL, Engine, create_engine, event, func, insert, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from alembic import command
from app.contracts.activity import ActivitySearchQuery
from app.contracts.enums import ActivityStatus, PipelineOutcomeKind, RawStatus
from app.contracts.events import ActivityPublished, DomainEvent
from app.contracts.extraction import NormalizedActivity
from app.contracts.ingestion import PipelineOutcome
from app.models.catalog import Activity, ActivitySourceLink
from app.models.ingestion import RawAnnouncement
from app.modules.catalog import service
from app.modules.catalog.config import load_dedup_config
from app.modules.catalog.web import build_catalog_list_context
from tests.unit.catalog import test_catalog_pages
from tests.unit.catalog.test_upsert_service import normalized

ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 11, 20, 10, tzinfo=UTC)
SOCKET_DIR_VAR = "CAMPUSQUEST_TEST_PG_SOCKET_DIR"

catalog_jinja = test_catalog_pages.jinja_env


@pytest.fixture
def postgres() -> Iterator[Engine]:
    socket_dir = os.environ.get(SOCKET_DIR_VAR)
    if not socket_dir:
        pytest.skip(f"set {SOCKET_DIR_VAR} to enable isolated PostgreSQL tests")
    path = Path(socket_dir)
    if not path.is_absolute() or not (path / ".s.PGSQL.5432").is_socket():
        pytest.fail(f"{SOCKET_DIR_VAR} must name an absolute local PostgreSQL socket directory")

    name = f"cq_m6_038_{uuid4().hex}"
    url = URL.create(
        "postgresql+psycopg", username="postgres", host=str(path), port=5432, database="postgres"
    )
    options = {
        "connect_timeout": 3,
        "passfile": "/dev/null",
        "password": "",
        "options": "-c statement_timeout=10000 -c lock_timeout=8000",
    }
    admin = create_engine(
        url, poolclass=NullPool, connect_args=options, isolation_level="AUTOCOMMIT"
    )
    engine = create_engine(
        url.set(database=name),
        poolclass=NullPool,
        connect_args=options,
        isolation_level="READ COMMITTED",
    )
    try:
        with admin.connect() as connection:
            assert connection.scalar(text("SELECT current_database()")) == "postgres"
            connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
            try:
                with engine.connect() as scratch:
                    assert scratch.scalar(text("SELECT current_database()")) == name
                    scratch.rollback()
                    config = Config()
                    config.set_main_option("script_location", str(ROOT / "alembic"))
                    config.attributes["connection"] = scratch
                    command.upgrade(config, "head")
                yield engine
            finally:
                engine.dispose()
                connection.exec_driver_sql(f'DROP DATABASE "{name}"')
                assert not connection.scalar(
                    text("SELECT EXISTS(SELECT FROM pg_database WHERE datname=:name)"),
                    {"name": name},
                )
    finally:
        admin.dispose()


class GatewayUnavailable(Exception):
    """Test-only gateway failure class required by the catalog binding."""


class ItemFailed(Exception):
    """Deliberate failure after the service has staged its mutation and event."""


class EventBuffer:
    """Stand-in for M1. The simulated caller drives the real transaction boundaries."""

    def enqueue(self, db: Session, event: DomainEvent) -> None:
        assert db.in_transaction()
        db.info.setdefault("queued", []).append(event)

    @contextmanager
    def item(self, db: Session) -> Iterator[None]:
        queued = db.info.setdefault("queued", [])
        checkpoint = len(queued)
        try:
            with db.begin_nested():
                yield
        except BaseException:
            del queued[checkpoint:]
            raise

    def finish(self, db: Session, *, commit: bool, notify: Callable[[DomainEvent], None]) -> None:
        if commit:
            db.commit()
            for item in db.info.pop("queued", []):
                notify(item)
        else:
            db.rollback()
            db.info.pop("queued", None)


@pytest.fixture
def catalog(postgres: Engine, monkeypatch: pytest.MonkeyPatch) -> EventBuffer:
    for attr in ("_read_runtime", "_mutation_io", "_source_io", "_upsert_io"):
        monkeypatch.setattr(service, attr, None)
    outbox = EventBuffer()

    def clock() -> datetime:
        return NOW

    def validation_error(message: str, details: dict[str, str]) -> Exception:
        return ValueError(message, details)

    def embed(texts: list[str], *, task: str) -> list[list[float]]:
        assert task == "similarity"
        vectors = []
        for item in texts:
            vector = [0.0] * 768
            vector[sum(item.encode()) % len(vector)] = 1.0
            vectors.append(vector)
        return vectors

    service._bind_catalog_reads(
        not_found_error_factory=LookupError,
        use_drl_filter_view=False,
        now_fn=clock,
        validation_error_factory=validation_error,
    )
    service._bind_catalog_source_io(canonicalize_url=lambda url: url, now_fn=clock)
    service._bind_catalog_mutations(
        now_fn=clock,
        publish=outbox.enqueue,
        validation_error_factory=validation_error,
        field_labels=yaml.safe_load(
            (ROOT / "data/vocab/activity_fields.yaml").read_text(encoding="utf-8")
        ),
    )
    service._bind_catalog_upsert(
        embed_texts=embed, unavailable_errors=(GatewayUnavailable,), config=load_dedup_config()
    )
    return outbox


def add_raw_rows(factory: sessionmaker[Session], *raw_ids: UUID) -> None:
    with factory.begin() as db:
        db.add_all(
            RawAnnouncement(
                id=raw_id,
                input_type="text",
                fetch_status="not_applicable",
                status=RawStatus.RECEIVED,
                reference_date=NOW.date(),
            )
            for raw_id in raw_ids
        )


def announcement(title: str, days: int) -> NormalizedActivity:
    start = NOW + timedelta(days=days)
    return normalized(
        SimpleNamespace(models=service.CATALOG_MODELS),
        title=title,
        summary="Thông tin công khai dùng trong kiểm thử",
        start_at=start,
        start_has_time=True,
        end_at=start + timedelta(hours=2),
        sessions=[],
        registration_deadline=None,
        needs_user_confirmation=False,
    )


def lock_raw_job(db: Session, key: int) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def read_job(db: Session, raw_id: UUID) -> tuple[RawStatus, list[PipelineOutcome]]:
    status, outcomes = db.execute(
        select(RawAnnouncement.status, RawAnnouncement.outcome).where(RawAnnouncement.id == raw_id)
    ).one()
    return RawStatus(status), [PipelineOutcome.model_validate(outcome) for outcome in outcomes]


def test_postgres_retry_reads_done_after_targeted_block(
    postgres: Engine, catalog: EventBuffer
) -> None:
    """Run the simulated M9 job against the real M6 upsert in two database transactions."""
    factory = sessionmaker(postgres)
    raw_id = uuid4()
    lock_key = int.from_bytes(raw_id.bytes[:8], signed=True)
    add_raw_rows(factory, raw_id)
    extract = Mock(return_value=announcement("Hội thảo xử lý đồng thời", days=1))
    upsert = Mock(wraps=service.upsert_from_extraction)
    notify = Mock()
    retry_backend: Queue[int] = Queue()

    def process_locked(db: Session) -> list[PipelineOutcome]:
        status, stored = read_job(db, raw_id)
        if status == RawStatus.DONE:
            return stored
        assert status == RawStatus.RECEIVED and stored == []
        with catalog.item(db):
            result = upsert(db, raw_id, extract(), None, None)
        assert result.created and result.status == ActivityStatus.PUBLISHED
        outcomes = [
            PipelineOutcome(
                kind=PipelineOutcomeKind.CREATED_PUBLISHED,
                activity_id=result.activity_id,
                message_vi="Đã đăng hoạt động",
            )
        ]
        raw = db.get(RawAnnouncement, raw_id)
        assert raw is not None
        raw.status = RawStatus.DONE
        raw.outcome = [item.model_dump(mode="json") for item in outcomes]
        db.flush()
        return outcomes

    def retry() -> list[PipelineOutcome]:
        with factory() as db:
            assert db.scalar(text("SHOW transaction_isolation")) == "read committed"
            retry_backend.put(db.scalar(text("SELECT pg_backend_pid()")))
            lock_raw_job(db, lock_key)
            result = process_locked(db)
            catalog.finish(db, commit=True, notify=notify)
            return result

    with ThreadPoolExecutor(max_workers=1) as pool, factory() as first:
        assert first.scalar(text("SHOW transaction_isolation")) == "read committed"
        first_pid = first.scalar(text("SELECT pg_backend_pid()"))
        lock_raw_job(first, lock_key)
        future = pool.submit(retry)
        try:
            retry_pid = retry_backend.get(timeout=4)
        except Empty:
            if future.done():
                future.result()
            raise AssertionError("retry did not report its PostgreSQL backend") from None
        with factory() as observer:
            deadline = monotonic() + 3
            while not observer.scalar(
                text("SELECT :blocker = ANY(pg_blocking_pids(:waiter))"),
                {"blocker": first_pid, "waiter": retry_pid},
            ):
                assert monotonic() < deadline, "retry never blocked on the first worker"
                sleep(0.01)

            expected = process_locked(first)
            assert read_job(observer, raw_id) == (RawStatus.RECEIVED, [])
            assert observer.scalar(select(func.count()).select_from(Activity)) == 0
            notify.assert_not_called()
            catalog.finish(first, commit=True, notify=notify)
            assert future.result(timeout=8) == expected
            assert read_job(observer, raw_id) == (RawStatus.DONE, expected)
            assert observer.scalars(select(Activity.id)).all() == [expected[0].activity_id]
            assert observer.scalars(select(ActivitySourceLink.activity_id)).all() == [
                expected[0].activity_id
            ]

    extract.assert_called_once_with()
    upsert.assert_called_once()
    notify.assert_called_once_with(
        ActivityPublished(activity_id=expected[0].activity_id, actor_user_id=None)
    )


@pytest.mark.parametrize("commit", [True, False], ids=["outer-commit", "outer-rollback"])
def test_postgres_savepoint_event_visibility(
    postgres: Engine, catalog: EventBuffer, commit: bool
) -> None:
    """Release A/C, roll back B after real enqueue, then commit or roll back the outer transaction."""
    factory = sessionmaker(postgres)
    raw_ids = [uuid4() for _ in range(3)]
    add_raw_rows(factory, *raw_ids)
    ids: list[UUID] = []
    deliveries: list[ActivityPublished] = []

    def visible_ids() -> set[UUID]:
        with factory() as reader:
            return set(reader.scalars(select(Activity.id)).all())

    def subscriber(delivered: DomainEvent) -> None:
        assert isinstance(delivered, ActivityPublished)
        assert visible_ids() == {ids[0], ids[2]}
        deliveries.append(delivered)

    def stage(db: Session, index: int) -> None:
        with catalog.item(db):
            result = service.upsert_from_extraction(
                db,
                raw_ids[index],
                announcement(f"Thông báo thử giao dịch {index}", days=1 + 30 * index),
                None,
                None,
            )
            assert result.created and result.status == ActivityStatus.PUBLISHED
            ids.append(result.activity_id)
            if index == 1:
                assert db.info["queued"][-1].activity_id == result.activity_id
                raise ItemFailed

    with factory() as writer:
        writer.begin()
        stage(writer, 0)
        with pytest.raises(ItemFailed):
            stage(writer, 1)
        stage(writer, 2)
        assert {item.activity_id for item in writer.info["queued"]} == {ids[0], ids[2]}
        assert len(writer.info["queued"]) == 2
        assert deliveries == []
        assert set(writer.scalars(select(Activity.id)).all()) == {ids[0], ids[2]}
        assert visible_ids() == set()
        catalog.finish(writer, commit=commit, notify=subscriber)

    expected = {ids[0], ids[2]} if commit else set()
    assert visible_ids() == expected
    assert {item.activity_id for item in deliveries} == expected
    assert len(deliveries) == len(expected)
    with factory() as reader:
        assert set(reader.scalars(select(ActivitySourceLink.activity_id)).all()) == expected


def test_postgres_search_and_jinja_over_2000_rows(
    postgres: Engine, catalog: EventBuffer, catalog_jinja: Environment
) -> None:
    """Time the current SQL and Jinja path with platform filters and no M5 view or HTTP."""
    with postgres.begin() as db:
        db.execute(
            insert(Activity),
            [
                {
                    "title": f"Workshop {'special' if i % 2 == 0 else 'regular'} {i:04}",
                    "status": "pending_confirmation" if i % 5 == 0 else "published",
                    "confidence_level": "high",
                    "start_at": NOW + timedelta(days=1, minutes=i),
                    "start_has_time": True,
                    "end_at": NOW + timedelta(days=2, minutes=i),
                    "format": "offline",
                    "campus_code": "NVL",
                    "tags": ["academic_seminar"],
                }
                for i in range(2000)
            ],
        )
        db.exec_driver_sql("ANALYZE activities")

    count = 0

    def count_sql(*_args: object) -> None:
        nonlocal count
        count += 1

    template = catalog_jinja.get_template("catalog/list.html")
    event.listen(postgres, "before_cursor_execute", count_sql)
    try:
        with Session(postgres) as db:
            db.connection()
            for query, expected_total in (
                (ActivitySearchQuery(), 1600),
                (ActivitySearchQuery(page=80), 1600),
                (
                    ActivitySearchQuery(text="special", formats=["offline"], campus_codes=["NVL"]),
                    800,
                ),
                (ActivitySearchQuery(text="unmatched"), 0),
            ):
                samples = []
                for _ in range(20):
                    count = 0
                    start = perf_counter()
                    page = service.search_activities(db, query)
                    html = template.render(**build_catalog_list_context(page, query))
                    samples.append((perf_counter() - start) * 1000)
                    assert count == (2 if expected_total else 1)
                    assert page.total == expected_total
                    assert len(page.items) == (20 if expected_total else 0)
                    assert all(item.status == ActivityStatus.PUBLISHED for item in page.items)
                    if page.items:
                        assert f"/activities/{page.items[0].id}" in html
                    if query.text == "special":
                        assert all("special" in item.title for item in page.items)
                p95 = sorted(samples)[math.ceil(len(samples) * 0.95) - 1]
                print(f"page={query.page} text={query.text!r}: p95={p95:.2f} ms, SQL={count}")
                assert p95 < 1500, f"catalog search and Jinja p95 was {p95:.2f} ms"
    finally:
        event.remove(postgres, "before_cursor_execute", count_sql)
