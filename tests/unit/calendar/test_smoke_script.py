"""Smoke script tests (offline fake mode + localhost callback capture)."""

from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest

from app.config import get_settings
from scripts import smoke_google_calendar


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_smoke_google_calendar_fake_mode_succeeds(capsys) -> None:
    code = smoke_google_calendar.main(["--fake"])
    assert code == 0
    out = capsys.readouterr().out
    assert "[fake] revoke=ok" in out
    assert "busy_intervals=" in out


def test_capture_callback_ignores_favicon_and_captures_oauth_params() -> None:
    port = _free_local_port()
    redirect_uri = f"http://127.0.0.1:{port}/calendar/oauth/callback"
    statuses: list[int] = []

    def send_browser_requests() -> None:
        base = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                fav = httpx.get(f"{base}/favicon.ico", timeout=2.0)
                statuses.append(fav.status_code)
                break
            except httpx.HTTPError:
                time.sleep(0.02)
                continue
        cb = httpx.get(
            f"{base}/calendar/oauth/callback",
            params={"code": "auth-code-123", "state": "state-xyz"},
            timeout=2.0,
        )
        statuses.append(cb.status_code)

    sender = threading.Thread(target=send_browser_requests, daemon=True)
    sender.start()
    captured = smoke_google_calendar._capture_callback(redirect_uri, timeout_seconds=10.0)
    sender.join(timeout=5.0)

    assert statuses == [404, 200]
    assert captured == {"code": "auth-code-123", "state": "state-xyz"}


def test_smoke_google_calendar_real_flag_fails_when_oauth_missing(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setenv("GOOGLE_CALENDAR_MODE", "fake")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
    get_settings.cache_clear()
    try:
        code = smoke_google_calendar.main(["--real"])
        assert code == 1
        assert "Missing GOOGLE_OAUTH_CLIENT_ID" in capsys.readouterr().err
    finally:
        get_settings.cache_clear()
