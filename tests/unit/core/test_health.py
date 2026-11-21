"""GET /health: 200 with db ok, 503 with db error (docs/03 §8). No database needed: ping_db is patched.

Status: updated for T1.6 (the `llm` field: ok / misconfigured / fake / replay).
"""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

# Low-entropy placeholder built at run time: looks like nothing to gitleaks, yet is unique enough to detect a leak.
FAKE_KEY = "fake-" * 4
NO_GEMINI = {"gemini_api_key": "", "gemini_model": "", "gemini_embed_model": ""}


def _client(monkeypatch: pytest.MonkeyPatch, *, db_ok: bool, **overrides: str) -> TestClient:
    monkeypatch.setattr("app.main.ping_db", lambda: db_ok)
    values = {"llm_mode": "replay", "google_calendar_mode": "fake", **NO_GEMINI} | overrides
    return TestClient(create_app(Settings(_env_file=None, **values)))


def test_health_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _client(monkeypatch, db_ok=True).get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "db": "ok",
        "llm_mode": "replay",
        "llm": "replay",
        "calendar_mode": "fake",
    }


def test_health_degraded_when_db_down(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _client(monkeypatch, db_ok=False).get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["db"] == "error"


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"llm_mode": "fake"}, "fake"),
        ({"llm_mode": "replay"}, "replay"),
        ({"llm_mode": "real"}, "misconfigured"),
        ({"llm_mode": "real", "gemini_api_key": "k", "gemini_model": "m"}, "misconfigured"),
        (
            {
                "llm_mode": "real",
                "gemini_api_key": "k",
                "gemini_model": "m",
                "gemini_embed_model": "e",
            },
            "ok",
        ),
    ],
)
def test_health_reports_the_llm_state(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, str], expected: str
) -> None:
    body = _client(monkeypatch, db_ok=True, **overrides).get("/health").json()
    assert body["llm"] == expected
    assert body["llm_mode"] == overrides["llm_mode"]


def test_misconfigured_llm_does_not_make_the_app_unhealthy(monkeypatch: pytest.MonkeyPatch) -> None:
    """M01 §8: a missing key never stops the app; only the database decides 200 vs 503."""
    response = _client(monkeypatch, db_ok=True, llm_mode="real").get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_never_shows_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(
        monkeypatch,
        db_ok=True,
        llm_mode="real",
        gemini_api_key=FAKE_KEY,
        gemini_model="m",
        gemini_embed_model="e",
    )
    assert FAKE_KEY not in client.get("/health").text
