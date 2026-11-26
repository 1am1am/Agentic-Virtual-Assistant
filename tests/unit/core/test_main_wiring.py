"""Wiring of create_app() (T1.4 part 2): catalog runtime, drl router and handlers, scheduler lifespan.

Owner: M1 | Layer: test
No database is needed: create_app() must not touch it. The catalog bindings are module globals of
M6's service, so each test starts from an unbound catalog (monkeypatch restores the old values).
"""

from collections.abc import Callable
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import jobs
from app.config import Settings
from app.core import events, timeutil
from app.main import create_app
from app.modules.catalog import service as catalog_service

BINDINGS = ("_read_runtime", "_source_io", "_mutation_io", "_upsert_io")


@pytest.fixture
def unbound_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in BINDINGS:
        monkeypatch.setattr(catalog_service, name, None)


@pytest.fixture
def build() -> Callable[[], FastAPI]:
    return lambda: create_app(Settings(_env_file=None, secret_key="s" * 32))


def test_create_app_binds_the_catalog_runtime(
    unbound_catalog: None, build: Callable[[], FastAPI]
) -> None:
    build()
    runtime = catalog_service._read_runtime
    assert runtime is not None
    assert runtime.use_drl_filter_view is True
    assert runtime.drl_filter_mode == "same_option"
    assert catalog_service._source_io is not None
    assert catalog_service._mutation_io is not None
    assert set(catalog_service._mutation_io.field_labels) == {
        "title",
        "summary",
        "organizer",
        "format",
        "location",
        "start",
        "end",
        "sessions",
        "attendance_requirement",
        "registration_deadline",
        "registration_url",
        "eligibility",
        "roles_offered",
        "required_evidence",
        "tags",
        "explicit_drl",
        "status",
    }


def test_create_app_can_be_called_many_times(
    unbound_catalog: None, build: Callable[[], FastAPI]
) -> None:
    build()
    first = (
        catalog_service._read_runtime,
        catalog_service._source_io,
        catalog_service._mutation_io,
    )
    for _ in range(5):
        build()  # M6 raises "already bound differently" when the adapters are not identical
    assert (
        catalog_service._read_runtime,
        catalog_service._source_io,
        catalog_service._mutation_io,
    ) == first


def test_the_catalog_adapters_use_the_platform(
    unbound_catalog: None, build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    build()
    runtime = catalog_service._read_runtime
    assert runtime.now_fn().tzinfo is not None
    frozen = timeutil.now() + timedelta(days=1000)
    monkeypatch.setattr(timeutil, "now", lambda: frozen)
    assert runtime.now_fn() == frozen  # a frozen test clock reaches the catalog
    error = runtime.not_found_error_factory()
    assert error.status == 404
    validation = runtime.validation_error_factory("Sai rồi", {"title": "Bắt buộc"})
    assert (validation.status, validation.details) == (422, {"title": "Bắt buộc"})
    assert catalog_service._mutation_io.invalid_state_error_factory().status == 409


def test_create_app_includes_the_drl_routes(build: Callable[[], FastAPI]) -> None:
    paths = build().openapi()["paths"]
    for path in (
        "/dashboard",
        "/scores",
        "/scores/{entry_id}",
        "/scores/{entry_id}/delete",
        "/target",
        "/partials/score-form",
        "/partials/drl-panel/{activity_id}",
    ):
        assert path in paths, path


def test_create_app_registers_the_drl_handlers(build: Callable[[], FastAPI]) -> None:
    build()
    build()  # registering twice must not double the handlers
    for event_name in ("ActivityPublished", "ActivityChanged", "RegulationActivated"):
        handlers = [
            h
            for event, hs in events._subscribers.items()
            if event.__name__ == event_name
            for h in hs
            if h.__module__ == "app.modules.drl.handlers"
        ]
        assert len(handlers) == 1, event_name


def test_the_lifespan_is_the_app_lifespan_and_does_not_run_without_a_context_manager(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[bool] = []
    monkeypatch.setattr(jobs, "build_scheduler", lambda: started.append(True))
    client = TestClient(build(), raise_server_exceptions=False)
    client.get("/login")  # a plain TestClient never runs the lifespan: no scheduler, no thread
    assert started == []


@pytest.mark.xfail(
    reason=(
        "waiting for M6: catalog._bind_catalog_upsert needs load_dedup_config, which lives in "
        "app/modules/catalog/config.py; test_layering forbids app/main.py to import that private file. "
        "M6 re-exports it from catalog/service.py (or offers a public bind wrapper), then M1 binds it"
    ),
    strict=True,
)
def test_the_catalog_upsert_runtime_is_bound(
    unbound_catalog: None, build: Callable[[], FastAPI]
) -> None:
    build()
    assert catalog_service._upsert_io is not None
