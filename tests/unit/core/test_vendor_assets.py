"""Vendored htmx and Pico: present, pinned, hash recorded, no CDN link (T1.8).

Owner: M1 | Layer: test
No database. The hashes in app/web/static/vendor/README.md are compared with the files; line
endings are normalised first so a Windows checkout with core.autocrlf does not fail.
"""

import hashlib
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
VENDOR = REPO_ROOT / "app" / "web" / "static" / "vendor"
TEMPLATES = REPO_ROOT / "app" / "web" / "templates"
FILES = ("htmx.min.js", "pico.min.css")
HASH_ROW = re.compile(r"^\|\s*(htmx\.min\.js|pico\.min\.css)\s*\|\s*([0-9a-f]{64})\s*\|\s*$", re.M)
EXTERNAL_REF = re.compile(
    r"""<(?:script|link)\b[^>]*\b(?:src|href)\s*=\s*["'](?:https?:)?//""", re.I
)


def _sha256(path: Path) -> str:
    """SHA-256 of a file with CRLF turned into LF.

    >>> len(_sha256(Path(__file__)))
    64
    """
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _recorded() -> dict[str, str]:
    return dict(HASH_ROW.findall((VENDOR / "README.md").read_text(encoding="utf-8")))


@pytest.mark.parametrize("name", FILES)
def test_vendored_file_exists_and_is_not_empty(name: str) -> None:
    assert (VENDOR / name).is_file()
    assert (VENDOR / name).stat().st_size > 10_000


def test_readme_records_a_hash_for_every_file() -> None:
    assert set(_recorded()) == set(FILES)


@pytest.mark.parametrize("name", FILES)
def test_file_matches_the_recorded_sha256(name: str) -> None:
    assert _sha256(VENDOR / name) == _recorded()[name]


def test_files_are_the_pinned_versions() -> None:
    assert 'version:"2.0.11"' in (VENDOR / "htmx.min.js").read_text(encoding="utf-8")
    head = (VENDOR / "pico.min.css").read_text(encoding="utf-8")[:300]
    assert "Pico CSS" in head and "v2.1.1" in head


def test_no_template_links_a_cdn() -> None:
    offenders = [
        t.relative_to(TEMPLATES).as_posix()
        for t in sorted(TEMPLATES.rglob("*.html"))
        if EXTERNAL_REF.search(t.read_text(encoding="utf-8"))
    ]
    assert offenders == []
