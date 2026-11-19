"""Settings loaded from .env with pydantic-settings (docs/01 §8 Configuration).

Owner: M1 | Layer: L0 | Status: minimal (T1.1: fields used by /health and the database; T1.4: calendar_token_key; T1.5/T1.6 add the rest)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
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
    # Fernet key for Google refresh tokens (core.crypto). SecretStr: never shown by repr()/logs.
    # Generate: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    calendar_token_key: SecretStr = SecretStr("")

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
