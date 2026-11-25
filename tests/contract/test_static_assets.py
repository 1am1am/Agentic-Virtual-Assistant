"""Every /static/... file a template links exists (bug bash #11, reports/bugbash/triage_log.md).

Owner: M3 | Layer: test
A missing file is a silent 404 in the browser: without htmx.min.js no HTMX interaction works and
without pico.min.css no page is styled. Scans app/web/templates (standard library only).
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = REPO_ROOT / "app" / "web" / "templates"
STATIC = REPO_ROOT / "app" / "web" / "static"
STATIC_REF = re.compile(r"""["'](/static/[^"'?#\s{}]+)""")

# Known missing files, with the owner and why. Strict xfail: adding the file makes CI say so.
KNOWN_MISSING = {
    "/static/vendor/htmx.min.js": "M1: vendored file not committed (app/web/static/vendor/README.md)",
    "/static/vendor/pico.min.css": "M1: vendored file not committed (app/web/static/vendor/README.md)",
}


def referenced_assets() -> dict[str, list[str]]:
    """`{"/static/...": ["template.html", ...]}` for every literal static path in a template."""
    found: dict[str, list[str]] = {}
    for template in sorted(TEMPLATES.rglob("*.html")):
        for path in STATIC_REF.findall(template.read_text(encoding="utf-8")):
            found.setdefault(path, []).append(template.relative_to(TEMPLATES).as_posix())
    return found


ASSETS = referenced_assets()


def _params() -> list[object]:
    return [
        pytest.param(
            path,
            id=path,
            marks=[pytest.mark.xfail(reason=KNOWN_MISSING[path], strict=True)]
            if path in KNOWN_MISSING
            else [],
        )
        for path in sorted(ASSETS)
    ]


def test_the_scan_finds_the_base_layout_assets() -> None:
    assert "/static/css/app.css" in ASSETS and "/static/vendor/htmx.min.js" in ASSETS


@pytest.mark.parametrize("path", _params())
def test_linked_static_file_exists(path: str) -> None:
    file = STATIC / path.removeprefix("/static/")
    assert file.is_file(), f"{path} is linked from {', '.join(ASSETS[path])} but does not exist"
