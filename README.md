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
uv run python -c "import secrets; print(secrets.token_urlsafe(48))"   # paste the output into SECRET_KEY in .env
docker compose up -d --wait db  # database only; waits until it is healthy
uv run alembic upgrade head     # create / update tables (uv also installs Python 3.12 and the locked dependencies)
uv run python -m scripts.load_regulation data/regulation/TEST_fixture.yaml --activate --approved-by TEST
uv run python -m scripts.seed_demo --base   # current term + accounts sv1-sv4; asks for a shared password (min. 12 characters)
uv run uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000
```

That is 9 commands. Open http://localhost:8000/health (always "localhost", not 127.0.0.1): it must show `"db": "ok"`. Then log in at http://localhost:8000/login with `sv1@campusquest.test` and the password you chose. Optional, once: `uv run pre-commit install` (ruff + secret scan on every commit).

Notes:

- `.env` stays out of Git. `SECRET_KEY` must have **at least 16 characters** (the command above makes 64); without it the app refuses to start and says why. A new value logs everybody out. Never paste keys, passwords or `.env` into AI tools.
- The password of `sv1`–`sv4` is not stored anywhere in the repository: export `DEMO_SEED_PASSWORD` in your shell (PowerShell: `$env:DEMO_SEED_PASSWORD = "..."`) or type it when the script asks. Running the seed again changes nothing.
- The TEST regulation is fake data for development. With `APP_ENV=demo` it can be activated only when `.env` has `ALLOW_TEST_REGULATION=true` (INV-9).
- `DATABASE_URL` must start with `postgresql+psycopg://`. If port 5432 is taken on your machine, set `DB_PORT` **and** the port inside `DATABASE_URL` in `.env`.
- The database port is published on `127.0.0.1` only.
- Pico and htmx are **committed** in `app/web/static/vendor/` (pinned versions and SHA-256 in `app/web/static/vendor/README.md`): nothing to download, no CDN.

### Make shortcuts and their plain commands

`make` works on macOS, Linux, and Git Bash / WSL on Windows. In PowerShell run the plain commands.

| `make` | Plain commands |
|---|---|
| `make dev` | `docker compose up -d --wait db`, `uv sync`, `uv run alembic upgrade head`, then the `uvicorn` command above (no regulation or seed) |
| `make test` | `uv run pytest` |
| `make lint` | `uv run ruff check .` then `uv run ruff format --check .` (fix formatting with `uv run ruff format .`) |
| `make up` | `docker compose up -d --build --wait` (app + database in Docker, demo mode: `APP_ENV=demo` in `.env`) |
| `make down` | `docker compose down` |
| `make db-reset` | `docker compose down -v`, `docker compose up -d --wait db`, `uv run alembic upgrade head`, `uv run python -m scripts.load_regulation data/regulation/TEST_fixture.yaml --activate --approved-by TEST`, `uv run python -m scripts.seed_demo --base` (refuses when `.env` has `APP_ENV=demo`; override with `FORCE=1`) |
| `make demo-seed` | `docker compose exec -e DEMO_SEED_PASSWORD app python -m scripts.seed_demo --base` (demo laptop, app in Docker) |
| `make backup` | `docker compose exec -T db pg_dump -U campusquest -Fc -f /tmp/campusquest.dump campusquest`, then `docker compose cp db:/tmp/campusquest.dump backups/campusquest.dump` (create `backups/` first: PowerShell `New-Item -ItemType Directory -Force backups`) |
| `make restore FILE=backups/x.dump` | `docker compose stop app`, `docker compose cp backups/x.dump db:/tmp/restore.dump`, `docker compose exec -T db pg_restore -U campusquest -d campusquest --clean --if-exists --no-owner /tmp/restore.dump` |

CI (GitHub Actions) runs the same checks: ruff, pytest with a Postgres + pgvector service, and a gitleaks secret scan. Details: `docs/planning/04_Local_Runtime_and_Demonstration.md` §2.

## Demo laptop and backup laptop

The demo runs the app **in Docker** (`APP_ENV=demo`); it needs Git and Docker Desktop, not uv. Full checklist with the output you should see: [`docs/notes/t1-8-demo-laptop.md`](docs/notes/t1-8-demo-laptop.md). Short version:

```bash
git clone https://github.com/1am1am/Agentic-Virtual-Assistant.git && cd Agentic-Virtual-Assistant
git checkout <tag>                       # e.g. ms2, mvp, v1.0 (docs/planning/04 §5)
cp .env.example .env                     # then edit: APP_ENV=demo, SECRET_KEY, CALENDAR_TOKEN_KEY, modes
make up                                  # PowerShell: docker compose up -d --build --wait
docker compose exec app python -m scripts.load_regulation data/regulation/TEST_fixture.yaml --activate --approved-by TEST
make demo-seed                           # PowerShell: docker compose exec -e DEMO_SEED_PASSWORD app python -m scripts.seed_demo --base
```

Replace the TEST file by the official one (`--approved-by "M4,M5"`) once M4 and M5 have signed it, and set `ALLOW_TEST_REGULATION=false`. The backup laptop is set up the same way, then `make restore FILE=backups/<dump>` with the latest dump from the demo laptop (`make backup`).

## How to run evaluations

The AI quality suites (spec §6.8.2) run from the repository root and need no database:

```bash
uv run python scripts/run_eval.py --suite dedup   # also: extraction, drl
```

Reports go to `reports/eval/`. Suites, exit codes, thresholds and the golden dataset:
[`reports/eval/README.md`](reports/eval/README.md) (owner M3).
