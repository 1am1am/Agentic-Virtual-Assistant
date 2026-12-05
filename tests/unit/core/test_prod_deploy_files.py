"""Production deployment files (T1.12.5): compose, Caddyfile, env template, Makefile, .gitignore.

Owner: M1 | Layer: test
Plain text and YAML checks on files at the repository root: no Docker, no database, no network.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
COMPOSE_PATH = ROOT / "docker-compose.prod.yml"


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


COMPOSE = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))["services"]
CADDY = _read("Caddyfile")
ENV = _read(".env.production.example")
MAKEFILE = _read("Makefile")


def _env_keys(text: str) -> dict[str, str]:
    """{name: value} of the KEY=value lines of an env file (comments and blank lines skipped)."""
    pairs = (
        line.split("=", 1) for line in text.splitlines() if re.match(r"[A-Z][A-Z0-9_]*=", line)
    )
    return {key: value for key, value in pairs}


def _env_file_paths(service: dict) -> list[str]:
    """The paths of a service's ``env_file`` in either the short or the long syntax."""
    entries = service["env_file"]
    entries = [entries] if isinstance(entries, (str, dict)) else entries
    return [entry if isinstance(entry, str) else entry["path"] for entry in entries]


def _recipe(target: str) -> str:
    match = re.search(rf"^{target}:.*\n((?:\t.*\n?)*)", MAKEFILE, re.MULTILINE)
    assert match, f"Makefile has no target {target}"
    return match.group(0)


# --- docker-compose.prod.yml ---------------------------------------------------------------


def test_only_caddy_publishes_ports() -> None:
    assert COMPOSE["caddy"]["ports"] == ["80:80", "443:443"]
    for name in ("db", "app", "migrate"):
        assert "ports" not in COMPOSE[name]


def test_the_expected_services_exist() -> None:
    assert set(COMPOSE) == {"db", "migrate", "app", "caddy"}


def test_db_uses_pgvector_image_and_a_named_volume() -> None:
    assert COMPOSE["db"]["image"] == "pgvector/pgvector:pg16"
    assert any(v.startswith("pgdata:") for v in COMPOSE["db"]["volumes"])


def test_db_has_a_pg_isready_healthcheck_and_restarts() -> None:
    assert "pg_isready" in " ".join(COMPOSE["db"]["healthcheck"]["test"])
    assert COMPOSE["db"]["restart"] == "unless-stopped"


def test_app_waits_for_migrations_to_complete() -> None:
    dep = COMPOSE["app"]["depends_on"]["migrate"]
    assert dep["condition"] == "service_completed_successfully"


def test_migrate_runs_alembic_once_with_the_app_image_after_the_database_is_healthy() -> None:
    migrate = COMPOSE["migrate"]
    assert migrate["command"] == ["alembic", "upgrade", "head"]
    assert migrate["image"] == COMPOSE["app"]["image"]
    assert migrate["restart"] == "no"  # the string "no": YAML's bare no would be False
    assert migrate["depends_on"]["db"]["condition"] == "service_healthy"
    assert migrate["environment"] == COMPOSE["app"]["environment"]
    assert _env_file_paths(migrate) == _env_file_paths(COMPOSE["app"])


def test_app_is_internal_only_and_restarts() -> None:
    app = COMPOSE["app"]
    assert app["expose"] == ["8000"]
    assert app["restart"] == "unless-stopped"
    assert _env_file_paths(app) == [".env.production"]


def test_app_gets_database_url_and_public_urls_from_the_env_file_values() -> None:
    env = COMPOSE["app"]["environment"]
    assert env["DATABASE_URL"] == (
        "postgresql+psycopg://campusquest:${POSTGRES_PASSWORD}@db:5432/campusquest"
    )
    assert env["PUBLIC_BASE_URL"] == "https://${DOMAIN}"
    assert env["GOOGLE_OAUTH_REDIRECT_URI"] == "https://${DOMAIN}/calendar/oauth/callback"


def test_caddy_starts_after_a_healthy_app_and_keeps_its_certificates() -> None:
    caddy = COMPOSE["caddy"]
    assert caddy["image"] == "caddy:2"
    assert caddy["depends_on"]["app"]["condition"] == "service_healthy"
    assert caddy["environment"]["DOMAIN"].startswith("${DOMAIN")
    assert any(v.startswith("./Caddyfile:/etc/caddy/Caddyfile") for v in caddy["volumes"])
    assert any(v.startswith("caddy_data:") for v in caddy["volumes"])
    assert caddy["restart"] == "unless-stopped"


def test_every_named_volume_is_declared() -> None:
    declared = set(yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))["volumes"])
    used = {
        v.split(":", 1)[0]
        for service in COMPOSE.values()
        for v in service.get("volumes", [])
        if not v.startswith((".", "/"))
    }
    assert used <= declared


# --- Caddyfile -----------------------------------------------------------------------------


def test_caddy_proxies_blocks_internal_paths_and_caps_body() -> None:
    assert "reverse_proxy app:8000" in CADDY
    assert "/internal/*" in CADDY and "/dev/*" in CADDY
    assert "max_size 6MB" in CADDY and "{$DOMAIN}" in CADDY


def test_caddy_answers_404_for_internal_paths_before_proxying() -> None:
    matcher = re.search(r"^\s*@internal path (.+)$", CADDY, re.MULTILINE)
    assert matcher
    assert set(matcher.group(1).split()) >= {"/internal", "/internal/*", "/dev", "/dev/*"}
    assert re.search(r"^\s*respond @internal 404$", CADDY, re.MULTILINE)


# --- .env.production.example ---------------------------------------------------------------


def test_env_template_has_names_only_for_secrets() -> None:
    for key in ("SECRET_KEY", "CALENDAR_TOKEN_KEY", "GEMINI_API_KEY", "POSTGRES_PASSWORD"):
        assert re.search(rf"^{key}=$", ENV, re.M)
    assert "APP_ENV=production" in ENV and "LLM_MODE=real" in ENV


def test_env_template_holds_no_secret_value() -> None:
    secrets = {
        key: value
        for key, value in _env_keys(ENV).items()
        if re.search(r"SECRET|KEY|PASSWORD|TOKEN", key)
    }
    assert secrets, "the template lists no secret names"
    assert {key for key, value in secrets.items() if value} == set()


def test_env_template_lines_are_plain_key_value_pairs() -> None:
    """No spaces and no inline comments: Compose and Docker parse those differently."""
    for line in ENV.splitlines():
        if line.strip() and not line.startswith("#"):
            assert re.fullmatch(r"[A-Z][A-Z0-9_]*=\S*", line), line


def test_env_template_names_exist_in_the_development_template() -> None:
    """A typo in a variable name would be silently ignored by Settings (extra='ignore')."""
    extra = set(_env_keys(ENV)) - set(_env_keys(_read(".env.example")))
    assert extra <= {"POSTGRES_PASSWORD", "DOMAIN"}


def test_env_template_production_values() -> None:
    keys = _env_keys(ENV)
    assert keys["APP_ENV"] == "production"
    assert keys["LLM_MODE"] == "real" and keys["GOOGLE_CALENDAR_MODE"] == "real"
    assert keys["COOKIE_SECURE"] == "true"
    assert keys["ALLOW_TEST_REGULATION"] == "false" and keys["SHOW_LLM_LOG_PAGE"] == "false"
    assert keys["DOMAIN"], "DOMAIN needs a placeholder so `docker compose config` passes"
    # Derived from DOMAIN by the compose file: a second copy here would be silently overridden.
    assert "PUBLIC_BASE_URL" not in keys and "GOOGLE_OAUTH_REDIRECT_URI" not in keys
    assert "DATABASE_URL" not in keys


# --- Makefile ------------------------------------------------------------------------------


def test_makefile_prod_compose_command() -> None:
    assert re.search(
        r"^PROD_COMPOSE\s*=\s*\$\(COMPOSE\) -f docker-compose\.prod\.yml --env-file \.env\.production$",
        MAKEFILE,
        re.MULTILINE,
    )


@pytest.mark.parametrize(
    "target", ["prod-env-check", "prod-up", "prod-down", "prod-logs", "prod-migrate"]
)
def test_makefile_prod_targets_are_declared(target: str) -> None:
    phony = " ".join(re.findall(r"^\.PHONY:(.*)$", MAKEFILE, re.MULTILINE))
    assert target in phony.split()
    assert re.search(rf"^{target}:", MAKEFILE, re.MULTILINE)


@pytest.mark.parametrize("target", ["prod-up", "prod-migrate"])
def test_makefile_checks_the_env_file_before_starting_anything(target: str) -> None:
    assert re.search(rf"^{target}:\s*prod-env-check\b", MAKEFILE, re.MULTILINE)


def test_makefile_env_check_names_the_four_secrets() -> None:
    recipe = _recipe("prod-env-check")
    for key in ("SECRET_KEY", "CALENDAR_TOKEN_KEY", "GEMINI_API_KEY", "POSTGRES_PASSWORD"):
        assert key in recipe
    assert ".env.production" in recipe


def test_makefile_prod_targets_use_the_prod_compose_command() -> None:
    for target in ("prod-up", "prod-down", "prod-logs", "prod-migrate"):
        assert "$(PROD_COMPOSE)" in _recipe(target), target


def test_makefile_prod_down_never_deletes_volumes() -> None:
    recipe = _recipe("prod-down")
    assert " -v" not in recipe and "--volumes" not in recipe


def test_makefile_prod_migrate_runs_the_migrate_service() -> None:
    assert "run --rm migrate" in _recipe("prod-migrate")


# --- .gitignore ----------------------------------------------------------------------------


def _git_check_ignore(path: str) -> int:
    """Exit code of ``git check-ignore -q``: 0 ignored, 1 not ignored. Skips without git."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    result = subprocess.run(
        [git, "check-ignore", "-q", path], cwd=ROOT, capture_output=True, check=False
    )
    if result.returncode not in (0, 1):
        pytest.skip("not inside a git work tree")
    return result.returncode


def test_env_production_and_backups_are_git_ignored() -> None:
    assert _git_check_ignore(".env.production") == 0
    assert _git_check_ignore("backups/campusquest_20261205_000000.dump") == 0


def test_the_env_templates_are_not_git_ignored() -> None:
    assert _git_check_ignore(".env.production.example") == 1
    assert _git_check_ignore(".env.example") == 1


# --- the demo compose file (Task 4 left the container without a migration) ---------------------


def test_the_demo_compose_app_still_migrates_at_start() -> None:
    """T1.12.4 removed ``alembic`` from the Dockerfile CMD; the demo laptop needs it here."""
    demo = yaml.safe_load(_read("docker-compose.yml"))["services"]["app"]
    command = " ".join(demo["command"])
    assert "alembic upgrade head" in command
    assert "exec uvicorn app.main:create_app --factory" in command
    assert "--workers 1" in command
