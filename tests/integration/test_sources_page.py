"""/sources page (ING-03 options C and B) through the real create_app() on a throwaway PostgreSQL database.

Owner: M9 (tests written by M3) | Layer: test
No network: the in-memory store is filled directly with snapshots.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import FetchStatus, InputType, RawStatus
from app.models.ingestion import RawAnnouncement
from app.modules.ingestion import sources
from app.modules.ingestion.sources import SourceLink, SourceSnapshot

SENT = "https://www.fit.hcmus.edu.vn/tin-tuc/d/dang-ky-tham-quan-cong-ty-vng-ngay-26-11"
NEW = "https://www.fit.hcmus.edu.vn/tin-tuc/d/hoi-thao-ai"


@pytest.fixture(autouse=True)
def store() -> Iterator[None]:
    sources.clear_snapshots()
    sources.record_snapshots(
        [
            SourceSnapshot(
                code="fit",
                name="Khoa Công nghệ Thông tin",
                listing_url="https://www.fit.hcmus.edu.vn/tin-tuc",
                checked_at=datetime(2026, 11, 26, 3, 0, tzinfo=UTC),
                links=(
                    SourceLink(SENT, "Đăng ký tham quan công ty VNG ngày 26/11"),
                    SourceLink(NEW, "<script>alert(1)</script> Hội thảo AI"),
                ),
                error_vi=None,
            ),
            SourceSnapshot(
                code="hcmus",
                name="Trường ĐH KHTN — Thông tin dành cho sinh viên",
                listing_url="https://hcmus.edu.vn/category/dao-tao/dai-hoc/thong-tin-danh-cho-sinh-vien/",
                checked_at=datetime(2026, 11, 26, 3, 0, 10, tzinfo=UTC),
                links=(),
                error_vi="Trang web này không cho phép đọc tự động theo robots.txt.",
            ),
        ]
    )
    yield
    sources.clear_snapshots()


def test_sources_need_login(make_client: Callable[..., TestClient]) -> None:
    response = make_client().get("/sources")
    assert response.status_code == 303 and response.headers["location"].startswith("/login")


def test_sources_list_links_mark_sent_ones_and_escape_titles(
    login_as: Callable[..., TestClient],
    make_user: Callable[..., UUID],
    session_factory: sessionmaker[Session],
) -> None:
    sender = make_user("sv.sender@example.com")
    with session_factory() as db:
        db.add(
            RawAnnouncement(
                input_type=InputType.URL,
                submitted_by=sender,
                url=SENT,
                raw_text="Đăng ký tham quan công ty VNG ngày 26/11 ...",
                content_hash="0" * 64,
                reference_date=date(2026, 11, 20),
                fetch_status=FetchStatus.OK,
                status=RawStatus.DONE,
            )
        )
        db.commit()

    page = login_as("sv.sources@example.com").get("/sources")
    assert page.status_code == 200
    html = page.text
    assert "Thông báo mới từ trang của Trường và Khoa" in html
    assert "Cập nhật nguồn lúc 7:00, 13:00 và 19:00 hằng ngày." in html
    # Already submitted by someone and not approved yet: no second "send" form and not listed
    # as processed (only approved or published links are, 2026-12-10); who sent it is never shown.
    assert f'name="url" value="{SENT}"' not in html
    assert "Đã có người gửi" not in html
    assert "sv.sender" not in html
    assert html.count('action="/submit/url"') == 1
    assert f'name="url" value="{NEW}"' in html
    assert 'name="csrf_token" value="' in html
    # Titles come from web pages: escaped, never markup.
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; Hội thảo AI" in html
    # A source that could not be read shows its Vietnamese reason.
    assert "robots.txt" in html
    assert 'rel="noopener noreferrer"' in html


def test_before_the_first_check_the_page_says_so(
    login_as: Callable[..., TestClient],
) -> None:
    sources.clear_snapshots()
    page = login_as("sv.sources2@example.com").get("/sources")
    assert page.status_code == 200
    assert "Chưa đọc được trang nguồn nào" in page.text
