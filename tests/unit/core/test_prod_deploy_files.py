"""Production deployment files (T1.12.5, T1.14.7, T1.14.8): compose, Caddyfile (proxy, security
headers, the 413 page), env template, Makefile, backup and restore targets, runbook, .gitignore.

Owner: M1 | Layer: test | Status: T1.14.8 added the security-header and 413 checks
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
RUNBOOK = _read("docs/notes/deploy-runbook.md")
# The Caddyfile without comment lines: a comment may name things the file must not contain.
CADDY_CODE = "\n".join(line for line in CADDY.splitlines() if not line.lstrip().startswith("#"))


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


def _makefile_var(name: str) -> str:
    """The value of a simple ``NAME := value`` (or ``=``) line of the Makefile."""
    match = re.search(rf"^{name}\s*:?=\s*(\S+)\s*$", MAKEFILE, re.MULTILINE)
    assert match, f"Makefile has no variable {name}"
    return match.group(1)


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


def test_app_edits_the_fanpage_file_it_shares_with_the_crawler() -> None:
    """/admin/crawler writes the crawler's fanpage list (2026-12-10); only `app` mounts it."""
    assert COMPOSE["app"]["environment"]["CRAWLER_PAGES_FILE"] == "/crawler-data/pages.txt"
    assert "./workers/facebook_crawler/docker-data:/crawler-data" in COMPOSE["app"]["volumes"]
    assert "volumes" not in COMPOSE["migrate"]


def test_caddy_starts_after_a_healthy_app_and_keeps_its_certificates() -> None:
    caddy = COMPOSE["caddy"]
    assert caddy["image"] == "caddy:2"
    assert caddy["depends_on"]["app"]["condition"] == "service_healthy"
    assert caddy["environment"]["DOMAIN"].startswith("${DOMAIN")
    assert any(v.startswith("./Caddyfile:/etc/caddy/Caddyfile") for v in caddy["volumes"])
    assert any(v.startswith("caddy_data:") for v in caddy["volumes"])
    assert caddy["restart"] == "unless-stopped"


def test_uploaded_evidence_survives_a_rebuild() -> None:
    """Evidence files live in a named volume the app user can write (2026-12-13)."""
    assert "evidence:/app/var/evidence" in COMPOSE["app"]["volumes"]
    dockerfile = _read("Dockerfile")
    assert "mkdir -p /app/var/evidence" in dockerfile and "chown -R app:app /app/var" in dockerfile
    assert dockerfile.index("chown -R app:app /app/var") < dockerfile.index("USER app")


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


# --- Caddyfile: security headers and the 413 page (T1.14.8) --------------------------------

SECURITY_HEADERS = ("Strict-Transport-Security", "X-Content-Type-Options", "Referrer-Policy")


def _caddy_header(name: str) -> str | None:
    """The value of a ``Name "value"`` line of the Caddyfile (quotes removed), or None."""
    match = re.search(rf'^\s*{re.escape(name)}\s+"([^"]*)"\s*$', CADDY_CODE, re.MULTILINE)
    return match.group(1) if match else None


def _caddy_413_message() -> str:
    """The text of the ``respond "..." 413`` line."""
    match = re.search(r'^\s*respond "([^"]+)" 413\s*$', CADDY_CODE, re.MULTILINE)
    assert match, 'the Caddyfile has no `respond "..." 413` line'
    return match.group(1)


def test_caddy_sets_security_headers() -> None:
    for header in SECURITY_HEADERS:
        assert _caddy_header(header) is not None, header
    assert _caddy_header("X-Content-Type-Options") == "nosniff"
    assert _caddy_header("Referrer-Policy") == "strict-origin-when-cross-origin"


def test_caddy_hsts_is_short_and_has_no_preload_or_subdomains() -> None:
    """Browsers cache HSTS for the whole max-age and a server cannot clear it: start short."""
    value = _caddy_header("Strict-Transport-Security")
    assert value is not None
    match = re.fullmatch(r"max-age=(\d+)", value)
    assert match, f"unexpected HSTS value: {value!r}"
    assert 300 <= int(match.group(1)) <= 7 * 24 * 3600  # raise it on purpose, in a later change
    assert "preload" not in CADDY_CODE.lower()
    assert "includesubdomains" not in CADDY_CODE.lower()


def test_caddy_sends_no_content_security_policy_yet() -> None:
    """The inline hx-headers and the HTMX config would need nonces first (plan, Task 8)."""
    assert "content-security-policy" not in CADDY_CODE.lower()


def test_caddy_security_headers_are_one_snippet_used_by_the_site_and_the_error_route() -> None:
    """An error response may not keep the main route headers, so the snippet is imported twice."""
    assert re.search(r"^\(security_headers\) \{", CADDY_CODE, re.MULTILINE)
    imports = re.findall(r"^\s*import security_headers\s*$", CADDY_CODE, re.MULTILINE)
    assert len(imports) == 2
    assert CADDY_CODE.count("Strict-Transport-Security") == 1


def test_caddy_answers_413_from_handle_errors() -> None:
    assert re.search(r"^\s*handle_errors\s*\{", CADDY_CODE, re.MULTILINE)
    assert re.search(
        r"^\s*@\w+ expression \{err\.status_code\} == 413\s*$", CADDY_CODE, re.MULTILINE
    )


def test_caddy_413_message_is_vietnamese_and_actionable() -> None:
    message = _caddy_413_message()
    assert message.startswith("Tệp quá lớn")
    assert "Hãy" in message  # tells the person what to do
    assert re.search(r"\d+ MB", message)


def test_caddy_413_message_names_a_limit_below_the_body_cap() -> None:
    cap = re.search(r"max_size (\d+)MB", CADDY_CODE)
    limit = re.search(r"(\d+) MB", _caddy_413_message())
    assert cap and limit
    assert int(limit.group(1)) < int(cap.group(1))


def test_caddy_413_response_is_utf8_plain_text() -> None:
    assert re.search(
        r'^\s*header Content-Type "text/plain; charset=utf-8"\s*$', CADDY_CODE, re.MULTILINE
    )


def test_caddyfile_is_utf8_without_bom_and_uses_lf() -> None:
    raw = (ROOT / "Caddyfile").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in raw
    raw.decode("utf-8")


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
    "target",
    [
        "prod-env-check",
        "prod-up",
        "prod-down",
        "prod-logs",
        "prod-migrate",
        "prod-backup",
        "prod-restore",
    ],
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
    for target in ("prod-up", "prod-down", "prod-logs", "prod-migrate", "prod-backup"):
        assert "$(PROD_COMPOSE)" in _recipe(target), target
    assert "$(PROD_COMPOSE)" in _recipe("prod-restore")


def test_makefile_prod_down_never_deletes_volumes() -> None:
    recipe = _recipe("prod-down")
    assert " -v" not in recipe and "--volumes" not in recipe


def test_makefile_prod_migrate_runs_the_migrate_service() -> None:
    assert "run --rm migrate" in _recipe("prod-migrate")


# --- Makefile: backup and restore (T1.14.7) ------------------------------------------------


def test_makefile_database_names_match_the_prod_compose_file() -> None:
    """The backup targets use DB_USER / DB_NAME; the compose file is where they are created."""
    env = COMPOSE["db"]["environment"]
    assert _makefile_var("DB_USER") == env["POSTGRES_USER"]
    assert _makefile_var("DB_NAME") == env["POSTGRES_DB"]


def test_makefile_prod_backup_dumps_in_custom_format_through_exec_t() -> None:
    recipe = _recipe("prod-backup")
    assert "$(PROD_COMPOSE) exec -T db pg_dump" in recipe  # -T: no TTY (cron)
    assert " -Fc " in recipe
    assert "-U $(DB_USER)" in recipe and "$(DB_NAME)" in recipe
    assert "$(DUMP_CHECK)" in recipe  # the T1.11 check: an invalid dump is never kept
    assert "$(DUMP_DIR)" in recipe


def test_makefile_prod_backup_names_files_cq_with_a_utc_stamp() -> None:
    assert re.search(
        r"^PROD_DUMP_FILE\s*:=\s*cq-\$\(shell date -u \+%Y%m%d-%H%M\)\.dump$",
        MAKEFILE,
        re.MULTILINE,
    )


def test_makefile_prod_backup_publishes_the_file_only_after_the_checks() -> None:
    recipe = _recipe("prod-backup")
    assert ".part" in recipe
    assert recipe.index("$(DUMP_CHECK)") < recipe.index("mv ")
    assert "chmod 700 $(DUMP_DIR)" in recipe  # dumps hold account data
    assert "chmod 600" in recipe


def test_makefile_prod_backup_does_not_need_the_secrets_check() -> None:
    """A missing Gemini key must not stop a backup."""
    assert "prod-env-check" not in _recipe("prod-backup").splitlines()[0]


def test_makefile_prod_restore_refuses_without_a_usable_file() -> None:
    recipe = _recipe("prod-restore")
    assert 'test -n "$(FILE)"' in recipe
    assert 'test -f "$(FILE)"' in recipe
    assert 'test -s "$(FILE)"' in recipe
    assert "Usage: make prod-restore FILE=" in recipe


def test_makefile_prod_restore_asks_for_the_database_name_before_changing_anything() -> None:
    recipe = _recipe("prod-restore")
    assert "read -r" in recipe and '"$$answer" = "$(DB_NAME)"' in recipe
    assert recipe.index('test -s "$(FILE)"') < recipe.index("read -r")
    for later in ("stop app", "DROP DATABASE", "pg_restore -U"):
        assert recipe.index("read -r") < recipe.index(later), later


def test_makefile_prod_restore_takes_a_safety_backup_before_it_drops_anything() -> None:
    recipe = _recipe("prod-restore")
    assert "SKIP_SAFETY" in recipe  # a new or empty database has nothing to dump
    order = [
        recipe.index("$(MAKE) prod-backup"),
        recipe.index("stop app"),
        recipe.index("DROP DATABASE"),
        recipe.index("pg_restore -U"),
    ]
    assert order == sorted(order)


def test_makefile_prod_restore_recreates_the_database_instead_of_cleaning_it() -> None:
    recipe = _recipe("prod-restore")
    assert "-d postgres" in recipe  # a database cannot be dropped from inside itself
    assert "WITH (FORCE)" in recipe and "CREATE DATABASE" in recipe
    assert "--clean" not in recipe  # dropping the vector extension under live tables is risky
    assert "--single-transaction" in recipe and "--no-owner" in recipe


@pytest.mark.parametrize("target", ["prod-backup", "prod-restore"])
def test_makefile_backup_targets_never_delete_volumes(target: str) -> None:
    recipe = _recipe(target)
    assert "down -v" not in recipe and "--volumes" not in recipe and "volume rm" not in recipe


# --- Runbook (T1.14.7) ---------------------------------------------------------------------


def test_runbook_section_8_documents_backup_restore_and_the_token_key() -> None:
    assert "TODO Task 7" not in RUNBOOK
    for needle in (
        "make prod-backup",
        "make prod-restore FILE=",
        "cq_restore_check",
        "crontab",
        "scp",
        "CALENDAR_TOKEN_KEY",
        "password manager",
    ):
        assert needle in RUNBOOK, needle


def test_runbook_crontab_line_is_cron_safe() -> None:
    """Cron has a small PATH, no aliases and treats an unescaped % as a newline."""
    lines = [
        line
        for line in RUNBOOK.splitlines()
        if re.match(r"^\d+ \d+ \* \* \* ", line) and "prod-backup" in line
    ]
    assert len(lines) == 1, lines
    line = lines[0]
    assert "%" not in line
    assert "cd /home/deploy/campusquest &&" in line and "/usr/bin/make prod-backup" in line
    assert "&& find" in line and "-mtime +7" in line  # clean up only after a good backup


def test_runbook_documents_the_security_headers_and_the_413_page() -> None:
    for needle in (
        "Strict-Transport-Security",
        "X-Content-Type-Options",
        "Referrer-Policy",
        "max-age",
        "Tệp quá lớn",
    ):
        assert needle in RUNBOOK, needle


def test_runbook_open_items_5_and_6_are_decided() -> None:
    rows = {m.group(1): m.group(0) for m in re.finditer(r"^\| (\d+) \|.*$", RUNBOOK, re.MULTILINE)}
    assert "Decide whether to trim" not in rows["5"] and "accepted" in rows["5"].lower()
    assert "No security headers" not in rows["6"] and "T1.14.8" in rows["6"]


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
    assert _git_check_ignore("backups/cq-20261205-2000.dump") == 0
    assert _git_check_ignore("backups/backup.log") == 0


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
