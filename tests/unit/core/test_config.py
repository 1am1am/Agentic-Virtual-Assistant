"""Settings: explicit values, mode validation, driver normalisation, unknown variables ignored."""

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_explicit_values_win() -> None:
    settings = Settings(_env_file=None, app_env="demo", llm_mode="replay", cookie_secure=True)
    assert settings.app_env == "demo"
    assert settings.llm_mode == "replay"
    assert settings.cookie_secure is True


def test_invalid_llm_mode_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_mode="bogus")


@pytest.mark.parametrize("prefix", ["postgresql://", "postgres://"])
def test_legacy_database_url_gets_psycopg_driver(prefix: str) -> None:
    settings = Settings(_env_file=None, database_url=f"{prefix}u:p@localhost:5432/d")
    assert settings.database_url == "postgresql+psycopg://u:p@localhost:5432/d"


def test_psycopg_url_is_unchanged() -> None:
    url = "postgresql+psycopg://u:p@db:5432/d"
    assert Settings(_env_file=None, database_url=url).database_url == url


def test_unknown_variables_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "anything")
    monkeypatch.setenv("FEATURE_POSTER", "false")
    assert Settings(_env_file=None).app_env in {"development", "demo"}
