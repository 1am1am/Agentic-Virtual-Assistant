"""Settings loaded from .env with pydantic-settings (docs/01 §8 Configuration).

Owner: M1 | Layer: L0 | Status: minimal (T1.1: fields used by /health and the database; T1.4: calendar_token_key; T1.6: Gemini and LLM quota settings, show_llm_log_page; T1.8: allow_test_regulation; T1.12.3: AppEnv.PRODUCTION and the production guard)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from enum import StrEnum
from functools import lru_cache
from typing import Literal, Self
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppEnv(StrEnum):
    """Where the app runs. A StrEnum compares equal to its string (``AppEnv.DEMO == "demo"``)."""

    DEVELOPMENT = "development"
    DEMO = "demo"
    PRODUCTION = "production"


LLMMode = Literal["real", "fake", "replay"]
CalendarMode = Literal["real", "fake"]

_PSYCOPG_PREFIX = "postgresql+psycopg://"
_LEGACY_PREFIXES = ("postgresql://", "postgres://")
MIN_PRODUCTION_SECRET_KEY_LENGTH = 16
_NON_PUBLIC_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


class Settings(BaseSettings):
    """Application settings. Field names equal the .env variable names in lower case.

    Variables in .env that are not declared here yet are ignored, so the full
    .env.example works before every module's settings exist.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: AppEnv = AppEnv.DEVELOPMENT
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

    @model_validator(mode="after")
    def _check_production(self) -> Self:
        """Refuse to start a production process with weak or non-public settings (T1.12.3).

        Does nothing unless ``app_env`` is production. Otherwise every problem is collected and
        reported in one ``ValueError`` (Pydantic shows it as ``ValidationError``) so the operator
        fixes ``.env.production`` in one go. Messages name variables, never their values.
        Then forces ``cookie_secure=True`` and ``show_llm_log_page=False``.

        >>> Settings(_env_file=None, app_env="demo").cookie_secure
        False
        """
        if self.app_env != AppEnv.PRODUCTION:
            return self
        problems: list[str] = []
        if len(self.secret_key) < MIN_PRODUCTION_SECRET_KEY_LENGTH:
            problems.append(
                f"SECRET_KEY must have at least {MIN_PRODUCTION_SECRET_KEY_LENGTH} characters"
            )
        if not _is_fernet_key(self.calendar_token_key.get_secret_value()):
            problems.append("CALENDAR_TOKEN_KEY must be a valid Fernet key")
        if not _is_public_https_url(self.public_base_url):
            problems.append("PUBLIC_BASE_URL must be an https:// URL with a public host")
        if self.llm_mode != "real":
            problems.append("LLM_MODE must be real")
        if self.google_calendar_mode != "real":
            problems.append("GOOGLE_CALENDAR_MODE must be real")
        if problems:
            raise ValueError("Invalid production settings: " + "; ".join(problems))
        self.cookie_secure = True
        self.show_llm_log_page = False
        return self


def _is_fernet_key(value: str) -> bool:
    """[pure] True if ``value`` is a valid Fernet key (32 url-safe base64-encoded bytes).

    >>> _is_fernet_key(""), _is_fernet_key("not-a-fernet-key")
    (False, False)
    """
    try:
        Fernet(value)
    except (ValueError, TypeError):
        return False
    return True


def _is_public_https_url(url: str) -> bool:
    """[pure] True if ``url`` uses https and its host is not localhost or a loopback address.

    >>> _is_public_https_url("https://campusquest.example.com")
    True
    >>> _is_public_https_url("https://localhost:8000"), _is_public_https_url("http://example.com")
    (False, False)
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:  # e.g. an unbalanced "[" in the host
        return False
    return parts.scheme == "https" and bool(host) and host not in _NON_PUBLIC_HOSTS


class _EnvOnlySettings(BaseSettings):
    """Reads only APP_ENV, so it never trips the production guard of ``Settings``."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: AppEnv = AppEnv.DEVELOPMENT


def read_app_env() -> AppEnv:
    """Return ``APP_ENV`` (environment variable, then ``.env``) without building ``Settings``.

    For scripts that must refuse to run in production even when the rest of the production
    settings are missing or invalid (``scripts/seed_demo.py``). Not cached: it follows the
    current environment. An unknown value raises Pydantic's ``ValidationError``.

    >>> read_app_env() in set(AppEnv)
    True
    """
    return _EnvOnlySettings().app_env


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (read once; tests build their own Settings)."""
    return Settings()
