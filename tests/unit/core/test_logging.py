"""app/core/logging.py: redaction of secrets, request ID in log lines, idempotent configuration."""

import io
import logging
from collections.abc import Iterator

import pytest

from app.core import logging as cq_logging
from app.core.logging import REDACTED, RedactingFormatter, RequestIdFilter, redact, request_id_var

# Secret-shaped test data is BUILT here instead of written out, so secret scanners (gitleaks) see no
# high-entropy literal next to a keyword like "key=" or "secret_key=". The values have no entropy.
FAKE_GOOGLE_KEY = "AIza" + "z" * 35  # the shape of a Google API key, 39 characters


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("login failed password=hunter2 user=a", "hunter2"),
        ("login failed password: hunter2", "hunter2"),
        ("payload {'password': 'hunter2', 'email': 'a@b.vn'}", "hunter2"),
        ('payload {"password": "hunter2 with space"}', "hunter2"),
        ("secret_key=" + "x" * 16, "x" * 16),
        ("client_secret=" + "y" * 16, "y" * 16),
        ("calendar_token_key=Zm9vYmFy", "Zm9vYmFy"),
        ("refresh_token=1//0gAbCdEf", "1//0gAbCdEf"),
        ("csrf_token=tok-12345678", "tok-12345678"),
        ("cq_session=.eJxVjEEOgjAQRa9i", ".eJxVjEEOgjAQRa9i"),
        ("Cookie: cq_session=abc; other=def", "other=def"),
        ("Set-Cookie: cq_session=abc; HttpOnly", "abc"),
        ("Authorization: Bearer abc.def.ghi", "abc.def.ghi"),
        ("sent header Bearer abc.def-ghi_jkl", "abc.def-ghi_jkl"),
        ("GET /calendar/oauth/callback?code=4/0AbCd&state=xyz123 HTTP/1.1", "4/0AbCd"),
        ("GET /calendar/oauth/callback?code=4/0AbCd&state=xyz123 HTTP/1.1", "xyz123"),
        ("POST https://example.test/v1/models?key=" + FAKE_GOOGLE_KEY, FAKE_GOOGLE_KEY),
        ("stored $argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$aGFzaGhhc2g", "c29tZXNhbHQ"),
        ("token gAAAAABk" + "x" * 40, "x" * 40),
        ("header ya29.a0AfH6SMBx-y_z", "a0AfH6SMBx"),
        ("connect postgresql+psycopg://cq:s3cretpw@localhost:5432/cq", "s3cretpw"),
    ],
)
def test_secret_is_removed(raw: str, secret: str) -> None:
    cleaned = redact(raw)
    assert secret not in cleaned
    assert REDACTED in cleaned


@pytest.mark.parametrize(
    "text",
    [
        "nothing secret here",
        "state: ok",  # "state" and "code" only count inside a URL query
        "error code 500 returned",
        "GET /activities?page=2&sort=start HTTP/1.1",
        "user a@b.vn registered",
        "tokenizer finished",  # \b: "token" inside a longer word is not a key
    ],
)
def test_harmless_text_is_unchanged(text: str) -> None:
    assert redact(text) == text


def test_keys_are_matched_case_insensitively() -> None:
    assert "abc" not in redact("PASSWORD=abc")
    assert "abc" not in redact("Password: abc")


def test_redact_is_idempotent() -> None:
    once = redact("password=hunter2 ?code=abc")
    assert redact(once) == once


def _logger_with_buffer() -> tuple[logging.Logger, io.StringIO]:
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.addFilter(RequestIdFilter())
    handler.setFormatter(RedactingFormatter(cq_logging.LOG_FORMAT))
    logger = logging.Logger("cq.test.redaction")
    logger.addHandler(handler)
    return logger, buffer


def test_formatter_redacts_the_message() -> None:
    logger, buffer = _logger_with_buffer()
    logger.warning("bad login password=%s", "hunter2")
    assert "hunter2" not in buffer.getvalue()
    assert f"password={REDACTED}" in buffer.getvalue()


def test_formatter_redacts_the_traceback_too() -> None:
    """Exception text can hold user input (a pydantic error holds the rejected value)."""
    logger, buffer = _logger_with_buffer()
    try:
        raise ValueError("rejected input password=hunter2")
    except ValueError:
        logger.exception("something failed")
    output = buffer.getvalue()
    assert "Traceback" in output
    assert "hunter2" not in output


def test_request_id_is_in_the_line_inside_a_request_and_a_dash_outside() -> None:
    logger, buffer = _logger_with_buffer()
    logger.warning("outside")
    token = request_id_var.set("abc123")
    try:
        logger.warning("inside")
    finally:
        request_id_var.reset(token)
    lines = buffer.getvalue().splitlines()
    assert "[-] outside" in lines[0]
    assert "[abc123] inside" in lines[1]


@pytest.fixture
def clean_root_handlers() -> Iterator[None]:
    """Remove the handlers configure_logging adds, and restore the root level, after the test."""
    root = logging.getLogger()
    level = root.level
    before = list(root.handlers)
    yield
    for handler in list(root.handlers):
        if handler not in before:
            root.removeHandler(handler)
    root.setLevel(level)


def _our_handlers() -> list[logging.Handler]:
    return [h for h in logging.getLogger().handlers if isinstance(h, cq_logging._StdoutHandler)]


@pytest.mark.usefixtures("clean_root_handlers")
def test_configure_logging_is_idempotent() -> None:
    cq_logging.configure_logging()
    cq_logging.configure_logging()
    cq_logging.configure_logging()
    assert len(_our_handlers()) == 1


@pytest.mark.usefixtures("clean_root_handlers")
def test_configure_logging_writes_redacted_lines_to_the_current_stdout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cq_logging.configure_logging()
    logging.getLogger("cq.test.stdout").warning("password=hunter2 ok")
    out = capsys.readouterr().out
    assert "hunter2" not in out
    assert "WARNING cq.test.stdout [-]" in out


@pytest.mark.usefixtures("clean_root_handlers")
def test_configure_logging_routes_uvicorn_through_the_root_handler() -> None:
    uvicorn_access = logging.getLogger("uvicorn.access")
    uvicorn_access.addHandler(logging.NullHandler())
    uvicorn_access.propagate = False
    cq_logging.configure_logging()
    assert uvicorn_access.handlers == []
    assert uvicorn_access.propagate is True
    assert logging.getLogger("httpx").level == logging.WARNING
