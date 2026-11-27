"""Guards for pages that other modules add to the shared layout (bug bash #2, #13). No database needed.

Owner: M1 | Layer: test
Two rules every page owner must follow (docs/notes/t1-7-style-guide.md, T1.5 update):
1. Render through ``app.core.templating.templates``. A private Jinja environment has no ``csrf_token``,
   no ``is_authenticated`` / ``current_path`` and none of the registered filters, so every POST of the
   page fails the CSRF check (422) and the navigation is missing.
2. Every ``<form method="post">`` and every ``hx-post`` carries the CSRF token (``csrf_field_name`` /
   ``csrf_token``, or the ``X-CSRF-Token`` header the base layout puts on ``<body>``).
The two ``KNOWN_*`` sets hold known offenders so a fix can land in two steps. They are empty since M9's
update of 2026-11-26 (shared templates, CSRF field in every form): any offender now fails the test.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MODULES = ROOT / "app" / "modules"
TEMPLATES = ROOT / "app" / "web" / "templates"

PRIVATE_ENV = re.compile(r"jinja2\.Environment\(|Jinja2Templates\(")
FORM_POST = re.compile(r"<form\b[^>]*\bmethod\s*=\s*[\"']post", re.IGNORECASE)
HX_POST = re.compile(r"\bhx-post\s*=")

KNOWN_PRIVATE_ENV: set[str] = set()
KNOWN_NO_CSRF: set[str] = set()


def test_no_new_module_builds_its_own_jinja_environment() -> None:
    offenders = {
        path.relative_to(ROOT).as_posix()
        for path in MODULES.rglob("web.py")
        if PRIVATE_ENV.search(path.read_text(encoding="utf-8"))
    }
    assert offenders <= KNOWN_PRIVATE_ENV, (
        f"use app.core.templating.templates instead of a private Jinja environment: "
        f"{sorted(offenders - KNOWN_PRIVATE_ENV)}"
    )


def test_no_new_template_posts_without_the_csrf_token() -> None:
    offenders = set()
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        if (FORM_POST.search(text) or HX_POST.search(text)) and "csrf" not in text:
            offenders.add(path.relative_to(TEMPLATES).as_posix())
    assert offenders <= KNOWN_NO_CSRF, (
        f"add the CSRF field to these forms: {sorted(offenders - KNOWN_NO_CSRF)}"
    )


def test_the_known_lists_name_files_that_exist() -> None:
    """A renamed or deleted file must leave the lists, so they cannot grow stale silently."""
    assert all((ROOT / name).is_file() for name in KNOWN_PRIVATE_ENV)
    assert all((TEMPLATES / name).is_file() for name in KNOWN_NO_CSRF)
