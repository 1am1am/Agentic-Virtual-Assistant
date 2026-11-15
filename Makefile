# CampusQuest Assistant: developer shortcuts (owner M1). Needs GNU make: macOS, Linux, or Git Bash / WSL on Windows.
# Every target has a plain-command equivalent in README.md (docs/planning/04 §2).

COMPOSE ?= docker compose
DB_USER := campusquest
DB_NAME := campusquest
DUMP_DIR := backups

.PHONY: dev up down test lint db-reset backup restore

# Database in Docker, app on the host with auto-reload (ADR-17).
dev:
	$(COMPOSE) up -d --wait db
	uv sync
	uv run alembic upgrade head
	uv run uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000

# App + database in Docker (demo laptop). Needs .env with APP_ENV=demo there.
up:
	$(COMPOSE) up -d --build --wait

down:
	$(COMPOSE) down

test:
	uv run pytest

# Same checks as CI.
lint:
	uv run ruff check .
	uv run ruff format --check .

# Fresh database: drops the pgdata volume. Refuses on the demo laptop unless FORCE=1.
db-reset:
	@if grep -q '^APP_ENV=demo' .env 2>/dev/null && [ "$(FORCE)" != "1" ]; then \
		echo "Refusing: .env has APP_ENV=demo. Use 'make db-reset FORCE=1' to wipe the demo database."; exit 1; \
	fi
	$(COMPOSE) down -v
	$(COMPOSE) up -d --wait db
	uv run alembic upgrade head
	@# T1.3/T1.8: enable these once the tables and scripts exist.
	@# uv run python scripts/load_regulation.py data/regulation/TEST_fixture.yaml --activate --approved-by "TEST"
	@# uv run python scripts/seed_demo.py --base

# Custom-format dump copied out of the container (no shell redirect: safe on Windows).
backup:
	mkdir -p $(DUMP_DIR)
	$(COMPOSE) exec -T db pg_dump -U $(DB_USER) -Fc -f /tmp/campusquest.dump $(DB_NAME)
	$(COMPOSE) cp db:/tmp/campusquest.dump $(DUMP_DIR)/campusquest_$(shell date +%Y%m%d_%H%M%S).dump
	$(COMPOSE) exec -T db rm -f /tmp/campusquest.dump
	@echo "Backup written to $(DUMP_DIR)/. Latest:" && ls -1t $(DUMP_DIR)/*.dump | head -1

# Usage: make restore FILE=backups/campusquest_<date>.dump (stop uvicorn on the host first).
restore:
	@test -n "$(FILE)" || (echo "Usage: make restore FILE=backups/<file>.dump" && exit 1)
	@test -f "$(FILE)" || (echo "File not found: $(FILE)" && exit 1)
	$(COMPOSE) up -d --wait db
	-$(COMPOSE) stop app
	$(COMPOSE) cp "$(FILE)" db:/tmp/restore.dump
	$(COMPOSE) exec -T db pg_restore -U $(DB_USER) -d $(DB_NAME) --clean --if-exists --no-owner /tmp/restore.dump
	$(COMPOSE) exec -T db rm -f /tmp/restore.dump
	@echo "Restored from $(FILE). Run 'make up' (or 'make dev') to start the app again."
