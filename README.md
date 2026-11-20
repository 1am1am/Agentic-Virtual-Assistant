# CampusQuest Assistant

Localhost web app that helps HCMUS-VNU students discover, evaluate, organize and track activities that give ĐRL (Điểm Rèn Luyện).

| Start here | |
|---|---|
| How the team works, module by module | [`docs/Module_Workflow_Guide.md`](docs/Module_Workflow_Guide.md) |
| AI assistant rules (single source) | [`AGENTS.md`](AGENTS.md) |
| All documentation (spec, architecture, contracts, database, modules, planning) | [`docs/README.md`](docs/README.md) |
| Open decisions and setup status | [`docs/notes/decisions.md`](docs/notes/decisions.md) |
| Changes | [`CHANGELOG.md`](CHANGELOG.md) |

## Run locally (Windows, macOS, Linux)

Docker runs only the database during development; the web app runs on your machine with auto-reload (ADR-17). Prerequisites: Git, Docker Desktop (WSL 2 on Windows), [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/1am1am/Agentic-Virtual-Assistant.git
cd Agentic-Virtual-Assistant
cp .env.example .env            # PowerShell: Copy-Item .env.example .env
docker compose up -d --wait db  # database only; waits until it is healthy
uv sync                         # Python 3.12 + locked dependencies
uv run alembic upgrade head     # create / update tables
uv run uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000
```

Open http://localhost:8000/health (always "localhost", not 127.0.0.1): it must show `"db": "ok"`. Optional, once: `uv run pre-commit install` (ruff + secret scan on every commit).

Notes:

- `.env` stays out of Git. Put a random value in `SECRET_KEY`: `uv run python -c "import secrets; print(secrets.token_urlsafe(48))"`. Never paste keys into AI tools.
- `DATABASE_URL` must start with `postgresql+psycopg://`. If port 5432 is taken on your machine, set `DB_PORT` **and** the port inside `DATABASE_URL` in `.env`.
- The database port is published on `127.0.0.1` only.

### Make shortcuts and their plain commands

`make` works on macOS, Linux, and Git Bash / WSL on Windows. In PowerShell run the plain commands.

| `make` | Plain commands |
|---|---|
| `make dev` | the five commands after `cp` above |
| `make test` | `uv run pytest` |
| `make lint` | `uv run ruff check .` then `uv run ruff format --check .` (fix formatting with `uv run ruff format .`) |
| `make up` | `docker compose up -d --build --wait` (app + database in Docker, demo mode: `APP_ENV=demo` in `.env`) |
| `make down` | `docker compose down` |
| `make db-reset` | `docker compose down -v`, `docker compose up -d --wait db`, `uv run alembic upgrade head` (refuses when `.env` has `APP_ENV=demo`; override with `FORCE=1`) |
| `make backup` | `docker compose exec -T db pg_dump -U campusquest -Fc -f /tmp/campusquest.dump campusquest`, then `docker compose cp db:/tmp/campusquest.dump backups/campusquest.dump` (create `backups/` first: PowerShell `New-Item -ItemType Directory -Force backups`) |
| `make restore FILE=backups/x.dump` | `docker compose stop app`, `docker compose cp backups/x.dump db:/tmp/restore.dump`, `docker compose exec -T db pg_restore -U campusquest -d campusquest --clean --if-exists --no-owner /tmp/restore.dump` |

CI (GitHub Actions) runs the same checks: ruff, pytest with a Postgres + pgvector service, and a gitleaks secret scan. Details: `docs/planning/04_Local_Runtime_and_Demonstration.md` §2.

## How to run evaluations

The AI quality suites (spec §6.8.2) run from the repository root and need no database:

```bash
uv run python scripts/run_eval.py --suite dedup   # also: extraction, drl
```

Reports go to `reports/eval/`. Suites, exit codes, thresholds and the golden dataset:
[`reports/eval/README.md`](reports/eval/README.md) (owner M3).
