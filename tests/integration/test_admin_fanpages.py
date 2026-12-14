"""/admin/crawler/fanpages: the fanpage list through the real create_app() on a throwaway PostgreSQL database.

Owner: M9 | Layer: test
The app edits a temporary copy of the crawler file, never the repository's pages.txt.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.modules.ingestion import fanpages

ADMIN = "fanpage-admin@hcmus.edu.vn"
STUDENT = "fanpage-sv@hcmus.edu.vn"
TOKEN_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


@pytest.fixture
def pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "pages.txt"
    path.write_text("# ghi chu\nhttps://www.facebook.com/osa.hcmus\n", encoding="utf-8")
    monkeypatch.setattr(fanpages, "REPO_PAGES_FILE", path)
    return path


def _token(client: TestClient) -> str:
    match = TOKEN_RE.search(client.get("/admin/crawler/fanpages").text)
    assert match, "the fanpage form has no CSRF token"
    return match.group(1)


def test_an_admin_adds_and_removes_a_fanpage(
    pages: Path, make_user: Callable[..., object], login_as: Callable[[str], TestClient]
) -> None:
    make_user(ADMIN, role="admin")
    admin = login_as(ADMIN)
    page = admin.get("/admin/crawler/fanpages")
    assert page.status_code == 200
    assert "Fanpage crawler đọc" in page.text and "osa.hcmus" in page.text

    added = admin.post(
        "/admin/crawler/pages",
        data={"csrf_token": _token(admin), "url": "m.facebook.com/lib.hcmus/"},
    )
    assert added.status_code == 303
    assert added.headers["location"] == "/admin/crawler/fanpages?saved=added"
    assert pages.read_text(encoding="utf-8").endswith("https://www.facebook.com/lib.hcmus\n")
    assert "Đã thêm fanpage" in admin.get("/admin/crawler/fanpages?saved=added").text

    removed = admin.post(
        "/admin/crawler/pages/remove",
        data={"csrf_token": _token(admin), "url": "https://www.facebook.com/osa.hcmus"},
    )
    assert removed.status_code == 303
    assert pages.read_text(encoding="utf-8") == ("# ghi chu\nhttps://www.facebook.com/lib.hcmus\n")


def test_a_wrong_or_repeated_link_is_shown_again_with_its_reason(
    pages: Path, make_user: Callable[..., object], login_as: Callable[[str], TestClient]
) -> None:
    make_user(ADMIN, role="admin")
    admin = login_as(ADMIN)
    before = pages.read_text(encoding="utf-8")
    wrong = admin.post(
        "/admin/crawler/pages",
        data={"csrf_token": _token(admin), "url": "https://www.facebook.com/groups/123"},
    )
    assert wrong.status_code == 422
    assert fanpages.INVALID_URL_VI in wrong.text
    assert 'value="https://www.facebook.com/groups/123"' in wrong.text
    repeated = admin.post(
        "/admin/crawler/pages",
        data={"csrf_token": _token(admin), "url": "https://www.facebook.com/OSA.HCMUS"},
    )
    assert repeated.status_code == 422
    assert fanpages.DUPLICATE_VI in repeated.text
    assert pages.read_text(encoding="utf-8") == before


def test_students_and_forms_without_a_token_change_nothing(
    pages: Path, make_user: Callable[..., object], login_as: Callable[[str], TestClient]
) -> None:
    before = pages.read_text(encoding="utf-8")
    student = login_as(STUDENT)
    for path in ("/admin/crawler/pages", "/admin/crawler/pages/remove"):
        response = student.post(path, data={"url": "https://www.facebook.com/osa.hcmus"})
        assert response.status_code in (403, 422)
    make_user(ADMIN, role="admin")
    admin = login_as(ADMIN)
    no_token = admin.post(
        "/admin/crawler/pages", data={"url": "https://www.facebook.com/lib.hcmus"}
    )
    assert no_token.status_code in (403, 422)
    assert pages.read_text(encoding="utf-8") == before


def test_an_admin_names_a_fanpage_and_students_see_the_name(
    pages: Path, make_user: Callable[..., object], login_as: Callable[[str], TestClient]
) -> None:
    make_user(ADMIN, role="admin")
    admin = login_as(ADMIN)
    saved = admin.post(
        "/admin/crawler/pages/name",
        data={
            "csrf_token": _token(admin),
            "url": "https://www.facebook.com/osa.hcmus",
            "name": "Phòng Công tác Sinh viên",
        },
    )
    assert saved.status_code == 303
    assert saved.headers["location"] == "/admin/crawler/fanpages?saved=named"
    assert fanpages.read_names(fanpages.names_file(pages)) == {
        "osa.hcmus": "Phòng Công tác Sinh viên"
    }
    page = admin.get("/admin/crawler/fanpages").text
    assert "Phòng Công tác Sinh viên" in page and 'action="/admin/crawler/pages/name"' in page
    unknown = admin.post(
        "/admin/crawler/pages/name",
        data={
            "csrf_token": _token(admin),
            "url": "https://www.facebook.com/lib.hcmus",
            "name": "X",
        },
    )
    assert unknown.status_code == 422 and fanpages.NOT_FOUND_VI in unknown.text


def test_fanpages_have_their_own_page_ten_per_page(
    pages: Path, make_user: Callable[..., object], login_as: Callable[[str], TestClient]
) -> None:
    """Fanpages moved off /admin/crawler (2026-12-14); 23 pages are 3 pages of 10, 10, 3."""
    pages.write_text(
        "".join(f"https://www.facebook.com/page.{n:02d}\n" for n in range(23)), encoding="utf-8"
    )
    make_user(ADMIN, role="admin")
    admin = login_as(ADMIN)
    assert 'action="/admin/crawler/pages"' not in admin.get("/admin/crawler").text
    first = admin.get("/admin/crawler/fanpages").text
    assert first.count('action="/admin/crawler/pages/remove"') == 10
    assert "page.00" in first and "page.10" not in first
    assert 'href="/admin/crawler/fanpages?page=3"' in first
    last = admin.get("/admin/crawler/fanpages?page=3").text
    assert last.count('action="/admin/crawler/pages/remove"') == 3 and "page.22" in last
    # Removing from page 3 comes back to page 3; adding goes to the page of the new fanpage.
    removed = admin.post(
        "/admin/crawler/pages/remove",
        data={"csrf_token": _token(admin), "url": "https://www.facebook.com/page.22", "page": "3"},
    )
    assert removed.headers["location"] == "/admin/crawler/fanpages?saved=removed&page=3"
    added = admin.post(
        "/admin/crawler/pages",
        data={"csrf_token": _token(admin), "url": "https://www.facebook.com/new.page"},
    )
    assert added.headers["location"] == "/admin/crawler/fanpages?saved=added&page=3"
