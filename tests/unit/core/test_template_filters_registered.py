"""Every filter used by any template under app/web/templates must be registered (no database needed).

Owner: M1 | Layer: test | Task: T1.7 (CI fix)
Why: Jinja raises ``No filter named 'x'`` only when a template is COMPILED, so a page of another module
that uses a filter ``app/web/filters.py`` does not define fails at request time, or in whichever test
first renders it. This test parses every template once and compares the filter names with the Jinja
built-ins plus ``register_filters``. A new filter that a module owner needs: ask M1, add it to
``app/web/filters.py`` and ``FILTERS``, never register it inside a module.
"""

from pathlib import Path

import pytest
from jinja2 import Environment, nodes

from app.core.templating import TEMPLATES_DIR, templates
from app.web.filters import FILTERS, register_filters

TEMPLATE_FILES = sorted(Path(TEMPLATES_DIR).rglob("*.html"))


def _env() -> Environment:
    """The shared environment with the platform filters registered (create_app does the same)."""
    register_filters(templates.env)  # idempotent
    return templates.env


def test_templates_are_found() -> None:
    assert TEMPLATE_FILES, f"no template under {TEMPLATES_DIR}"


@pytest.mark.parametrize(
    "path", TEMPLATE_FILES, ids=lambda p: p.relative_to(TEMPLATES_DIR).as_posix()
)
def test_every_filter_and_test_used_by_a_template_exists(path: Path) -> None:
    env = _env()
    tree = env.parse(path.read_text(encoding="utf-8"))
    unknown_filters = sorted({f.name for f in tree.find_all(nodes.Filter)} - set(env.filters))
    unknown_tests = sorted({t.name for t in tree.find_all(nodes.Test)} - set(env.tests))
    assert not unknown_filters, (
        f"unregistered filter(s) {unknown_filters}: add to app/web/filters.py"
    )
    assert not unknown_tests, f"unknown Jinja test(s) {unknown_tests}"


def test_every_platform_filter_is_on_the_environment() -> None:
    env = _env()
    assert set(FILTERS) <= set(env.filters)
