"""Smoke script test (offline fake mode)."""

from __future__ import annotations

from scripts import smoke_google_calendar


def test_smoke_google_calendar_fake_mode_succeeds(capsys) -> None:
    code = smoke_google_calendar.main(["--fake"])
    assert code == 0
    out = capsys.readouterr().out
    assert "[fake] revoke=ok" in out
    assert "busy_intervals=" in out
