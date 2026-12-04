"""Dockerfile checks (T1.12.4): behind a proxy, one worker, no migration at start, non-root user.

Owner: M1 | Layer: test
Plain text checks on the Dockerfile at the repository root: no Docker, no database, no network.
"""

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[3] / "Dockerfile"


def _text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def _cmd() -> str:
    """Everything from the last CMD instruction to the end of the file."""
    text = _text()
    return text[text.rindex("CMD") :]


def test_dockerfile_cmd_is_proxy_aware_single_worker_and_migration_free() -> None:
    cmd = _cmd()
    assert "--proxy-headers" in cmd and "--workers 1" in cmd
    assert "alembic" not in cmd


def test_dockerfile_runs_as_non_root() -> None:
    assert re.search(r"^USER\s+(?!root\b)\S+", _text(), re.MULTILINE)


def test_dockerfile_keeps_the_uvicorn_target() -> None:
    assert "app.main:create_app --factory" in _cmd()


def test_forwarded_allow_ips_star_is_quoted_for_the_shell() -> None:
    """An unquoted * is expanded by ``sh`` to the file names of /app: uvicorn would get garbage."""
    assert re.search(r"--forwarded-allow-ips '\*'", _cmd())
