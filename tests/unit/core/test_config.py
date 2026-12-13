"""Settings: explicit values, mode validation, driver normalisation, unknown variables ignored,
and the production guard (T1.12.3)."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
import yaml
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.config import AppEnv, Settings, read_app_env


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


def test_allow_test_regulation_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-9: the safe default; a TEST regulation needs an explicit opt-in in demo."""
    monkeypatch.delenv("ALLOW_TEST_REGULATION", raising=False)
    assert Settings(_env_file=None).allow_test_regulation is False


@pytest.mark.parametrize(("raw", "expected"), [("true", True), ("false", False), ("1", True)])
def test_allow_test_regulation_reads_the_env_variable(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool
) -> None:
    monkeypatch.setenv("ALLOW_TEST_REGULATION", raw)
    assert Settings(_env_file=None).allow_test_regulation is expected


# --- production guard (T1.12.3) -----------------------------------------------------------------

_GOOD_SECRET = "s" * 32
_GOOD_FERNET_KEY = Fernet.generate_key().decode()


def _prod(**over: object) -> Settings:
    """A valid production Settings; ``over`` replaces or adds fields. Ignores .env and the shell."""
    values: dict[str, object] = {
        "app_env": "production",
        "secret_key": _GOOD_SECRET,
        "calendar_token_key": _GOOD_FERNET_KEY,
        "public_base_url": "https://campusquest.example.com",
        "llm_mode": "real",
        "google_calendar_mode": "real",
        "cookie_secure": True,
        "show_llm_log_page": False,
    }
    values.update(over)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def _dev(**over: object) -> Settings:
    """A development Settings; ``over`` replaces or adds fields. Ignores .env."""
    return Settings(_env_file=None, app_env="development", **over)  # type: ignore[arg-type]


def test_production_accepts_valid_settings() -> None:
    s = _prod()
    assert s.app_env == AppEnv.PRODUCTION


def test_production_is_the_string_production() -> None:
    assert AppEnv.PRODUCTION == "production"
    assert AppEnv("demo") is AppEnv.DEMO


def test_production_rejects_short_secret_key() -> None:
    with pytest.raises(ValidationError):
        _prod(secret_key="short")


def test_production_accepts_a_secret_key_of_exactly_16_characters() -> None:
    assert _prod(secret_key="k" * 16).secret_key == "k" * 16


def test_production_rejects_empty_secret_key() -> None:
    with pytest.raises(ValidationError):
        _prod(secret_key="")


@pytest.mark.parametrize("key", ["not-a-fernet-key", "", "a" * 44])
def test_production_rejects_invalid_fernet_key(key: str) -> None:
    with pytest.raises(ValidationError):
        _prod(calendar_token_key=key)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "https://localhost:8000",
        "https://127.0.0.1",
        "https://LOCALHOST",
        "https://[::1]",
        "https://0.0.0.0",
        "example.com",
        "https://",
        "",
    ],
)
def test_production_rejects_non_public_base_url(url: str) -> None:
    with pytest.raises(ValidationError):
        _prod(public_base_url=url)


def test_production_accepts_an_https_scheme_in_any_case() -> None:
    assert _prod(public_base_url="HTTPS://campusquest.example.com").app_env == AppEnv.PRODUCTION


@pytest.mark.parametrize(
    ("field", "mode"),
    [("llm_mode", "fake"), ("llm_mode", "replay"), ("google_calendar_mode", "fake")],
)
def test_production_rejects_fake_modes(field: str, mode: str) -> None:
    with pytest.raises(ValidationError):
        _prod(**{field: mode})


def test_production_canary_loads_account_ids_and_requires_a_typesafe_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = UUID("00000000-0000-0000-0000-000000000001")
    monkeypatch.setenv("JEV_CANARY_USER_IDS", f'["{user_id}"]')

    with pytest.raises(ValidationError, match="TYPESAFE_API_KEY is required for Jev extraction"):
        _prod(extraction_provider="gemini", typesafe_api_key="")

    settings = _prod(extraction_provider="gemini", typesafe_api_key="test-placeholder")
    assert settings.jev_canary_user_ids == frozenset({user_id})
    assert settings.jev_canary_prompt_version(user_id) == "extraction/v23"
    assert settings.jev_canary_prompt_version(None) is None


def test_production_forces_secure_cookie_and_hides_llm_logs() -> None:
    s = _prod(cookie_secure=False, show_llm_log_page=True)
    assert s.cookie_secure is True
    assert s.show_llm_log_page is False


def test_production_jev_drl_tagger_requires_a_typesafe_key() -> None:
    with pytest.raises(ValidationError, match="TYPESAFE_API_KEY is required for Jev ĐRL"):
        _prod(drl_tagger_provider="jev", typesafe_api_key="")
    assert (
        _prod(drl_tagger_provider="jev", typesafe_api_key="test-placeholder").drl_tagger_provider
        == "jev"
    )


def test_production_error_lists_every_problem_and_leaks_no_value() -> None:
    with pytest.raises(ValidationError) as caught:
        _prod(secret_key="short-secret", calendar_token_key="bad-key-value", llm_mode="fake")
    text = str(caught.value)
    assert "SECRET_KEY" in text and "CALENDAR_TOKEN_KEY" in text and "LLM_MODE" in text
    assert "short-secret" not in text and "bad-key-value" not in text


@pytest.mark.parametrize("env", ["development", "demo"])
def test_guard_does_not_apply_outside_production(env: str) -> None:
    """Weak values are accepted outside production. Every guarded field is passed explicitly, so
    the test does not depend on SECRET_KEY, LLM_MODE, ... exported by the developer's shell."""
    s = Settings(
        _env_file=None,
        app_env=env,  # type: ignore[arg-type]
        secret_key="",
        calendar_token_key="",
        public_base_url="http://localhost:8000",
        llm_mode="fake",
        google_calendar_mode="fake",
        cookie_secure=False,
        show_llm_log_page=True,
    )
    assert s.cookie_secure is False and s.show_llm_log_page is True


def test_development_is_unchanged() -> None:
    assert _dev(secret_key="x" * 16, cookie_secure=False).cookie_secure is False


def test_app_env_is_read_from_the_environment_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", _GOOD_SECRET)
    monkeypatch.setenv("CALENDAR_TOKEN_KEY", _GOOD_FERNET_KEY)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://campusquest.example.com")
    monkeypatch.setenv("LLM_MODE", "real")
    monkeypatch.setenv("GOOGLE_CALENDAR_MODE", "real")
    assert Settings(_env_file=None).app_env == AppEnv.PRODUCTION


def test_invalid_app_env_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="prod")  # type: ignore[arg-type]


def test_read_app_env_ignores_every_other_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    """The seed script must learn APP_ENV even when the production guard would reject the rest."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setenv("LLM_MODE", "fake")
    assert read_app_env() == AppEnv.PRODUCTION


def test_read_app_env_defaults_to_development(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.chdir("/")  # no .env here
    assert read_app_env() == AppEnv.DEVELOPMENT


# --- change emails ------------------------------------------------------------------------------


def test_change_email_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CHANGE_EMAIL_SINCE", raising=False)
    assert Settings(_env_file=None).change_email_since is None


def test_change_email_since_reads_the_env_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHANGE_EMAIL_SINCE", "2026-12-13T07:00:00+07:00")
    assert Settings(_env_file=None).change_email_since == datetime(2026, 12, 13, tzinfo=UTC)


@pytest.mark.parametrize("raw", ["", "soon", "2026-12-13", "2026-12-13T07:00:00"])
def test_change_email_stays_off_for_an_empty_invalid_or_naive_time(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("CHANGE_EMAIL_SINCE", raw)
    assert Settings(_env_file=None).change_email_since is None


def test_change_email_limits_file() -> None:
    """The approved rules: 10 minutes, 24 hours, 60 per 24 hours."""
    path = Path(__file__).resolve().parents[3] / "data" / "config" / "notification_email.yaml"
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {
        "delay_minutes": 10,
        "max_age_hours": 24,
        "daily_cap": 60,
        "max_attempts": 3,
        "retry_minutes": 5,
        "batch_limit": 20,
    }
