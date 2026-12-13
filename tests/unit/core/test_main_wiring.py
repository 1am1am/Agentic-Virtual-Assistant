"""Wiring of create_app() (T1.4 parts 2-3): catalog runtime, drl and notifications routers, scheduler lifespan.

Owner: M1 | Layer: test
T1.12.4: the localhost redirect is off in production.
No database is needed: create_app() must not touch it. The catalog bindings are module globals of
M6's service, so each test starts from an unbound catalog (monkeypatch restores the old values).
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import jobs
from app.config import AppEnv, Settings
from app.contracts.common import CurrentUser
from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationDTO, NotificationPayload
from app.contracts.recommendation import RecommendationList
from app.core import events, timeutil
from app.core.deps import get_db, require_user
from app.core.errors import NotFoundError
from app.core.middleware import LocalhostRedirectMiddleware, RequestContextMiddleware
from app.core.security import (
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    SessionData,
    csrf_token,
    encode_session,
)
from app.core.templating import templates
from app.main import create_app
from app.modules.calendar import service as calendar_service
from app.modules.calendar import web as calendar_web
from app.modules.catalog import service as catalog_service
from app.modules.drl import service as drl_service
from app.modules.drl import web as drl_web
from app.modules.ingestion import web as ingestion_web
from app.modules.notifications import web as notifications_web
from app.modules.notifications.service import DeliveredNotification
from app.modules.profile import service as profile_service
from app.modules.profile import web as profile_web
from app.modules.recommendation import service as recommendation_service
from app.modules.recommendation import web as recommendation_web
from app.modules.tracker import service as tracker_service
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


# --- M7 home page ("/") ---------------------------------------------------------------------------


USER = CurrentUser(id=uuid4(), email="sv@example.com", display_name=None)


def _stub_home_services(monkeypatch: pytest.MonkeyPatch, *, onboarded: bool) -> None:
    monkeypatch.setattr(
        profile_service,
        "get_profile",
        lambda db, user_id: SimpleNamespace(
            onboarding_completed=onboarded,
            faculty_code="cntt" if onboarded else None,
            interest_tags=[],
        ),
    )
    monkeypatch.setattr(
        profile_service,
        "resolve_term",
        lambda db, user_id: SimpleNamespace(id=uuid4()),
    )
    monkeypatch.setattr(drl_service, "get_score_summary", lambda db, user_id, term_id: None)
    monkeypatch.setattr(
        recommendation_service,
        "get_recommendations",
        lambda db, user_id, filters=None: RecommendationList(
            items=[],
            target_reached=False,
            calendar_connected=False,
            generated_at=timeutil.now(),
        ),
    )
    monkeypatch.setattr(
        tracker_service, "list_participations", lambda db, user_id, statuses=None: []
    )
    monkeypatch.setattr(calendar_service, "get_connection", lambda db, user_id: None)
    monkeypatch.setattr(profile_service, "get_busy_intervals", lambda *args: [])


def _home_client(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch, *, onboarded: bool
) -> TestClient:
    app = build()
    app.dependency_overrides[require_user] = lambda: USER
    app.dependency_overrides[get_db] = lambda: None
    _stub_home_services(monkeypatch, onboarded=onboarded)
    monkeypatch.setitem(
        templates.env.globals, "regulation_footer", lambda: None
    )  # no database here
    return TestClient(app, follow_redirects=False)


def test_home_sends_a_new_user_to_onboarding(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _home_client(build, monkeypatch, onboarded=False).get("/")
    assert (response.status_code, response.headers["location"]) == (303, "/onboarding")


def test_home_shows_a_page_to_an_onboarded_user(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _home_client(build, monkeypatch, onboarded=True).get("/")
    assert response.status_code == 200
    assert "Trang chủ" in response.text
    assert 'href="/dashboard"' in response.text
    assert 'href="/recommendations"' in response.text


def test_anonymous_home_renders_public_landing_page(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def fail_if_called() -> None:
        nonlocal calls
        calls += 1
        raise AssertionError("regulation_footer must not run on anonymous landing")

    monkeypatch.setitem(templates.env.globals, "regulation_footer", fail_if_called)
    response = TestClient(build(), follow_redirects=False).get("/")
    assert response.status_code == 200
    assert calls == 0
    assert "CampusQuest" in response.text
    assert 'href="/login"' in response.text
    assert 'href="/register"' in response.text
    assert 'href="/privacy"' in response.text
    assert 'href="/terms"' in response.text


@pytest.mark.parametrize(
    ("path", "heading"),
    [
        ("/privacy", "Chính sách quyền riêng tư"),
        ("/terms", "Điều khoản sử dụng"),
    ],
)
def test_legal_pages_are_public_and_skip_regulation_lookup(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch, path: str, heading: str
) -> None:
    def fail_if_called() -> None:
        raise AssertionError("regulation_footer must not run on legal pages")

    monkeypatch.setitem(templates.env.globals, "regulation_footer", fail_if_called)
    response = TestClient(build(), follow_redirects=False).get(path)
    assert response.status_code == 200
    assert heading in response.text
    assert 'href="/privacy"' in response.text
    assert 'href="/terms"' in response.text


@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_legal_pages_link_disconnect_to_calendar_settings(
    build: Callable[[], FastAPI], path: str
) -> None:
    response = TestClient(build(), follow_redirects=False).get(path)
    assert response.status_code == 200
    main_html = response.text.split("<main", 1)[1].split("</main>", 1)[0]
    assert 'href="/calendar/settings"' in main_html
    assert 'href="/calendar"' not in main_html


@pytest.mark.parametrize("path", ["/recommendations", "/calendar"])
def test_protected_routes_still_redirect_anonymous_visitors_to_login(
    build: Callable[[], FastAPI], path: str
) -> None:
    response = TestClient(build(), follow_redirects=False).get(path)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_create_app_registers_the_recommendation_handlers(build: Callable[[], FastAPI]) -> None:
    build()
    build()  # registering twice must not double the handlers
    for event_name in ("UserContextChanged", "ActivityMerged"):
        handlers = [
            h
            for event, hs in events._subscribers.items()
            if event.__name__ == event_name
            for h in hs
            if h.__module__ == "app.modules.recommendation.handlers"
        ]
        assert len(handlers) == 1, event_name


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
    wanted = (
        _routes(ingestion_web.router)
        | _routes(verification_web.router)
        | _routes(verification_web.admin_router)
    )
    assert wanted, "M9 routers have no routes"
    for method, path in wanted:
        assert method.lower() in paths.get(path, {}), f"{method} {path} is not wired"
    for path in (
        "/submit",
        "/confirm/{activity_id}",
        "/tasks",
        "/reports/{task_id}",
        "/admin/activities",
    ):
        assert path in paths


def test_module_routers_define_no_route_twice() -> None:
    """Two routers answering the same (method, path): the first included would hide the second."""
    routers = {
        "profile": profile_web.router,
        "tracker": tracker_web.router,
        "drl": drl_web.router,
        "notifications": notifications_web.router,
        "calendar": calendar_web.router,
        "recommendation": recommendation_web.router,
        "ingestion": ingestion_web.router,
        "verification": verification_web.router,
        "verification_admin": verification_web.admin_router,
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


# --- M4 notifications router (T1.4 part 3) ---------------------------------------------------------

SECRET = "s" * 32
HTMX_HEADERS = {"HX-Request": "true"}


def test_create_app_includes_every_notifications_route(build: Callable[[], FastAPI]) -> None:
    paths = build().openapi()["paths"]
    wanted = _routes(notifications_web.router)
    assert wanted == {
        ("GET", "/notifications"),
        ("GET", "/partials/bell"),
        ("GET", "/partials/notifications/recent"),
        ("POST", "/notifications/{notification_id}/read"),
        ("POST", "/notifications/read-all"),
    }
    for method, path in wanted:
        assert method.lower() in paths.get(path, {}), f"{method} {path} is not wired"


@pytest.mark.parametrize(
    "path", ["/notifications", "/partials/bell", "/partials/notifications/recent"]
)
def test_notification_pages_need_a_login(build: Callable[[], FastAPI], path: str) -> None:
    response = TestClient(build(), follow_redirects=False).get(path)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_the_bell_partial_of_an_anonymous_htmx_request_is_hx_redirect(
    build: Callable[[], FastAPI],
) -> None:
    """The bell polls every 60 s: an expired session must not swap a login page into the navbar."""
    response = TestClient(build(), follow_redirects=False).get(
        "/partials/bell", headers=HTMX_HEADERS
    )
    assert response.status_code == 200
    assert response.headers["HX-Redirect"].startswith("/login")


def test_mark_read_posts_need_a_session(build: Callable[[], FastAPI]) -> None:
    client = TestClient(build(), follow_redirects=False)
    for path in (f"/notifications/{uuid4()}/read", "/notifications/read-all"):
        response = client.post(path)
        assert response.status_code == 303, path
        assert response.headers["location"].startswith("/login"), path


def _notification(read: bool = False) -> NotificationDTO:
    return NotificationDTO(
        id=uuid4(),
        type=NotificationType.ACTIVITY_CHANGED,
        activity_id=uuid4(),
        title_vi="Hoạt động đã đổi địa điểm",
        message_vi="Địa điểm mới: Hội trường B.",
        payload=NotificationPayload(),
        due_at=datetime(2026, 11, 28, 3, 0, tzinfo=UTC),
        read=read,
    )


def _logged_in(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, str]:
    """A client with a really signed session cookie and no database.

    ``require_user`` is replaced (it would open a DB session); the signed cookie is still real, so
    ``base.html`` sees ``is_authenticated`` (it draws the bell slot) and ``csrf_protect`` runs for real.
    """
    app = build()
    app.dependency_overrides[require_user] = lambda: USER
    app.dependency_overrides[get_db] = lambda: None
    monkeypatch.setitem(templates.env.globals, "regulation_footer", lambda: None)
    session = SessionData(csrf="c" * 43, user_id=USER.id)
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(SESSION_COOKIE_NAME, encode_session(session, SECRET))
    return client, csrf_token(session)


def test_the_notifications_page_renders_with_the_bell_slot(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _logged_in(build, monkeypatch)
    item = _notification()
    monkeypatch.setattr(
        notifications_web,
        "_notification_page",
        lambda db, uid, **kw: ([DeliveredNotification(item, item.due_at)], False),
    )
    monkeypatch.setattr(notifications_web, "unread_count", lambda db, uid: 1)
    monkeypatch.setattr(notifications_web.catalog, "get_activities", lambda db, ids: [])
    response = client.get("/notifications")
    assert response.status_code == 200
    assert "Hoạt động đã đổi địa điểm" in response.text
    # This page passes ``unread_count`` to the layout, so the bell slot of base.html is drawn with the
    # count already (no ``load``) and still polls and listens to notificationsChanged (IO §14.2).
    assert 'id="notification-bell"' in response.text
    assert 'hx-get="/partials/bell"' in response.text
    assert 'data-unread-count="1"' in response.text
    assert 'hx-trigger="every 60s, notificationsChanged from:body"' in response.text


def test_every_other_page_loads_the_bell_through_its_slot(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page without ``unread_count`` (the home page): the slot fetches /partials/bell on load."""
    client, _ = _logged_in(build, monkeypatch)
    _stub_home_services(monkeypatch, onboarded=True)
    response = client.get("/")
    assert response.status_code == 200
    assert 'id="notification-bell"' in response.text
    assert 'hx-get="/partials/bell"' in response.text
    assert 'hx-trigger="load, every 60s, notificationsChanged from:body"' in response.text


def test_the_bell_partial_shows_the_unread_count_and_does_not_load_twice(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _logged_in(build, monkeypatch)
    monkeypatch.setattr(notifications_web, "unread_count", lambda db, uid: 3)
    response = client.get("/partials/bell", headers=HTMX_HEADERS)
    assert response.status_code == 200
    assert 'data-unread-count="3"' in response.text
    assert 'hx-trigger="every 60s, notificationsChanged from:body"' in response.text  # no "load"
    assert "<html" not in response.text  # a fragment, not a page (IO-63)


def test_mark_read_of_a_foreign_notification_is_a_404(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, token = _logged_in(build, monkeypatch)

    def foreign(db: object, user_id: object, notification_id: object) -> None:
        raise NotFoundError("Không tìm thấy thông báo.")

    monkeypatch.setattr(notifications_web, "mark_read", foreign)
    response = client.post(f"/notifications/{uuid4()}/read", headers={CSRF_HEADER_NAME: token})
    assert response.status_code == 404


def test_mark_read_without_a_csrf_token_is_a_422(
    build: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _logged_in(build, monkeypatch)
    monkeypatch.setattr(notifications_web, "mark_read", lambda *a: pytest.fail("must not run"))
    assert client.post(f"/notifications/{uuid4()}/read").status_code == 422
    assert client.post("/notifications/read-all").status_code == 422


# --- production wiring (T1.12.4) -------------------------------------------------------------------

_FERNET_KEY = Fernet.generate_key().decode()


def _production_settings() -> Settings:
    """Valid production settings with every guarded field explicit (ignores .env and the shell)."""
    return Settings(
        _env_file=None,
        app_env="production",  # type: ignore[arg-type]
        secret_key=SECRET,
        calendar_token_key=_FERNET_KEY,
        public_base_url="https://campusquest.example.com",
        llm_mode="real",
        google_calendar_mode="real",
    )


def _non_production_settings(env: str) -> Settings:
    return Settings(_env_file=None, app_env=env, secret_key=SECRET)  # type: ignore[arg-type]


def _middleware_classes(app: FastAPI) -> list[type]:
    """User middleware, outermost first (``add_middleware`` inserts at index 0)."""
    return [middleware.cls for middleware in app.user_middleware]


def test_production_does_not_add_the_localhost_redirect() -> None:
    classes = _middleware_classes(create_app(_production_settings()))
    assert LocalhostRedirectMiddleware not in classes
    assert RequestContextMiddleware in classes


@pytest.mark.parametrize("env", [AppEnv.DEVELOPMENT, AppEnv.DEMO])
def test_outside_production_the_localhost_redirect_is_added(env: AppEnv) -> None:
    classes = _middleware_classes(create_app(_non_production_settings(env)))
    assert LocalhostRedirectMiddleware in classes


@pytest.mark.parametrize("env", [AppEnv.DEVELOPMENT, AppEnv.PRODUCTION])
def test_the_request_id_middleware_stays_outermost(env: AppEnv) -> None:
    settings = _production_settings() if env == AppEnv.PRODUCTION else _non_production_settings(env)
    assert _middleware_classes(create_app(settings))[0] is RequestContextMiddleware


def test_production_does_not_redirect_127_0_0_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(templates.env.globals, "regulation_footer", lambda: None)  # no database
    client = TestClient(create_app(_production_settings()), follow_redirects=False)
    response = client.get("/login", headers={"host": "127.0.0.1"})
    assert response.status_code == 200


def test_development_still_redirects_127_0_0_1_to_localhost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(templates.env.globals, "regulation_footer", lambda: None)  # no database
    client = TestClient(create_app(_non_production_settings("development")), follow_redirects=False)
    response = client.get("/login", headers={"host": "127.0.0.1"})
    assert response.status_code == 307
    assert response.headers["location"].startswith("http://localhost")
