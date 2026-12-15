"""Authorization test framework (AUTH-02, IO-54, IO-65, IO §9). Owner: M1; every module owner adds routes.

Two guarantees are checked for every route that serves a user's own data:
1. ANOTHER logged-in user gets 404, not 403 and not the data, and the 404 looks exactly like the
   404 for an id that does not exist (no way to learn that the object exists, IO-54).
2. An ANONYMOUS request is sent to the login page (IO-65).

HOW A MODULE OWNER ADDS A ROUTE
Append one ``AuthzCase`` to ``AUTHZ_CASES`` below. ``setup(db, owner_id)`` creates one resource that
belongs to ``owner_id`` using YOUR module's service or seed code, and returns the URL path of the
route that serves it. For a POST route give ``method="POST"`` and the form fields in ``form``; the
CSRF token is added for you. Example (M8, tracker):

    AuthzCase(
        name="tracker-evidence",
        setup=lambda db, owner_id: f"/tracker/{make_participation(db, owner_id)}/evidence",
        method="POST",
        form={"kind": "note", "text": "x"},
        missing_path=f"/tracker/{uuid.uuid4()}/evidence",
    )

``setup`` is called inside a session that is committed afterwards. ``missing_path`` is optional but
recommended: it is the same route with an id that does not exist, and the foreign user's answer
must be identical (status and page) to it. ``owner_ok_statuses`` lists what the OWNER may get
(200 or a 303 by default).

The framework tests itself (``test_framework_*``) with toy routes, including routes that leak, so a
broken helper cannot pass silently. ``test_every_route_is_public_or_requires_login`` checks, for
every route of the real app, that an anonymous request is redirected to /login (IO-65); a module
router that was included without ``dependencies=[Depends(require_user)]`` fails it.

ADMIN AREA (Planning 05, Plan 3 RBAC; M3)
``test_every_admin_route_requires_admin`` checks that every ``/admin`` route of the real app passes
through ``require_admin`` (an admin router must be included with
``dependencies=[Depends(require_admin)]``). The ``test_admin_*`` tests then check the real role logic
on the database: anonymous -> /login, regular user -> 403 (also for HTMX), admin -> 200, and any
role change (promotion or demotion) logs the user out on the next request (T1.15 session role).
"""

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import time, timedelta
from uuid import UUID

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from app.config import Settings
from app.contracts.common import CurrentUser
from app.contracts.enums import (
    ActivityStatus,
    BusySlotKind,
    ConfidenceLevel,
    FetchStatus,
    InputType,
    NotificationType,
    RawStatus,
)
from app.contracts.notifications import NotificationPayload
from app.contracts.profile import BusySlotCreate
from app.core import timeutil
from app.core.deps import require_admin, require_user
from app.core.errors import AppError, NotFoundError, NotSubmitterError, UnauthenticatedError
from app.main import create_app
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement
from app.models.platform import User
from app.models.tracker import Participation
from app.modules.notifications import service as notifications_service
from app.modules.profile import service as profile_service
from app.modules.tracker import service as tracker_service

HTMX = {"HX-Request": "true"}
SAMPLE_ID = "00000000-0000-0000-0000-000000000001"
PATH_PARAM = re.compile(r"\{[^}]+\}")
PUBLIC_ROUTES = frozenset(
    {
        ("GET", "/"),
        ("GET", "/login"),
        ("POST", "/login"),
        ("GET", "/register"),
        ("POST", "/register"),
        ("GET", "/register/confirm"),
        ("POST", "/register/confirm"),
        ("GET", "/forgot-password"),
        ("POST", "/forgot-password"),
        ("GET", "/reset-password"),
        ("POST", "/reset-password"),
        ("GET", "/about"),
        ("GET", "/privacy"),
        ("GET", "/terms"),
        ("GET", "/health"),
        # Guests may browse the catalogue (2026-12-08): published activities only.
        ("GET", "/activities"),
        ("GET", "/activities/{activity_id}"),
    }
)


@dataclass(frozen=True)
class AuthzCase:
    """One route that serves or changes a user's own data."""

    name: str
    setup: Callable[[Session, UUID], str]
    method: str = "GET"
    form: dict[str, str] | None = None
    htmx: bool = False
    missing_path: str | None = None
    owner_ok_statuses: tuple[int, ...] = (200, 303)
    # Expected to fail until another task lands (strict xfail: it fails loudly once it passes,
    # so the mark is removed then). Say which task and why.
    waiting_for: str | None = None


# --- setups: one resource owned by owner_id, created through the owner module's service --------


def _busy_slot(db: Session, owner_id: UUID) -> UUID:
    """M8 profile: a weekly busy slot in the owner's term."""
    term = profile_service.resolve_term(db, owner_id)
    slot = BusySlotCreate(
        kind=BusySlotKind.WEEKLY, weekday=5, start_time=time(7), end_time=time(9), label="CTDL"
    )
    return profile_service.add_busy_slot(db, owner_id, term.id, slot).id


def _published_activity(db: Session) -> UUID:
    """A published activity next week (public catalog data; no M6 flow is under test here)."""
    activity = Activity(
        title="Ngày hội Hiến máu (authz)",
        status=ActivityStatus.PUBLISHED.value,
        confidence_level=ConfidenceLevel.HIGH.value,
        start_at=timeutil.now() + timedelta(days=7),
        start_has_time=True,
        roles_offered=["participant"],
    )
    db.add(activity)
    db.flush()
    return activity.id


def _pending_activity(db: Session, owner_id: UUID) -> UUID:
    """An unconfirmed activity that only its submitter may see (INV-10)."""
    activity = Activity(
        title="Hoạt động chờ xác nhận (authz)",
        status=ActivityStatus.PENDING_CONFIRMATION.value,
        confidence_level=ConfidenceLevel.HIGH.value,
        start_at=timeutil.now() + timedelta(days=7),
        start_has_time=True,
        roles_offered=["participant"],
        created_by=owner_id,
    )
    db.add(activity)
    db.flush()
    return activity.id


def _participation(db: Session, owner_id: UUID) -> UUID:
    """M8 tracker: the owner tracks a published activity (status "interested")."""
    return tracker_service.track(db, owner_id, _published_activity(db)).id


def _attended_participation(db: Session, owner_id: UUID) -> UUID:
    """M8 tracker: evidence is only accepted for an "attended" participation (Plan 9)."""
    pid = _participation(db, owner_id)
    db.get(Participation, pid).status = "attended"
    db.flush()
    return pid


def _raw_announcement(db: Session, owner_id: UUID) -> UUID:
    """M9 ingestion: a processed text announcement submitted by the owner."""
    row = RawAnnouncement(
        input_type=InputType.TEXT.value,
        submitted_by=owner_id,
        raw_text="Thông báo hoạt động dùng cho kiểm thử quyền truy cập.",
        content_hash="0" * 64,
        reference_date=timeutil.to_local(timeutil.now()).date(),
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        status=RawStatus.DONE.value,
    )
    db.add(row)
    db.flush()
    return row.id


def _notification(db: Session, owner_id: UUID) -> UUID:
    """M4 notifications: a delivered notification of the owner (``due_at=None`` delivers at once).

    ``verification_needed`` needs only a task id in the payload (no activity row), and the service builds
    the dedupe key itself (ADR-16).
    """
    notifications_service.notify(
        db,
        owner_id,
        NotificationType.VERIFICATION_NEEDED,
        None,
        "Cần xác nhận thông tin (authz)",
        "Thông báo dùng cho kiểm thử quyền truy cập.",
        payload=NotificationPayload(task_id=uuid.uuid4()),
    )
    return notifications_service.list_notifications(db, owner_id)[0].id


# Module owners: add your cases here (see the module docstring).
AUTHZ_CASES: list[AuthzCase] = [
    AuthzCase(
        name="profile-busy-slot-delete",
        setup=lambda db, owner_id: f"/profile/busy-slots/{_busy_slot(db, owner_id)}/delete",
        method="POST",
        missing_path=f"/profile/busy-slots/{uuid.uuid4()}/delete",
    ),
    AuthzCase(
        name="tracker-transition",
        setup=lambda db, owner_id: f"/tracker/{_participation(db, owner_id)}/transition",
        method="POST",
        form={"to_status": "planned"},
        missing_path=f"/tracker/{uuid.uuid4()}/transition",
    ),
    AuthzCase(
        name="tracker-evidence",
        setup=lambda db, owner_id: f"/tracker/{_attended_participation(db, owner_id)}/evidence",
        method="POST",
        form={"kind": "note", "text": "Ghi chú minh chứng"},
        missing_path=f"/tracker/{uuid.uuid4()}/evidence",
    ),
    AuthzCase(
        name="ingestion-submission",
        setup=lambda db, owner_id: f"/submissions/{_raw_announcement(db, owner_id)}",
        missing_path=f"/submissions/{uuid.uuid4()}",
    ),
    AuthzCase(
        name="ingestion-submission-status",
        setup=lambda db, owner_id: f"/partials/submission-status/{_raw_announcement(db, owner_id)}",
        missing_path=f"/partials/submission-status/{uuid.uuid4()}",
    ),
    AuthzCase(
        name="notifications-mark-read",
        setup=lambda db, owner_id: f"/notifications/{_notification(db, owner_id)}/read",
        method="POST",
        missing_path=f"/notifications/{uuid.uuid4()}/read",
    ),
    AuthzCase(
        name="calendar-add-to-calendar-partial",
        setup=lambda db, owner_id: f"/partials/add-to-calendar/{_participation(db, owner_id)}",
        htmx=True,
        missing_path=f"/partials/add-to-calendar/{uuid.uuid4()}",
    ),
    AuthzCase(
        name="calendar-modal-pending-activity",
        setup=lambda db, owner_id: f"/calendar/modal/activity/{_pending_activity(db, owner_id)}",
        htmx=True,
        missing_path=f"/calendar/modal/activity/{uuid.uuid4()}",
    ),
]


def _case_params() -> list[object]:
    return [
        pytest.param(
            case,
            id=case.name,
            marks=[pytest.mark.xfail(reason=case.waiting_for, strict=True, raises=RuntimeError)]
            if case.waiting_for
            else [],
        )
        for case in AUTHZ_CASES
    ]


# ------------------------------------------------------------------------------ the helper


def _send(
    client: TestClient, case: AuthzCase, path: str, csrf_of: Callable[[TestClient], str]
) -> Response:
    headers = dict(HTMX) if case.htmx else {}
    if case.method.upper() == "GET":
        return client.get(path, headers=headers)
    data = dict(case.form or {}) | {"csrf_token": csrf_of(client)}
    return client.request(case.method.upper(), path, data=data, headers=headers)


def _comparable(response: Response) -> tuple[int, str]:
    """Status and body with the per-request ID masked, so two 404 pages can be compared."""
    request_id = response.headers.get("x-request-id", "")
    body = response.text.replace(request_id, "<request-id>") if request_id else response.text
    return response.status_code, body


def _is_login_redirect(response: Response) -> bool:
    if response.status_code == 303 and response.headers.get("location", "").startswith("/login"):
        return True
    return response.headers.get("hx-redirect", "").startswith("/login")


def assert_foreign_user_gets_404(
    *,
    case: AuthzCase,
    path: str,
    owner: TestClient,
    other: TestClient,
    anonymous: TestClient,
    csrf_of: Callable[[TestClient], str],
) -> None:
    """Run the checks of the module docstring for one resource.

    Order matters: the foreign user and the anonymous visitor go FIRST, the owner LAST. A POST that
    deletes or changes the resource would otherwise turn a missing authorization check into a
    "404 because it is already gone" that looks like a pass, and the final owner request proves the
    earlier attempts changed nothing.
    """
    theirs = _send(other, case, path, csrf_of)
    assert theirs.status_code == 404, (
        f"{case.name}: another user got {theirs.status_code} for {case.method} {path}; "
        "expected 404 (IO-54: not 403, and never the data)"
    )
    if case.missing_path is not None:
        nothing = _send(other, case, case.missing_path, csrf_of)
        assert _comparable(theirs) == _comparable(nothing), (
            f"{case.name}: the 404 for someone else's object differs from the 404 for a missing "
            "id; that tells a user the object exists (IO-54)"
        )
    anonymous_response = _send(anonymous, case, path, csrf_of)
    assert _is_login_redirect(anonymous_response), (
        f"{case.name}: an anonymous request got {anonymous_response.status_code}; "
        "expected a redirect to /login (IO-65)"
    )
    mine = _send(owner, case, path, csrf_of)
    assert mine.status_code in case.owner_ok_statuses, (
        f"{case.name}: the owner got {mine.status_code}, expected one of "
        f"{case.owner_ok_statuses}; fix the setup of the case or the route"
    )


@pytest.fixture
def run_case(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    make_client: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> Callable[[AuthzCase], None]:
    """``run_case(case)``: create the owner's resource and run ``assert_foreign_user_gets_404``."""

    def _run(case: AuthzCase) -> None:
        owner_id = make_user("owner@example.com")
        with session_factory() as db:
            path = case.setup(db, owner_id)
            db.commit()
        assert_foreign_user_gets_404(
            case=case,
            path=path,
            owner=login_as("owner@example.com"),
            other=login_as("other@example.com"),
            anonymous=make_client(),
            csrf_of=csrf_for,
        )

    return _run


# ----------------------------------------------------------------- the cases of the modules


def test_there_is_no_duplicate_case_name() -> None:
    names = [case.name for case in AUTHZ_CASES]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("case", _case_params())
def test_foreign_user_gets_404_and_anonymous_is_redirected(
    case: AuthzCase, run_case: Callable[[AuthzCase], None]
) -> None:
    run_case(case)


# ---------------------------------------------------- the framework tests itself with toy routes


@pytest.fixture
def notes(app: FastAPI) -> dict[UUID, UUID]:
    """Toy routes over an in-memory ``note id -> owner id`` map: one correct, four broken."""
    store: dict[UUID, UUID] = {}

    @app.get("/toy/notes/{note_id}")
    def correct(note_id: UUID, user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        if store.get(note_id) != user.id:
            raise NotFoundError()
        return {"note": str(note_id)}

    @app.post("/toy/notes/{note_id}/archive")
    def correct_post(note_id: UUID, user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        if store.get(note_id) != user.id:
            raise NotFoundError()
        del store[note_id]
        return {"archived": str(note_id)}

    @app.get("/toy/leaky/{note_id}")
    def leaky(note_id: UUID, user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        return {"note": str(note_id)}  # forgot the owner check

    @app.get("/toy/forbidden/{note_id}")
    def forbidden(note_id: UUID, user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        if store.get(note_id) != user.id:
            raise NotSubmitterError()  # 403 tells the user the object exists
        return {"note": str(note_id)}

    @app.get("/toy/oracle/{note_id}")
    def oracle(note_id: UUID, user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        if note_id in store and store[note_id] != user.id:
            raise NotFoundError("Ghi chú này thuộc về người khác.")  # different text: an oracle
        if store.get(note_id) != user.id:
            raise NotFoundError()
        return {"note": str(note_id)}

    @app.get("/toy/public/{note_id}")
    def public(note_id: UUID) -> dict[str, str]:
        return {"note": str(note_id)}  # forgot require_user

    return store


def _toy_case(
    notes: dict[UUID, UUID], route: str, *, method: str = "GET", with_missing: bool = True, **extra
) -> AuthzCase:
    def setup(db: Session, owner_id: UUID) -> str:
        note_id = uuid.uuid4()
        notes[note_id] = owner_id
        return f"/toy/{route}/{note_id}" + ("/archive" if method == "POST" else "")

    suffix = "/archive" if method == "POST" else ""
    missing = f"/toy/{route}/{uuid.uuid4()}{suffix}" if with_missing else None
    return AuthzCase(name=f"toy-{route}", setup=setup, method=method, missing_path=missing, **extra)


def test_framework_passes_a_correct_get_route(
    notes: dict[UUID, UUID], run_case: Callable[[AuthzCase], None]
) -> None:
    run_case(_toy_case(notes, "notes"))


def test_framework_passes_a_correct_htmx_route(
    notes: dict[UUID, UUID], run_case: Callable[[AuthzCase], None]
) -> None:
    run_case(_toy_case(notes, "notes", htmx=True))


def test_framework_passes_a_correct_post_route_with_csrf(
    notes: dict[UUID, UUID], run_case: Callable[[AuthzCase], None]
) -> None:
    run_case(_toy_case(notes, "notes", method="POST"))


def test_framework_detects_a_route_that_serves_other_users_data(
    notes: dict[UUID, UUID], run_case: Callable[[AuthzCase], None]
) -> None:
    with pytest.raises(AssertionError, match="another user got 200"):
        run_case(_toy_case(notes, "leaky", with_missing=False))


def test_framework_detects_403_instead_of_404(
    notes: dict[UUID, UUID], run_case: Callable[[AuthzCase], None]
) -> None:
    with pytest.raises(AssertionError, match="another user got 403"):
        run_case(_toy_case(notes, "forbidden", with_missing=False))


def test_framework_detects_a_404_that_reveals_the_object_exists(
    notes: dict[UUID, UUID], run_case: Callable[[AuthzCase], None]
) -> None:
    with pytest.raises(AssertionError, match="differs from the 404 for a missing id"):
        run_case(_toy_case(notes, "oracle"))


def test_framework_detects_a_route_without_login(
    notes: dict[UUID, UUID], run_case: Callable[[AuthzCase], None]
) -> None:
    """The public toy route also leaks to other users, so that check fails first; either is a fail."""
    with pytest.raises(AssertionError):
        run_case(_toy_case(notes, "public", with_missing=False))


def test_framework_detects_an_owner_who_cannot_reach_the_resource(
    notes: dict[UUID, UUID], run_case: Callable[[AuthzCase], None]
) -> None:
    """A case whose setup registers the note for somebody else would otherwise pass vacuously."""
    case = _toy_case(notes, "notes")
    broken = AuthzCase(
        name="toy-broken-setup",
        setup=lambda db, owner_id: case.setup(db, uuid.uuid4()),
        missing_path=case.missing_path,
    )
    with pytest.raises(AssertionError, match="the owner got 404"):
        run_case(broken)


def test_framework_post_runs_the_foreign_attempt_before_the_owner(
    notes: dict[UUID, UUID], run_case: Callable[[AuthzCase], None]
) -> None:
    """The toy POST deletes the note: the other user's attempt must have left it in place."""
    case = _toy_case(notes, "notes", method="POST")
    run_case(case)  # passes only if the owner's archive still found the note after 'other' tried
    assert notes == {}  # and the owner's own archive did remove it


# ------------------------------------------------- IO-65: every route is public or protected

_HTTP_METHODS = frozenset({"get", "put", "post", "delete", "patch"})


def enumerate_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Every (METHOD, path) of the app, through ``app.openapi()`` (a public API).

    Newer FastAPI versions keep included routers as lazy ``_IncludedRouter`` objects, so walking
    ``app.routes`` finds only a few routes and would let the sweep pass without checking anything.
    ``openapi_url=None`` only stops SERVING the schema; ``app.openapi()`` still works. Limit: a route
    declared with ``include_in_schema=False`` is not listed (do not hide routes, or add an AuthzCase).
    """
    app.openapi_schema = None  # the schema is cached: rebuild it, routes may have been added since
    paths = app.openapi()["paths"]
    return sorted(
        (method.upper(), path)
        for path, operations in paths.items()
        for method in operations
        if method in _HTTP_METHODS
    )


def unprotected_routes(app: FastAPI) -> list[str]:
    """Routes that an anonymous visitor (with a valid anonymous session) can use without logging in.

    ``require_user`` is replaced by a stub that records the call and raises ``UnauthenticatedError``.
    Every non-public route is then called as an anonymous user who HAS a session and a CSRF token
    (otherwise ``csrf_protect`` would redirect a POST first and hide a missing guard). A route is
    reported when the stub was NEVER called (the route does not depend on ``require_user``, at any
    depth, per route or per ``include_router(dependencies=...)``), or when the answer is not a
    redirect to /login. The first condition is what catches a route like logout, whose normal answer
    is itself a redirect to /login. Mounts such as /static are public by design.
    """
    client = TestClient(app, follow_redirects=False, raise_server_exceptions=False)
    match = re.search(r'name="csrf_token" value="([^"]*)"', client.get("/login").text)
    assert match, "the login form has no CSRF token"
    headers = {"X-CSRF-Token": match.group(1)}
    reached: list[str] = []

    def recording_guard(request: Request) -> CurrentUser:
        reached.append(request.url.path)
        raise UnauthenticatedError()

    problems: list[str] = []
    app.dependency_overrides[require_user] = recording_guard
    try:
        for method, route_path in enumerate_routes(app):
            if (method, route_path) in PUBLIC_ROUTES:
                continue
            reached.clear()
            response = client.request(
                method, PATH_PARAM.sub(SAMPLE_ID, route_path), headers=headers
            )
            if not reached:
                problems.append(
                    f"{method} {route_path} -> never reached require_user (got {response.status_code})"
                )
            elif not _is_login_redirect(response):
                problems.append(
                    f"{method} {route_path} -> {response.status_code}, not a redirect to /login"
                )
    finally:
        app.dependency_overrides.pop(require_user, None)
    return problems


def _bare_app() -> FastAPI:
    return create_app(Settings(_env_file=None, secret_key="s" * 32))


def test_the_sweep_really_sees_the_routes_of_the_app() -> None:
    """Guard against a vacuous pass: if enumeration silently finds nothing, the sweep proves nothing."""
    routes = set(enumerate_routes(_bare_app()))
    expected = {
        ("GET", "/login"),
        ("POST", "/login"),
        ("GET", "/register"),
        ("POST", "/register"),
        ("GET", "/register/confirm"),
        ("POST", "/register/confirm"),
        ("GET", "/forgot-password"),
        ("POST", "/forgot-password"),
        ("GET", "/reset-password"),
        ("POST", "/reset-password"),
        ("POST", "/logout"),
        ("GET", "/health"),
    }
    assert expected <= routes


def test_every_route_is_public_or_requires_login() -> None:
    assert unprotected_routes(_bare_app()) == []


def test_the_sweep_flags_routes_that_forgot_require_user() -> None:
    app = _bare_app()

    @app.get("/oops/{thing_id}")
    def oops_get(thing_id: str) -> dict[str, bool]:
        return {"ok": True}

    @app.post("/oops")
    def oops_post() -> dict[str, bool]:
        return {"ok": True}

    problems = unprotected_routes(app)
    assert len(problems) == 2
    assert any(
        problem.startswith("GET /oops/{thing_id} -> never reached require_user")
        for problem in problems
    )
    assert any(
        problem.startswith("POST /oops -> never reached require_user") for problem in problems
    )


def test_the_sweep_is_not_fooled_by_a_route_that_redirects_to_login_itself() -> None:
    """Logout answers 303 /login by design; without require_user it must still be flagged."""
    app = _bare_app()

    @app.post("/fake-logout")
    def fake_logout() -> Response:
        return RedirectResponse("/login", status_code=303)

    assert unprotected_routes(app) == ["POST /fake-logout -> never reached require_user (got 303)"]


def test_a_module_router_included_with_require_user_passes_the_sweep() -> None:
    """The way T1.4 must include every module router (see the comment in app/main.py)."""
    app = _bare_app()
    router = APIRouter()

    @router.get("/things/{thing_id}")
    def read_thing(thing_id: str) -> dict[str, bool]:  # no per-route dependency on purpose
        return {"ok": True}

    @router.post("/things")
    def create_thing() -> dict[str, bool]:
        return {"ok": True}

    app.include_router(router, prefix="/api-less", dependencies=[Depends(require_user)])
    assert ("GET", "/api-less/things/{thing_id}") in enumerate_routes(
        app
    )  # prefix and include seen
    assert unprotected_routes(app) == []


# --------------------------------- Plan 3 RBAC: every /admin route needs require_admin (M3)

ADMIN_PREFIX = "/admin"
FORBIDDEN_VI = "Bạn không có quyền truy cập khu vực quản trị."
ADMIN_EMAIL = "admin@example.com"


def is_admin_path(path: str) -> bool:
    """``/admin`` itself or anything below it; ``/administration`` is not the admin area."""
    return path == ADMIN_PREFIX or path.startswith(ADMIN_PREFIX + "/")


def admin_routes(app: FastAPI) -> list[tuple[str, str]]:
    return [(method, path) for method, path in enumerate_routes(app) if is_admin_path(path)]


def routes_without_admin_guard(app: FastAPI) -> list[str]:
    """``/admin`` routes that a logged-in regular user reaches without passing ``require_admin``.

    ``require_user`` is replaced by a regular user (so a route that only needs a login gets through)
    and ``require_admin`` by a stub that records the call and answers 403. A route is reported when
    the stub is never called: the route, or the router it belongs to, forgot
    ``Depends(require_admin)`` or checks the role some other way. The real role logic is checked on
    the database by the ``test_admin_*`` tests.
    """
    client = TestClient(app, follow_redirects=False, raise_server_exceptions=False)
    match = re.search(r'name="csrf_token" value="([^"]*)"', client.get("/login").text)
    assert match, "the login form has no CSRF token"
    headers = {"X-CSRF-Token": match.group(1)}
    reached: list[str] = []

    def regular_user() -> CurrentUser:
        return CurrentUser(id=UUID(SAMPLE_ID), email="user@example.com", display_name="user")

    def recording_admin_guard(request: Request) -> CurrentUser:
        reached.append(request.url.path)
        raise AppError("forbidden", FORBIDDEN_VI, status=403)

    problems: list[str] = []
    app.dependency_overrides[require_user] = regular_user
    app.dependency_overrides[require_admin] = recording_admin_guard
    try:
        for method, route_path in admin_routes(app):
            reached.clear()
            response = client.request(
                method, PATH_PARAM.sub(SAMPLE_ID, route_path), headers=headers
            )
            if not reached:
                problems.append(
                    f"{method} {route_path} -> never reached require_admin "
                    f"(got {response.status_code})"
                )
    finally:
        app.dependency_overrides.pop(require_user, None)
        app.dependency_overrides.pop(require_admin, None)
    return problems


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/admin", True),
        ("/admin/moderation", True),
        ("/admin/crawler", True),
        ("/admin/moderation/{activity_id}/approve", True),
        ("/administration", False),
        ("/profile/admin", False),
        ("/", False),
    ],
)
def test_is_admin_path(path: str, expected: bool) -> None:
    assert is_admin_path(path) is expected


def test_the_admin_sweep_sees_the_admin_area() -> None:
    """Guard against a vacuous pass: the sweep must find at least the admin home page."""
    assert ("GET", "/admin") in admin_routes(_bare_app())


def test_every_admin_route_requires_admin() -> None:
    assert routes_without_admin_guard(_bare_app()) == []


def test_the_admin_sweep_flags_admin_routes_without_the_guard() -> None:
    app = _bare_app()

    @app.get("/admin/oops")
    def oops() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/admin/oops/{thing_id}", dependencies=[Depends(require_user)])
    def oops_login_only(thing_id: str) -> dict[str, bool]:  # a login is not enough
        return {"ok": True}

    problems = routes_without_admin_guard(app)
    assert len(problems) == 2
    assert any(p.startswith("GET /admin/oops -> never reached require_admin") for p in problems)
    assert any(
        p.startswith("POST /admin/oops/{thing_id} -> never reached require_admin") for p in problems
    )


def test_an_admin_router_included_with_require_admin_passes_the_sweep() -> None:
    """The way Plan 4 must include the moderation router."""
    app = _bare_app()
    router = APIRouter()

    @router.get("/queue/{item_id}")
    def read_item(item_id: str) -> dict[str, bool]:  # no per-route dependency on purpose
        return {"ok": True}

    @router.post("/queue")
    def decide() -> dict[str, bool]:
        return {"ok": True}

    app.include_router(router, prefix="/admin", dependencies=[Depends(require_admin)])
    assert ("GET", "/admin/queue/{item_id}") in admin_routes(app)
    assert routes_without_admin_guard(app) == []


@pytest.fixture
def admin_client(make_user: Callable[..., UUID], login_as: Callable[..., TestClient]) -> TestClient:
    """A client logged in as a user whose ``role`` is ``admin`` in the database."""
    make_user(ADMIN_EMAIL, role="admin")
    return login_as(ADMIN_EMAIL)


def _admin_pages(app: FastAPI) -> list[str]:
    """GET admin routes without path parameters: they can be opened as they are."""
    return [path for method, path in admin_routes(app) if method == "GET" and "{" not in path]


def test_admin_pages_answer_by_role(
    app: FastAPI,
    admin_client: TestClient,
    login_as: Callable[..., TestClient],
    make_client: Callable[..., TestClient],
) -> None:
    pages = _admin_pages(app)
    assert pages, "no GET /admin page to check"
    user = login_as("user@example.com")
    anonymous = make_client()
    for path in pages:
        assert _is_login_redirect(anonymous.get(path)), f"anonymous GET {path} must go to /login"
        assert _is_login_redirect(anonymous.get(path, headers=HTMX)), f"anonymous HTMX GET {path}"
        mine = user.get(path)
        assert mine.status_code == 403, f"regular user GET {path} got {mine.status_code}"
        assert FORBIDDEN_VI in mine.text
        assert user.get(path, headers=HTMX).status_code == 403, f"regular user HTMX GET {path}"
        assert admin_client.get(path).status_code == 200, f"admin GET {path}"


def test_admin_link_is_shown_to_admins_only(
    admin_client: TestClient, login_as: Callable[..., TestClient]
) -> None:
    """Hiding the link is cosmetic (the server check is what protects), but users must not see it."""
    user = login_as("user@example.com")
    assert 'href="/admin"' not in user.get("/notifications").text
    assert 'href="/admin"' in admin_client.get("/notifications").text
    activities = admin_client.get("/activities")
    assert activities.status_code == 200
    assert 'href="/admin"' in activities.text
    assert 'href="/admin"' not in user.get("/activities").text


def test_a_demoted_admin_is_logged_out_on_the_next_request(
    admin_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """T1.15: a session stores the role it was opened with; any role change revokes it."""
    assert admin_client.get("/admin").status_code == 200
    with session_factory() as db:
        db.execute(update(User).where(User.email == ADMIN_EMAIL).values(role="user"))
        db.commit()
    assert _is_login_redirect(admin_client.get("/admin"))


def test_a_promoted_user_must_log_in_again_to_get_in(
    login_as: Callable[..., TestClient], session_factory: sessionmaker[Session]
) -> None:
    """Promotion also revokes the old session; the new session carries the admin role."""
    email = "soon-admin@example.com"
    user = login_as(email)
    assert user.get("/admin").status_code == 403
    with session_factory() as db:
        db.execute(update(User).where(User.email == email).values(role="admin"))
        db.commit()
    assert _is_login_redirect(user.get("/admin"))
    assert login_as(email).get("/admin").status_code == 200
