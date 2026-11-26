"""Every /static/... file a template links exists (bug bash #11, reports/bugbash/triage_log.md).

Owner: M3 | Layer: test
A missing file is a silent 404 in the browser: without htmx.min.js no HTMX interaction works and
without pico.min.css no page is styled. Scans app/web/templates (standard library only).
T1.8 (M1): the vendored files are committed, so the two strict xfail marks were removed.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = REPO_ROOT / "app" / "web" / "templates"
STATIC = REPO_ROOT / "app" / "web" / "static"
STATIC_REF = re.compile(r"""["'](/static/[^"'?#\s{}]+)""")


def referenced_assets() -> dict[str, list[str]]:
    """`{"/static/...": ["template.html", ...]}` for every literal static path in a template."""
    found: dict[str, list[str]] = {}
    for template in sorted(TEMPLATES.rglob("*.html")):
        for path in STATIC_REF.findall(template.read_text(encoding="utf-8")):
            found.setdefault(path, []).append(template.relative_to(TEMPLATES).as_posix())
    return found


ASSETS = referenced_assets()


def test_the_scan_finds_the_base_layout_assets() -> None:
    assert "/static/css/app.css" in ASSETS and "/static/vendor/htmx.min.js" in ASSETS


@pytest.mark.parametrize("path", sorted(ASSETS))
def test_linked_static_file_exists(path: str) -> None:
    file = STATIC / path.removeprefix("/static/")
    assert file.is_file(), f"{path} is linked from {', '.join(ASSETS[path])} but does not exist"
