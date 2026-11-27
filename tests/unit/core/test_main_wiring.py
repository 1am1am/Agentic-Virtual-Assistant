"""Wiring of create_app() (T1.4 part 2): catalog runtime, drl router and handlers, scheduler lifespan.

Owner: M1 | Layer: test
No database is needed: create_app() must not touch it. The catalog bindings are module globals of
M6's service, so each test starts from an unbound catalog (monkeypatch restores the old values).
"""

from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import jobs
from app.config import Settings
from app.contracts.common import CurrentUser
from app.core import events, timeutil
from app.core.deps import get_db, require_user
from app.core.templating import templates
from app.main import create_app
from app.modules.catalog import service as catalog_service
from app.modules.drl import web as drl_web
from app.modules.ingestion import web as ingestion_web
from app.modules.profile import service as profile_service
from app.modules.profile import web as profile_web
from app.modules.tracker import web as tracker_web
from app.modules.verification import web as verification_web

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


def test_the_catalog_upsert_runtime_is_bound(
    unbound_catalog: None, build: Callable[[], FastAPI]
) -> None:
    build()
    assert catalog_service._upsert_io is not None


# --- start-up check of SECRET_KEY (bug bash #12) -------------------------------------------------


def test_the_app_refuses_to_start_under_a_server_without_a_secret_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def must_not_run() -> None:
        raise AssertionError("the scheduler must not be built")

    monkeypatch.setattr(jobs, "build_scheduler", must_not_run)
    app = create_app(Settings(_env_file=None, secret_key=""))  # create_app itself never fails
    with pytest.raises(RuntimeError, match="SECRET_KEY"), TestClient(app):
        pass  # entering the context runs the lifespan, like uvicorn does


# --- TEMPORARY "/" (bug bash #13): delete these tests with the stopgap -----------------------------


USER = CurrentUser(id=uuid4(), email="sv@example.com", display_name=None)


def _home_client(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch, *, onboarded: bool
) -> TestClient:
    app = build()
    app.dependency_overrides[require_user] = lambda: USER
    app.dependency_overrides[get_db] = lambda: None  # get_profile is replaced below
    monkeypatch.setattr(
        profile_service,
        "get_profile",
        lambda db, user_id: SimpleNamespace(onboarding_completed=onboarded),
    )
    monkeypatch.setitem(
        templates.env.globals, "regulation_footer", lambda: None
    )  # no database here
    return TestClient(app, follow_redirects=False)


def test_home_stopgap_sends_a_new_user_to_onboarding(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _home_client(build, monkeypatch, onboarded=False).get("/")
    assert (response.status_code, response.headers["location"]) == (303, "/onboarding")


def test_home_stopgap_shows_a_page_to_an_onboarded_user(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _home_client(build, monkeypatch, onboarded=True).get("/")
    assert response.status_code == 200
    assert "Trang chủ" in response.text
    assert 'href="/dashboard"' in response.text


def test_home_stopgap_needs_a_login(build: Callable[[], FastAPI]) -> None:
    response = TestClient(build(), follow_redirects=False).get("/")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


# --- M9 routers (bug bash #2) ----------------------------------------------------------------------


def _routes(router: object) -> set[tuple[str, str]]:
    """(METHOD, path) of every route of a router."""
    return {
        (method, route.path)
        for route in router.routes  # type: ignore[attr-defined]
        for method in sorted(route.methods or ())
        if method not in {"HEAD", "OPTIONS"}
    }


def test_create_app_includes_every_m9_route(build: Callable[[], FastAPI]) -> None:
    paths = build().openapi()["paths"]
    wanted = _routes(ingestion_web.router) | _routes(verification_web.router)
    assert wanted, "M9 routers have no routes"
    for method, path in wanted:
        assert method.lower() in paths.get(path, {}), f"{method} {path} is not wired"
    for path in ("/submit", "/confirm/{activity_id}", "/tasks", "/reports/{task_id}"):
        assert path in paths


def test_module_routers_define_no_route_twice() -> None:
    """Two routers answering the same (method, path): the first included would hide the second."""
    routers = {
        "profile": profile_web.router,
        "tracker": tracker_web.router,
        "drl": drl_web.router,
        "ingestion": ingestion_web.router,
        "verification": verification_web.router,
    }
    owner: dict[tuple[str, str], str] = {}
    clashes: list[str] = []
    for name, router in routers.items():
        for key in _routes(router):
            if key in owner:
                clashes.append(f"{key} in {owner[key]} and {name}")
            owner[key] = name
    assert clashes == []


def test_activities_new_is_matched_before_a_future_activity_id_route() -> None:
    """``/activities/new`` (M9) must stay reachable when M6 adds ``/activities/{id}`` (include order)."""
    assert ("GET", "/activities/new") in _routes(ingestion_web.router)
