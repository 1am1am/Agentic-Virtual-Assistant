"""GET /health: 200 with db ok, 503 with db error (docs/03 §8). No database needed: ping_db is patched."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _client(monkeypatch: pytest.MonkeyPatch, *, db_ok: bool) -> TestClient:
    monkeypatch.setattr("app.main.ping_db", lambda: db_ok)
    settings = Settings(_env_file=None, llm_mode="replay", google_calendar_mode="fake")
    return TestClient(create_app(settings))


def test_health_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _client(monkeypatch, db_ok=True).get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "db": "ok",
        "llm_mode": "replay",
        "calendar_mode": "fake",
    }


def test_health_degraded_when_db_down(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _client(monkeypatch, db_ok=False).get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["db"] == "error"
