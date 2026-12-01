"""Guards for the shared UI system (owner M1, UI.11).

1. Templates never use an emoji or a pictographic glyph as an icon: icons come from
   ``components/icon.html`` (SVG). The check mark U+2713 stays allowed because Frontend §5 gives it a
   meaning ("Từ thông báo ✓", "Người dùng xác nhận ✓"); dates, arithmetic and data are plain text and
   are not in the forbidden ranges.
2. The team's stylesheets name colours only inside their token blocks (``:root { ... }`` and
   ``:root[data-theme="light"] { ... }``). Everything after reads ``var(--…)``. Vendored files are out of
   scope. Only declaration values are read, so an ID selector such as ``#notification-bell`` is never a
   colour.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = ROOT / "app" / "web" / "templates"
CSS_DIR = ROOT / "app" / "web" / "static" / "css"

# Emoji blocks, miscellaneous symbols and dingbats, the hourglass/clock symbols, the information sign
# and the emoji variation selector. U+2713 (✓) is the one allowed member of these ranges.
_PICTOGRAPHIC = re.compile(
    "[\U0001f000-\U0001faff\u2600-\u27bf\u2300-\u23ff\u2139\u2b00-\u2bff\ufe0f]"
)
_ALLOWED = {"\u2713"}
_JINJA_COMMENT = re.compile(r"\{#.*?#\}", re.S)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def pictographs(template: str) -> list[str]:
    """Return the forbidden glyphs in a template, comments excluded.

    >>> pictographs('<span class="flash-icon">⚠</span>')
    ['⚠']
    >>> pictographs("Từ thông báo <span>✓</span> · 07:30–11:00 · 2 + 3")
    []
    >>> pictographs("{# ⏳ a note about the old spinner #}<p>Đang tải</p>")
    []
    """
    text = _HTML_COMMENT.sub("", _JINJA_COMMENT.sub("", template))
    return [ch for ch in _PICTOGRAPHIC.findall(text) if ch not in _ALLOWED]


_COLOUR_FUNC = re.compile(r"\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\s*\(", re.I)
_HEX = re.compile(r"(?<![\w-])#[0-9a-fA-F]{3,8}\b")
_NAMED = re.compile(
    r"(?<![\w-])(?:white|black|red|green|blue|gray|grey|silver|maroon|navy|teal|olive|purple|"
    r"orange|yellow|pink|gold|brown|beige|ivory)(?![\w-])",
    re.I,
)
_URL = re.compile(r"url\([^)]*\)", re.I)
_TOKEN_SELECTORS = (":root", ':root[data-theme="light"]')


def _rules(css: str) -> list[tuple[str, str]]:
    """Split CSS into (selector path, declarations) pairs; nested @media blocks keep their prelude."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out: list[tuple[str, str]] = []
    stack: list[str] = []
    buf = ""
    for ch in css:
        if ch == "{":
            stack.append(buf.strip())
            buf = ""
        elif ch == "}":
            if buf.strip():
                out.append((" > ".join(stack), buf))
            if stack:
                stack.pop()
            buf = ""
        else:
            buf += ch
    return out


def colour_literals_outside_tokens(css: str) -> list[str]:
    """Return ``selector: value`` for every colour literal outside the token blocks.

    >>> colour_literals_outside_tokens(":root { --cq-ink: #142030; } a { color: var(--cq-ink); }")
    []
    >>> colour_literals_outside_tokens("#notification-bell mark { color: var(--cq-action); }")
    []
    >>> colour_literals_outside_tokens(".skip-link { background: #fff; }")
    ['.skip-link: #fff']
    >>> colour_literals_outside_tokens(".x { box-shadow: 0 1px 2px rgb(0 0 0 / .1); }")
    ['.x: 0 1px 2px rgb(0 0 0 / .1)']
    >>> colour_literals_outside_tokens(".y { color: var(--a, #3b4351); }")
    ['.y: var(--a, #3b4351)']
    >>> colour_literals_outside_tokens(".z { border-color: white; background: transparent; }")
    ['.z: white']
    """
    found: list[str] = []
    for selector, body in _rules(css):
        if selector in _TOKEN_SELECTORS:
            continue
        for declaration in body.split(";"):
            if ":" not in declaration:
                continue
            value = _URL.sub("", declaration.split(":", 1)[1]).strip()
            if _HEX.search(value) or _COLOUR_FUNC.search(value) or _NAMED.search(value):
                found.append(f"{selector}: {value}")
    return found


def _team_css() -> list[Path]:
    return sorted(p for p in CSS_DIR.glob("*.css") if "vendor" not in p.parts)


@pytest.mark.parametrize("path", sorted(TEMPLATES.rglob("*.html")), ids=lambda p: p.name)
def test_templates_use_svg_icons_not_pictographs(path: Path) -> None:
    assert pictographs(path.read_text(encoding="utf-8")) == [], path.relative_to(ROOT).as_posix()


@pytest.mark.parametrize("path", _team_css(), ids=lambda p: p.name)
def test_css_names_colours_only_in_token_blocks(path: Path) -> None:
    assert colour_literals_outside_tokens(path.read_text(encoding="utf-8")) == []


def test_guard_examples_fail_where_they_should() -> None:
    assert pictographs("<strong>❌ Không thể xử lý</strong>") == ["❌"]
    assert pictographs("<span>ℹ️ Đã gộp</span>") == ["ℹ", "️"]
    assert colour_literals_outside_tokens("@media (min-width: 1px) { .a { color: #b3261e; } }") == [
        "@media (min-width: 1px) > .a: #b3261e"
    ]
    assert colour_literals_outside_tokens(':root[data-theme="light"] { --pico-color: #333; }') == []


def test_the_icon_macro_has_eight_functional_icons_at_1_5() -> None:
    source = (TEMPLATES / "components" / "icon.html").read_text(encoding="utf-8")
    names = set(re.findall(r'name == "([a-z]+)"', source))
    assert names | {"info"} == {"check", "alert", "info", "x", "clock", "calendar", "pin", "bell"}
    assert 'stroke-width="1.5"' in source
    assert 'stroke-width="1.75"' not in source
