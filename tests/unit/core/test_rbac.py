"""Unit tests for Plan 3 RBAC: require_admin, /admin, menu visibility, make_admin.py."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.contracts.common import CurrentUser
from app.core import admin_routes, deps
from app.core.errors import AppError
from app.core.templating import templates
from scripts import make_admin


def _test_app(role: str | None) -> FastAPI:
    app = FastAPI()

    @app.exception_handler(AppError)
    def _app_error_handler(_request, exc: AppError):
        from fastapi.responses import PlainTextResponse

        return PlainTextResponse(exc.message_vi, status_code=exc.status)

    app.include_router(admin_routes.router)
    empty_db = SimpleNamespace(
        execute=lambda *_a, **_kw: SimpleNamespace(all=lambda: []),
        scalars=lambda *_a, **_kw: SimpleNamespace(all=lambda: []),
    )
    app.dependency_overrides[deps.get_db] = lambda: empty_db
    if role is not None:
        uid = uuid4()
        app.dependency_overrides[deps.require_user] = lambda: CurrentUser(
            id=uid, email=f"{role}@hcmus.edu.vn", display_name=role
        )
        # Simulate DB lookup in require_admin when require_user is overridden
        app.dependency_overrides[deps.require_admin] = lambda: (
            CurrentUser(id=uid, email=f"{role}@hcmus.edu.vn", display_name=role)
            if role == "admin"
            else (_ for _ in ()).throw(
                AppError("forbidden", "Bạn không có quyền truy cập khu vực quản trị.", status=403)
            )
        )
    return app


def test_admin_route_rejects_regular_user_and_allows_admin() -> None:
    user_client = TestClient(_test_app("user"))
    resp_user = user_client.get("/admin")
    assert resp_user.status_code == 403

    admin_client = TestClient(_test_app("admin"))
    resp_admin = admin_client.get("/admin")
    assert resp_admin.status_code == 200
    assert "Khu vực quản trị" in resp_admin.text


def test_admin_home_groups_the_review_action_and_reference_links() -> None:
    response = TestClient(_test_app("admin")).get("/admin")
    page = BeautifulSoup(response.text, "html.parser")
    main = page.find("main")
    assert main is not None
    assert main.find("svg") is None
    assert main.h1.get_text(strip=True) == "Khu vực quản trị"
    assert [link["href"] for link in main.select("a[href]")] == [
        "/admin/moderation",
        "/admin/activities",
        "/sources",
        "/admin/crawler",
    ]
    primary = main.select_one('[aria-labelledby="admin-review-title"] a[role="button"]')
    assert primary is not None and primary["href"] == "/admin/moderation"
    assert primary["aria-label"] == "Mở hàng đợi duyệt bài"
    assert main.select_one('[aria-labelledby="admin-reference-title"] a[href="/sources"]')


def test_base_template_shows_admin_link_in_account_menu_only_for_admin() -> None:
    tpl = templates.get_template("admin/index.html")
    user_html = tpl.render(
        is_authenticated=True,
        is_admin=False,
        current_path="/dashboard",
        csrf_token="tok",
        csrf_field_name="csrf_token",
        user=SimpleNamespace(email="u@hcmus.edu.vn"),
    )
    assert 'href="/admin"' not in user_html

    admin_html = tpl.render(
        is_authenticated=True,
        is_admin=True,
        current_path="/admin",
        csrf_token="tok",
        csrf_field_name="csrf_token",
        user=SimpleNamespace(email="a@hcmus.edu.vn"),
    )
    page = BeautifulSoup(admin_html, "html.parser")
    assert page.select_one('.site-user a[href="/admin"]')
    assert page.select_one('.site-nav a[href="/admin"]') is None


def test_make_admin_parse_emails_dedupes_and_lowercases() -> None:
    emails = make_admin._parse_emails(["Admin@HCMUS.edu.vn"], "a@x.vn, admin@hcmus.edu.vn")
    assert emails == ["admin@hcmus.edu.vn", "a@x.vn"]
