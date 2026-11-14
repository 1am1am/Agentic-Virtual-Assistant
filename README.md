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

Docker runs only the database during development; the web app runs on your machine. Prerequisites: Git, Docker Desktop (WSL 2 on Windows), [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env            # PowerShell: Copy-Item .env.example .env
docker compose up -d db
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000
```

Then open http://localhost:8000. These commands work once M1 finishes T1.1 (tooling); details in `docs/planning/04_Local_Runtime_and_Demonstration.md` §2.
