"""Settings loaded from .env with pydantic-settings (docs/01 §8 Configuration).

Owner: M1 | Layer: L0 | Status: minimal (T1.1: fields used by /health and the database; T1.4: calendar_token_key; T1.6: Gemini and LLM quota settings, show_llm_log_page; T1.8: allow_test_regulation; T1.12.3: AppEnv.PRODUCTION and the production guard; change emails: change_email_since)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from email.errors import HeaderParseError
from email.headerregistry import Address
from enum import StrEnum
from functools import lru_cache
from typing import Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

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
JEV_EXTRACTION_PROMPT_VERSION = "extraction/v23"

_PSYCOPG_PREFIX = "postgresql+psycopg://"
_LEGACY_PREFIXES = ("postgresql://", "postgres://")
MIN_PRODUCTION_SECRET_KEY_LENGTH = 16
_NON_PUBLIC_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


class Settings(BaseSettings):
    """Application settings. Field names equal the .env variable names in lower case.

    Variables in .env that are not declared here yet are ignored, so the full
    .env.example works before every module's settings exist.
    """

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    app_env: AppEnv = AppEnv.DEVELOPMENT
    database_url: str = Field(
        default="postgresql+psycopg://campusquest:campusquest@localhost:5432/campusquest",
        repr=False,
    )
    secret_key: str = Field(default="", repr=False)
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
    extraction_provider: Literal["gemini", "jev"] = "gemini"
    drl_tagger_provider: Literal["gemini", "jev"] = "gemini"
    text_embeddings_provider: Literal["gemini", "lexical"] = "gemini"
    # Internal account allowlist for the reviewed Jev v23 canary.
    jev_canary_user_ids: frozenset[UUID] = Field(default_factory=frozenset, repr=False)
    jev_gemini_assist: bool = False
    typesafe_api_key: SecretStr = SecretStr("")
    typesafe_model: str = Field(default="jev-1.14.0", pattern=r"^jev-\d+\.\d+\.\d+$")
    typesafe_max_calls_per_minute: int = Field(default=30, ge=1)
    jev_extraction_timeout_seconds: float = Field(default=18.0, gt=0, le=60)
    # Flag of GET /dev/llm-logs (docs/03 §8). Off unless .env turns it on.
    show_llm_log_page: bool = False
    # INV-9 (docs/02 §5): with APP_ENV=demo a TEST regulation may be activated only when this is
    # true. Default false = safe. M4's regulation_loader enforces it (it still reads its own copy
    # of this variable from .env until M4 switches to this field).
    allow_test_regulation: bool = False
    feature_llm_change_summary: bool = False
    feature_discord_enabled: bool = False
    feature_discord_dms_enabled: bool = False
    feature_discord_digest_enabled: bool = False
    discord_app_id: str = ""
    discord_guild_id: str = ""
    discord_feed_channel_id: str = ""
    discord_command_channel_id: str = ""
    discord_public_key: str = ""
    discord_bot_token: SecretStr = SecretStr("")
    discord_client_secret: SecretStr = SecretStr("")
    discord_oauth_redirect_uri: str = ""
    discord_feed_activated_at: datetime | None = None
    # Plan 4B: HMAC key of POST /internal/ingest/facebook. Empty = the endpoint is not mounted.
    ingest_webhook_secret: SecretStr = SecretStr("")
    # Fanpage list of the Facebook crawler, edited on /admin/crawler. Empty = the repository copy
    # workers/facebook_crawler/pages.txt (VPS: the file shared with the crawler container).
    crawler_pages_file: str = ""
    auth_smtp_host: str = ""
    auth_smtp_port: int = Field(default=587, ge=1, le=65535)
    auth_smtp_mode: Literal["starttls", "tls", "plain"] = "starttls"
    auth_smtp_username: str = Field(default="", repr=False)
    auth_smtp_password: SecretStr = SecretStr("")
    auth_mail_from: str = ""
    # Emails about significant changes of planned activities (sent through AUTH_SMTP_*). One value
    # is both the feature flag and the backlog cutoff: empty = off; an ISO 8601 time WITH an offset
    # = on, and no notification delivered before that time is ever emailed.
    change_email_since: datetime | None = None

    def jev_canary_prompt_version(self, user_id: UUID | None) -> str | None:
        """Return the reviewed prompt for an enrolled submitter under the Gemini default."""
        if self.extraction_provider == "gemini" and user_id in self.jev_canary_user_ids:
            return JEV_EXTRACTION_PROMPT_VERSION
        return None

    @model_validator(mode="after")
    def _check_auth_mail(self) -> Self:
        """Validate opt-in account email without including configuration values in errors."""

        username = self.auth_smtp_username
        has_password = bool(self.auth_smtp_password.get_secret_value())
        if not self.auth_smtp_host:
            if self.auth_mail_from or username or has_password:
                raise ValueError("AUTH_SMTP_HOST is required when account email is configured")
            return self
        if bool(username) != has_password:
            raise ValueError(
                "Set both AUTH_SMTP_USERNAME and AUTH_SMTP_PASSWORD, or leave both empty"
            )
        if self.auth_smtp_mode == "plain" and (
            self.app_env == AppEnv.PRODUCTION
            or self.auth_smtp_host not in {"localhost", "127.0.0.1", "::1"}
            or username
        ):
            raise ValueError(
                "Plain account SMTP is only allowed without credentials on local development"
            )
        try:
            sender = Address(addr_spec=self.auth_mail_from)
            base = urlsplit(self.public_base_url)
            _ = base.port
        except (ValueError, HeaderParseError):
            raise ValueError(
                "Account mail needs a valid AUTH_MAIL_FROM and PUBLIC_BASE_URL"
            ) from None
        if not self.auth_mail_from.isascii() or sender.addr_spec != self.auth_mail_from:
            raise ValueError("AUTH_MAIL_FROM must be a single email address")
        if (
            base.scheme not in {"http", "https"}
            or not base.hostname
            or base.username is not None
            or base.password is not None
            or base.path not in {"", "/"}
            or base.query
            or base.fragment
            or any(char.isspace() for char in self.public_base_url)
        ):
            raise ValueError("Account email needs PUBLIC_BASE_URL set to the app origin")
        return self

    @property
    def change_email_enabled(self) -> bool:
        """Change emails need the switch-on time and an SMTP relay."""
        return self.change_email_since is not None and bool(self.auth_smtp_host)

    @field_validator("discord_feed_activated_at", "change_email_since", mode="before")
    @classmethod
    def _parse_activation_time(cls, value: object) -> datetime | None:
        """An empty, invalid or naive activation time turns the feature off, not the web process.

        >>> Settings._parse_activation_time("2026-12-13T00:00:00+07:00").utcoffset().seconds
        25200
        >>> Settings._parse_activation_time("2026-12-13T00:00:00") is None
        True
        """
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                return None
        return value if isinstance(value, datetime) and value.utcoffset() is not None else None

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
        use_jev = self.extraction_provider == "jev" or bool(self.jev_canary_user_ids)
        if use_jev and not self.typesafe_api_key.get_secret_value().strip():
            problems.append("TYPESAFE_API_KEY is required for Jev extraction")
        if (
            not use_jev
            and self.drl_tagger_provider == "jev"
            and not self.typesafe_api_key.get_secret_value().strip()
        ):
            problems.append("TYPESAFE_API_KEY is required for Jev ĐRL tagging")
        if (
            self.extraction_provider == "jev"
            and self.jev_gemini_assist
            and not (self.gemini_api_key.get_secret_value().strip() and self.gemini_model)
        ):
            problems.append("GEMINI_API_KEY and GEMINI_MODEL are required for Jev assist")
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

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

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
