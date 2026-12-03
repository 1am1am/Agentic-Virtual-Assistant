"""Settings loaded from .env with pydantic-settings (docs/01 §8 Configuration).

Owner: M1 | Layer: L0 | Status: minimal (T1.1: fields used by /health and the database; T1.4: calendar_token_key; T1.6: Gemini and LLM quota settings, show_llm_log_page; T1.8: allow_test_regulation)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["development", "demo"]
LLMMode = Literal["real", "fake", "replay"]
CalendarMode = Literal["real", "fake"]

_PSYCOPG_PREFIX = "postgresql+psycopg://"
_LEGACY_PREFIXES = ("postgresql://", "postgres://")


class Settings(BaseSettings):
    """Application settings. Field names equal the .env variable names in lower case.

    Variables in .env that are not declared here yet are ignored, so the full
    .env.example works before every module's settings exist.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: AppEnv = "development"
    database_url: str = "postgresql+psycopg://campusquest:campusquest@localhost:5432/campusquest"
    secret_key: str = ""
    cookie_secure: bool = False
    public_base_url: str = "http://localhost:8000"
    llm_mode: LLMMode = "fake"
    google_calendar_mode: CalendarMode = "fake"
    google_oauth_client_id: str = ""
    google_oauth_client_secret: SecretStr = SecretStr("")
    google_oauth_redirect_uri: str = "http://localhost:8000/calendar/oauth/callback"
    feature_google_calendar: bool = True
    # Fernet key for Google refresh tokens (core.crypto). SecretStr: never shown by repr()/logs.
    # Generate: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    calendar_token_key: SecretStr = SecretStr("")
    # Gemini (T1.6). Only app/llm/gateway.py reads these. No model-ID default: the ID is decided by
    # the team (D-01); in `real` mode an empty key or model makes /health report `misconfigured`.
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = ""
    gemini_embed_model: str = ""
    # Token bucket of the gateway (M01 §8): at most this many Gemini requests per minute.
    llm_max_calls_per_minute: int = Field(default=10, ge=1)
    # Flag of GET /dev/llm-logs (docs/03 §8). Off unless .env turns it on.
    show_llm_log_page: bool = False
    # INV-9 (docs/02 §5): with APP_ENV=demo a TEST regulation may be activated only when this is
    # true. Default false = safe. M4's regulation_loader enforces it (it still reads its own copy
    # of this variable from .env until M4 switches to this field).
    allow_test_regulation: bool = False
    feature_llm_change_summary: bool = False
    # Bot cao fanpage (app/api_server.py, chay rieng). Chi app/modules/fanpage/client.py doc 2 truong nay.
    scraper_api_url: str = "http://127.0.0.1:8800"
    scraper_api_key: SecretStr = SecretStr("")

    @field_validator("database_url")
    @classmethod
    def _use_psycopg_driver(cls, value: str) -> str:
        """Force the psycopg v3 driver.

        >>> Settings._use_psycopg_driver("postgresql://u:p@h:5432/d")
        'postgresql+psycopg://u:p@h:5432/d'
        """
        for legacy in _LEGACY_PREFIXES:
            if value.startswith(legacy):
                return _PSYCOPG_PREFIX + value[len(legacy) :]
        return value


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (read once; tests build their own Settings)."""
    return Settings()
