"""The crawler's fanpage list edited on /admin/crawler (2026-12-10).

Owner: M9 | Layer: test
"""

import doctest
from pathlib import Path

import pytest

from app.core.errors import ValidationError
from app.modules.ingestion import fanpages
from app.modules.ingestion.fanpages import (
    DUPLICATE_VI,
    INVALID_URL_VI,
    MAX_PAGES,
    NO_FILE_VI,
    NOT_FOUND_VI,
    TOO_MANY_VI,
    Fanpage,
    add_fanpage,
    normalize_page_url,
    parse_pages,
    read_fanpages,
    remove_fanpage,
)

HEADER = "# Danh sach fanpage can cao - moi dong mot link.\n# Dong bat dau bang # la ghi chu.\n\n"


def test_docstring_examples() -> None:
    assert doctest.testmod(fanpages).failed == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://www.facebook.com/osa.hcmus", "https://www.facebook.com/osa.hcmus"),
        ("http://facebook.com/osa.hcmus/", "https://www.facebook.com/osa.hcmus"),
        ("m.facebook.com/DoanHoiHCMUS?ref=bookmarks", "https://www.facebook.com/DoanHoiHCMUS"),
        (
            "https://web.facebook.com/profile.php?id=61583699079021",
            "https://www.facebook.com/profile.php?id=61583699079021",
        ),
        (
            "  https://www.facebook.com/fit.hcmus.hoatdong  ",
            "https://www.facebook.com/fit.hcmus.hoatdong",
        ),
    ],
)
def test_a_fanpage_link_is_normalized(raw: str, expected: str) -> None:
    assert normalize_page_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "osa.hcmus",
        "https://facebook.com.evil.example/osa",
        "https://www.facebook.com/",
        "https://www.facebook.com/groups/12345",
        "https://www.facebook.com/events/12345",
        "https://www.facebook.com/osa.hcmus/posts/123",
        "https://www.facebook.com/profile.php?id=abc",
        "https://www.facebook.com/osa hcmus",
        "https://www.facebook.com/osa | 50",
        "javascript:alert(1)",
        "ftp://www.facebook.com/osa.hcmus",
    ],
)
def test_anything_but_one_fanpage_link_is_refused_with_a_vietnamese_reason(raw: str) -> None:
    with pytest.raises(ValidationError) as caught:
        normalize_page_url(raw)
    assert caught.value.message_vi == INVALID_URL_VI


def test_parse_reads_the_crawler_format() -> None:
    text = (
        HEADER
        + "https://www.facebook.com/a.b\nkhong-phai-link\nhttps://www.facebook.com/c.d | 30\n"
    )
    assert parse_pages(text) == [
        Fanpage("https://www.facebook.com/a.b"),
        Fanpage("https://www.facebook.com/c.d", 30),
    ]


@pytest.fixture
def pages(tmp_path: Path) -> Path:
    path = tmp_path / "pages.txt"
    path.write_text(HEADER + "https://www.facebook.com/osa.hcmus\n", encoding="utf-8")
    return path


def test_add_appends_the_canonical_link_and_keeps_the_comments(pages: Path) -> None:
    add_fanpage(pages, "facebook.com/lib.hcmus/")
    assert pages.read_text(encoding="utf-8") == (
        HEADER + "https://www.facebook.com/osa.hcmus\nhttps://www.facebook.com/lib.hcmus\n"
    )


def test_add_writes_in_place_so_a_single_file_bind_mount_sees_it(pages: Path) -> None:
    inode = pages.stat().st_ino
    add_fanpage(pages, "https://www.facebook.com/lib.hcmus")
    remove_fanpage(pages, "https://www.facebook.com/lib.hcmus")
    assert pages.stat().st_ino == inode


def test_a_page_already_in_the_list_is_refused_whatever_its_case_or_form(pages: Path) -> None:
    for repeat in ["https://www.facebook.com/OSA.HCMUS", "m.facebook.com/osa.hcmus/"]:
        with pytest.raises(ValidationError) as caught:
            add_fanpage(pages, repeat)
        assert caught.value.message_vi == DUPLICATE_VI
    assert read_fanpages(pages).pages == [Fanpage("https://www.facebook.com/osa.hcmus")]


def test_the_list_has_a_ceiling(tmp_path: Path) -> None:
    path = tmp_path / "pages.txt"
    path.write_text(
        "".join(f"https://www.facebook.com/page.{n:03d}\n" for n in range(MAX_PAGES)),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError) as caught:
        add_fanpage(path, "https://www.facebook.com/one.more")
    assert caught.value.message_vi == TOO_MANY_VI


def test_remove_drops_only_that_page_and_its_count(pages: Path) -> None:
    pages.write_text(
        HEADER + "https://www.facebook.com/osa.hcmus | 50\nhttps://www.facebook.com/lib.hcmus\n",
        encoding="utf-8",
    )
    remove_fanpage(pages, "https://www.facebook.com/Osa.Hcmus")
    assert pages.read_text(encoding="utf-8") == HEADER + "https://www.facebook.com/lib.hcmus\n"
    with pytest.raises(ValidationError) as caught:
        remove_fanpage(pages, "https://www.facebook.com/osa.hcmus")
    assert caught.value.message_vi == NOT_FOUND_VI


def test_a_missing_file_is_reported_not_created(tmp_path: Path) -> None:
    path = tmp_path / "missing.txt"
    assert read_fanpages(path) == fanpages.FanpageFile(None, NO_FILE_VI)
    with pytest.raises(ValidationError) as caught:
        add_fanpage(path, "https://www.facebook.com/osa.hcmus")
    assert caught.value.message_vi == NO_FILE_VI
    assert not path.exists()


def test_the_repository_list_is_valid_and_has_no_duplicates() -> None:
    """The 14 pages already in pages.txt stay in the list the admin sees."""
    listed = read_fanpages(fanpages.pages_file("")).pages
    assert listed, "workers/facebook_crawler/pages.txt is empty"
    keys = [normalize_page_url(page.url).lower() for page in listed]
    assert len(keys) == len(set(keys))


def test_the_setting_chooses_the_file() -> None:
    assert fanpages.pages_file("/crawler-data/pages.txt") == Path("/crawler-data/pages.txt")
    assert fanpages.pages_file("") == fanpages.REPO_PAGES_FILE


def test_a_directory_in_place_of_the_file_is_reported_not_a_crash(tmp_path: Path) -> None:
    """Docker creates a directory for a single-file bind mount whose file is missing (2026-12-12)."""
    path = tmp_path / "pages.txt"
    path.mkdir()
    assert read_fanpages(path) == fanpages.FanpageFile(None, fanpages.UNREADABLE_VI)
    with pytest.raises(ValidationError) as caught:
        add_fanpage(path, "https://www.facebook.com/osa.hcmus")
    assert caught.value.message_vi == fanpages.UNREADABLE_VI
