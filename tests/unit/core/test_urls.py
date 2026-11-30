"""app.core.urls: canonicalize_url, activity_url, safe_next. No database needed."""

from uuid import UUID

import pytest

from app.config import Settings
from app.core import urls
from app.core.errors import AppError, ValidationError
from app.core.urls import activity_url, canonicalize_url, safe_next

# --------------------------------------------------------------------------- canonicalize_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # scheme and host are lowercased, path case is kept
        ("HTTPS://Example.COM/Path/A", "https://example.com/Path/A"),
        # default ports dropped, other ports kept
        ("http://example.com:80/a", "http://example.com/a"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("https://example.com:80/a", "https://example.com:80/a"),
        ("http://example.com:8080/a", "http://example.com:8080/a"),
        ("http://example.com:443/a", "http://example.com:443/a"),
        # fragment dropped
        ("https://example.com/a#section", "https://example.com/a"),
        ("https://example.com/a?x=1#section", "https://example.com/a?x=1"),
        # tracking parameters dropped (utm_* any case, fbclid, gclid)
        ("https://example.com/a?utm_source=fb&x=1", "https://example.com/a?x=1"),
        ("https://example.com/a?UTM_Campaign=c&x=1", "https://example.com/a?x=1"),
        ("https://example.com/a?fbclid=abc&gclid=def", "https://example.com/a"),
        ("https://example.com/a?FBCLID=abc&x=1", "https://example.com/a?x=1"),
        ("https://example.com/a?utm_source=x", "https://example.com/a"),
        # only utm_ prefix, not any parameter containing utm
        ("https://example.com/a?utm=1&myutm_x=2", "https://example.com/a?myutm_x=2&utm=1"),
        # remaining parameters sorted, repeated keys sorted by value
        ("https://example.com/a?b=2&a=1", "https://example.com/a?a=1&b=2"),
        ("https://example.com/a?a=2&a=1", "https://example.com/a?a=1&a=2"),
        # blank values are kept
        ("https://example.com/a?b=&a=1", "https://example.com/a?a=1&b="),
        ("https://example.com/a?flag", "https://example.com/a?flag="),
        # trailing slash dropped except for the root
        ("https://example.com/a/", "https://example.com/a"),
        ("https://example.com/a/b//", "https://example.com/a/b"),
        ("https://example.com/", "https://example.com/"),
        ("https://example.com", "https://example.com/"),
        ("https://example.com//", "https://example.com/"),
        ("https://example.com/?utm_source=x", "https://example.com/"),
        # percent-encoding of the path is preserved
        (
            "https://example.com/h%E1%BB%99i-th%E1%BA%A3o",
            "https://example.com/h%E1%BB%99i-th%E1%BA%A3o",
        ),
        # userinfo kept, IPv6 literal keeps its brackets
        ("https://User:pw@Example.com/a", "https://User:pw@example.com/a"),
        ("http://[::1]:80/a", "http://[::1]/a"),
        ("http://[::1]:8000/a/", "http://[::1]:8000/a"),
        # surrounding whitespace is stripped
        ("  https://example.com/a  ", "https://example.com/a"),
        # everything together
        (
            "HTTPS://Example.com:443/a/?b=2&utm_source=x&a=1&fbclid=z#top",
            "https://example.com/a?a=1&b=2",
        ),
    ],
)
def test_canonicalize_url(raw: str, expected: str) -> None:
    assert canonicalize_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "https://example.com/a",
        "http://example.com:8080/a?x=1&y=two%20words",
        "https://example.com/a?q=a+b&q=%C3%A9",
        "https://example.com/?a=1&a=",
        "https://example.com/a?x=%26%3D",
        "HTTP://EXAMPLE.com:80//?utm_x=1&z=1#f",
    ],
)
def test_canonicalize_url_is_idempotent(raw: str) -> None:
    once = canonicalize_url(raw)
    assert canonicalize_url(once) == once


def test_equivalent_urls_share_one_canonical_form() -> None:
    variants = [
        "https://Example.com/event/?utm_source=a&id=7",
        "https://example.com:443/event?id=7&fbclid=x",
        "HTTPS://EXAMPLE.COM/event/?id=7#register",
    ]
    assert len({canonicalize_url(v) for v in variants}) == 1


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "example.com/a",
        "//example.com/a",
        "/a/b",
        "ftp://example.com/a",
        "javascript:alert(1)",
        "mailto:a@example.com",
        "file:///etc/passwd",
        "https://",
        "http://:80/a",
        "https://example.com:abc/a",
        "https://example.com:99999/a",
        "https://exa mple.com/a",
        "https://example.com/a\nb",
        "https://example.com/a\tb",
        "https://example.com/\x00",
        "http://[::1/a",
    ],
)
def test_canonicalize_url_rejects_bad_input(raw: str) -> None:
    with pytest.raises(ValidationError) as caught:
        canonicalize_url(raw)
    assert caught.value.code == "VALIDATION_ERROR"
    assert set(caught.value.details or {}) == {"url"}
    assert isinstance(caught.value, AppError)


# --------------------------------------------------------------------------- activity_url


def _use_base(monkeypatch: pytest.MonkeyPatch, base: str) -> None:
    settings = Settings(_env_file=None, public_base_url=base)
    monkeypatch.setattr(urls, "get_settings", lambda: settings)


def test_activity_url_uses_public_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_base(monkeypatch, "http://localhost:8000")
    activity_id = UUID("12345678-1234-5678-1234-567812345678")
    assert activity_url(activity_id) == (
        "http://localhost:8000/activities/12345678-1234-5678-1234-567812345678"
    )


def test_activity_url_ignores_a_trailing_slash_on_the_base(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_base(monkeypatch, "https://campus.example.org/")
    assert activity_url(UUID(int=7)) == (
        "https://campus.example.org/activities/00000000-0000-0000-0000-000000000007"
    )


# --------------------------------------------------------------------------- safe_next


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/?x=1",
        "/onboarding",
        "/onboarding?step=3",
        "/onboarding/3",
        "/calendar",
        "/calendar?connected=1",
        "/calendar/oauth/callback",
        "/tracker",
        "/tracker/abc",
        "/recommendations",
        "/recommendations?page=2",
        "/activities/12345678-1234-5678-1234-567812345678",
        "/activities/12345678-1234-5678-1234-567812345678?tab=history",
        "/activities/new?from=abc",
        "/calendar#top",
        # CR-40 (contract 1.3.2)
        "/activities",
        "/activities?tag=volunteer&page=2",
        "/dashboard",
        "/dashboard?x=1",
        "/tasks",
        "/profile",
        "/profile/busy-slots",
        "/submit",
        "/regulation",
        "/notifications",
        "/submissions/abc",
        "/confirm/12345678-1234-5678-1234-567812345678",
        "/reports/abc?x=1",
    ],
)
def test_safe_next_accepts_allowed_internal_paths(path: str) -> None:
    assert safe_next(path, "/default") == path


@pytest.mark.parametrize(
    "path",
    [
        None,
        "",
        # open-redirect attempts
        "//evil.com",
        "//evil.com/calendar",
        "///evil.com",
        "https://evil.com",
        "http://localhost:8000/calendar",
        "javascript:alert(1)",
        "evil.com/calendar",
        "calendar",
        "/\\evil.com",
        "/calendar\\..\\evil",
        "\\\\evil.com",
        "/\t/evil.com",
        "/calendar\nSet-Cookie: x=1",
        "/calendar\r\n",
        "/calendar\x00",
        " /calendar",
        # allowed prefix must match on a path segment
        "/calendarevil",
        "/trackers",
        "/onboardingx/1",
        # not on the list
        "/login",
        "/register",
        "/logout",
        "/admin",
        "/activitiesx/1",
        "/dev/llm-logs",
        "/health",
        "/partials/bell",
        "/scores",
        # CR-40: the new prefixes also match on a path segment, and the plain ones need an id
        "/dashboardevil",
        "/tasksx",
        "/profiles",
        "/submitted",
        "/regulations",
        "/notificationsx",
        "/submissions",
        "/confirm",
        "/reports",
        "/submissionsx/1",
        # traversal
        "/calendar/../login",
        "/calendar/./x",
        "/activities/../login",
        "/calendar/%2e%2e/login",
        "/calendar/%2E%2E/login",
        "/calendar%2f..%2flogin",
        "/calendar/%5c..",
    ],
)
def test_safe_next_rejects_everything_else(path: str | None) -> None:
    assert safe_next(path, "/default") == "/default"


# CR-40: every new path, in several shapes, and the dangerous variants of each one
NEW_SEGMENT_PATHS = [
    "/dashboard",
    "/tasks",
    "/profile",
    "/submit",
    "/regulation",
    "/notifications",
    "/activities",
]
NEW_PLAIN_PREFIXES = ["/submissions/", "/confirm/", "/reports/"]


@pytest.mark.parametrize("base", NEW_SEGMENT_PATHS)
def test_safe_next_accepts_each_new_path_in_every_shape(base: str) -> None:
    for shape in (base, f"{base}?x=1", f"{base}#top", f"{base}/child?x=1"):
        assert safe_next(shape, "/default") == shape


@pytest.mark.parametrize("prefix", NEW_PLAIN_PREFIXES)
def test_safe_next_accepts_each_new_prefix_with_an_id(prefix: str) -> None:
    for shape in (f"{prefix}abc", f"{prefix}abc?x=1", f"{prefix}abc/child"):
        assert safe_next(shape, "/default") == shape
    assert safe_next(prefix.rstrip("/"), "/default") == "/default"  # the bare path needs an id


HOSTILE_SHAPES = [
    "//{p}",
    "///{p}",
    "http://localhost:8000{p}",
    "https://evil.com{p}",
    " {p}",
    "{p}\\x",
    "{p}\nSet-Cookie: x=1",
    "{p}\r\n",
    "{p}\x00",
    "{p}/../login",
    "{p}/./x",
    "{p}/..",
    "{p}/..%2f..",
    "{p}/%2e%2e/login",
    "{p}/%2E%2E/login",
    "{p}%2fx",
    "{p}/%5c..",
]


@pytest.mark.parametrize("shape", HOSTILE_SHAPES)
@pytest.mark.parametrize("base", NEW_SEGMENT_PATHS + NEW_PLAIN_PREFIXES)
def test_safe_next_rejects_hostile_variants_of_every_new_path(base: str, shape: str) -> None:
    candidate = shape.format(p=base + ("abc" if base.endswith("/") else ""))
    assert safe_next(candidate, "/default") == "/default"


def test_safe_next_returns_the_default_unchanged() -> None:
    assert safe_next("//evil.com", "/onboarding") == "/onboarding"
    assert safe_next(None, "/") == "/"
