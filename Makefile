# CampusQuest Assistant: developer shortcuts (owner M1). Needs GNU make: macOS, Linux, or Git Bash / WSL on Windows.
# Every target has a plain-command equivalent in README.md (docs/planning/04 §2).

COMPOSE ?= docker compose
DB_USER := campusquest
DB_NAME := campusquest
DUMP_DIR := backups
# One timestamp per run (evaluated once), so every line of `backup` uses the same file name.
DUMP_FILE := campusquest_$(shell date +%Y%m%d_%H%M%S).dump
# A real CampusQuest dump has the users table. Checking for it rejects empty, truncated-at-the-start
# and wrong-database dumps before anything is overwritten (T1.11).
DUMP_CHECK := pg_restore -l DUMPPATH | grep -q 'TABLE DATA public users '
# Counts and the migration version only: no emails, no names, no tokens in the output.
VERIFY_SQL := SELECT 'users=' || (SELECT count(*) FROM users) || ', activities=' || (SELECT count(*) FROM activities) || ', llm_cache=' || (SELECT count(*) FROM llm_cache) || ', alembic=' || coalesce((SELECT max(version_num) FROM alembic_version), 'none')

# Production on the VPS (T1.12.5): docker-compose.prod.yml with the secrets of .env.production.
PROD_COMPOSE = $(COMPOSE) -f docker-compose.prod.yml --env-file .env.production
# Production backups (T1.14.7): files cq-*.dump in $(DUMP_DIR), UTC stamps so the names do not depend on
# the server time zone. Same DB names and dump check as the development targets above. PROD_TMP is the
# temporary path INSIDE the db container (a recursive variable, so a PROD_DUMP_FILE given on the
# command line, as `prod-restore` does for its safety backup, reaches it).
PROD_DUMP_FILE := cq-$(shell date -u +%Y%m%d-%H%M).dump
PROD_PRE_RESTORE_FILE := cq-prerestore-$(shell date -u +%Y%m%d-%H%M%S).dump
PROD_TMP = /tmp/$(PROD_DUMP_FILE)

.PHONY: dev up down test lint db-reset demo-seed backup restore prod-env-check prod-up prod-down prod-logs prod-migrate prod-backup prod-restore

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

# Fresh development database: drops the pgdata volume, migrates, activates the official HCMUS
# regulation and seeds the base data (current term, accounts sv1-sv4). The seed asks for the shared
# demo password (hidden prompt) unless DEMO_SEED_PASSWORD is set in your shell. Refuses on the demo
# laptop unless FORCE=1.
db-reset:
	@if grep -q '^APP_ENV=demo' .env 2>/dev/null && [ "$(FORCE)" != "1" ]; then \
		echo "Refusing: .env has APP_ENV=demo. Use 'make db-reset FORCE=1' to wipe the demo database."; exit 1; \
	fi
	$(COMPOSE) down -v
	$(COMPOSE) up -d --wait db
	uv run alembic upgrade head
	uv run python -m scripts.load_regulation data/regulation/hcmus_drl_tt40_2026.yaml --activate --approved-by "M4,M5"
	uv run python -m scripts.seed_demo --base

# Demo laptop (app runs in Docker, no uv needed): base seed inside the app container. Needs `make up` first.
# DEMO_SEED_PASSWORD from your shell is passed in; if it is not set the script asks (hidden prompt).
demo-seed:
	$(COMPOSE) exec -e DEMO_SEED_PASSWORD app python -m scripts.seed_demo --base

# Custom-format dump copied out of the container (no shell redirect: safe on Windows). The dump is
# checked inside the container before it is copied out; a failed check removes the temp file and stops.
# The dump holds personal data of the demo accounts (password hashes, encrypted Google tokens): keep
# backups/ out of git and off shared drives.
backup:
	mkdir -p $(DUMP_DIR)
	$(COMPOSE) exec -T db pg_dump -U $(DB_USER) -Fc -f /tmp/campusquest.dump $(DB_NAME)
	$(COMPOSE) exec -T db sh -c "$(subst DUMPPATH,/tmp/campusquest.dump,$(DUMP_CHECK))" \
		|| { $(COMPOSE) exec -T db rm -f /tmp/campusquest.dump; echo "Backup failed: the dump is not a valid CampusQuest dump."; exit 1; }
	$(COMPOSE) cp db:/tmp/campusquest.dump $(DUMP_DIR)/$(DUMP_FILE)
	$(COMPOSE) exec -T db rm -f /tmp/campusquest.dump
	@test -s $(DUMP_DIR)/$(DUMP_FILE) || (echo "Backup failed: $(DUMP_DIR)/$(DUMP_FILE) is empty." && exit 1)
	@echo "Backup written to $(DUMP_DIR)/. Latest:" && ls -1t $(DUMP_DIR)/*.dump | head -1

# Usage: make restore FILE=backups/campusquest_<date>.dump (stop uvicorn on the host first).
# The file is checked first. The restore runs in ONE transaction (--single-transaction): it either
# completes or leaves the database as it was. Afterwards the row counts and the migration version are
# printed (counts only) so a good restore is visible at a glance.
restore:
	@test -n "$(FILE)" || (echo "Usage: make restore FILE=backups/<file>.dump" && exit 1)
	@test -f "$(FILE)" || (echo "File not found: $(FILE)" && exit 1)
	@test -s "$(FILE)" || (echo "File is empty: $(FILE)" && exit 1)
	$(COMPOSE) up -d --wait db
	$(COMPOSE) cp "$(FILE)" db:/tmp/restore.dump
	$(COMPOSE) exec -T db sh -c "$(subst DUMPPATH,/tmp/restore.dump,$(DUMP_CHECK))" \
		|| { $(COMPOSE) exec -T db rm -f /tmp/restore.dump; echo "Restore refused: $(FILE) is not a valid CampusQuest dump. Nothing was changed."; exit 1; }
	-$(COMPOSE) stop app
	$(COMPOSE) exec -T db pg_restore -U $(DB_USER) -d $(DB_NAME) --clean --if-exists --no-owner --single-transaction /tmp/restore.dump \
		|| { $(COMPOSE) exec -T db rm -f /tmp/restore.dump; echo "Restore failed and was rolled back: the database is as it was before."; exit 1; }
	$(COMPOSE) exec -T db rm -f /tmp/restore.dump
	@echo "Restored from $(FILE). Row counts after the restore:"
	@$(COMPOSE) exec -T db psql -U $(DB_USER) -d $(DB_NAME) -tA -c "$(VERIFY_SQL)"
	@echo "Run 'make up' (or 'make dev') to start the app again."

# Stops a production command early when .env.production is missing or a secret is still empty.
# Prints names only, never values.
prod-env-check:
	@test -f .env.production || { echo "Missing .env.production: copy .env.production.example and fill the secrets (chmod 600)."; exit 1; }
	@keys="SECRET_KEY CALENDAR_TOKEN_KEY POSTGRES_PASSWORD"; \
	if grep -Eq "^EXTRACTION_PROVIDER=[[:space:]]*['\"]?jev['\"]?([[:space:]]*(#.*)?)$$" .env.production; then \
		keys="$$keys TYPESAFE_API_KEY"; \
		if grep -Eiq "^JEV_GEMINI_ASSIST=[[:space:]]*['\"]?(1|true|t|yes|y|on)['\"]?([[:space:]]*(#.*)?)$$" .env.production; then \
			keys="$$keys GEMINI_API_KEY GEMINI_MODEL"; \
		fi; \
	else \
		keys="$$keys GEMINI_API_KEY"; \
		if grep -Eq "^JEV_CANARY_USER_IDS=[[:space:]]*['\"]?\[[[:space:]]*[^][:space:]]" .env.production; then \
			keys="$$keys TYPESAFE_API_KEY"; \
		fi; \
	fi; \
	if grep -Eq "^DRL_TAGGER_PROVIDER=[[:space:]]*['\"]?jev['\"]?([[:space:]]*(#.*)?)$$" .env.production; then \
		keys="$$keys TYPESAFE_API_KEY"; \
	fi; \
	for key in $$keys; do \
		grep -q "^$$key=." .env.production || { echo "$$key is empty in .env.production."; exit 1; }; \
	done

# Build and start db, migrate (runs once), app and caddy. Check afterwards: make prod-logs.
prod-up: prod-env-check
	$(PROD_COMPOSE) up -d --build

# Stops the containers and keeps the volumes (database and certificates). Never add -v here.
prod-down:
	$(PROD_COMPOSE) down

# Follow the logs: make prod-logs, or make prod-logs SERVICE=app
prod-logs:
	$(PROD_COMPOSE) logs --tail=200 -f $(SERVICE)

# Run the migrations on their own (the app never migrates at start).
prod-migrate: prod-env-check
	$(PROD_COMPOSE) run --rm migrate

# Production backup: custom-format dump of the live database, checked inside the container, copied to
# $(DUMP_DIR)/cq-<UTC date>-<time>.dump. The file appears under its final name only after every check
# (it is written as .part first), so a failed run never leaves something that looks like a backup.
# Runs from cron too: no TTY needed (exec -T). The dump holds account data (emails, password hashes,
# encrypted Google tokens): the directory is mode 700 and the file mode 600. Keep backups/ out of git.
prod-backup:
	@mkdir -p $(DUMP_DIR) && chmod 700 $(DUMP_DIR)
	$(PROD_COMPOSE) exec -T db pg_dump -U $(DB_USER) -Fc -f $(PROD_TMP) $(DB_NAME)
	$(PROD_COMPOSE) exec -T db sh -c "$(subst DUMPPATH,$(PROD_TMP),$(DUMP_CHECK))" \
		|| { $(PROD_COMPOSE) exec -T db rm -f $(PROD_TMP); echo "Backup failed: the dump is not a valid CampusQuest dump."; exit 1; }
	$(PROD_COMPOSE) cp db:$(PROD_TMP) $(DUMP_DIR)/$(PROD_DUMP_FILE).part
	$(PROD_COMPOSE) exec -T db rm -f $(PROD_TMP)
	@test -s $(DUMP_DIR)/$(PROD_DUMP_FILE).part \
		|| { rm -f $(DUMP_DIR)/$(PROD_DUMP_FILE).part; echo "Backup failed: $(DUMP_DIR)/$(PROD_DUMP_FILE) is empty."; exit 1; }
	@chmod 600 $(DUMP_DIR)/$(PROD_DUMP_FILE).part && mv $(DUMP_DIR)/$(PROD_DUMP_FILE).part $(DUMP_DIR)/$(PROD_DUMP_FILE)
	@echo "Backup written:" && ls -l $(DUMP_DIR)/$(PROD_DUMP_FILE)

# Production restore: make prod-restore FILE=backups/cq-<date>.dump  (add SKIP_SAFETY=1 on a new or empty
# database, where there is nothing to dump first). It OVERWRITES the live database, so it
#   1. checks the file, then asks you to type the database name (no terminal = no restore);
#   2. checks the dump inside the container;
#   3. takes a safety backup (cq-prerestore-*.dump) of what is there now;
#   4. stops app, drops and recreates the database (not --clean: dropping the vector extension under
#      live tables is risky), restores in ONE transaction, prints counts only.
# Then start the app again with `make prod-up` (it also re-runs the migrations on an older dump).
# If the restore fails after the drop, the database is empty: restore the safety backup the same way.
prod-restore:
	@test -n "$(FILE)" || { echo "Usage: make prod-restore FILE=backups/<file>.dump"; exit 1; }
	@test -f "$(FILE)" || { echo "File not found: $(FILE)"; exit 1; }
	@test -s "$(FILE)" || { echo "File is empty: $(FILE)"; exit 1; }
	@echo "This OVERWRITES the live production database '$(DB_NAME)' with $(FILE)."
	@echo "Order: safety backup, then the app is stopped, the database is recreated and restored. Then: make prod-up"
	@printf "Type the database name (%s) to continue: " "$(DB_NAME)"; read -r answer; [ "$$answer" = "$(DB_NAME)" ] || { echo "Cancelled. Nothing was changed."; exit 1; }
	$(PROD_COMPOSE) cp "$(FILE)" db:/tmp/cq-restore.dump
	$(PROD_COMPOSE) exec -T db sh -c "$(subst DUMPPATH,/tmp/cq-restore.dump,$(DUMP_CHECK))" \
		|| { $(PROD_COMPOSE) exec -T db rm -f /tmp/cq-restore.dump; echo "Restore refused: $(FILE) is not a valid CampusQuest dump. Nothing was changed."; exit 1; }
	@if [ "$(SKIP_SAFETY)" = "1" ]; then echo "SKIP_SAFETY=1: no safety backup."; else \
		$(MAKE) prod-backup PROD_DUMP_FILE=$(PROD_PRE_RESTORE_FILE) \
		|| { $(PROD_COMPOSE) exec -T db rm -f /tmp/cq-restore.dump; echo "Safety backup failed. Nothing was changed. On a new or empty database use SKIP_SAFETY=1."; exit 1; }; fi
	$(PROD_COMPOSE) stop app
	$(PROD_COMPOSE) exec -T db psql -U $(DB_USER) -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS $(DB_NAME) WITH (FORCE)" -c "CREATE DATABASE $(DB_NAME)"
	$(PROD_COMPOSE) exec -T db pg_restore -U $(DB_USER) -d $(DB_NAME) --no-owner --single-transaction /tmp/cq-restore.dump \
		|| { $(PROD_COMPOSE) exec -T db rm -f /tmp/cq-restore.dump; echo "Restore FAILED after the database was recreated: it may be empty. Safety backup (unless SKIP_SAFETY=1): $(DUMP_DIR)/$(PROD_PRE_RESTORE_FILE)"; exit 1; }
	$(PROD_COMPOSE) exec -T db rm -f /tmp/cq-restore.dump
	@echo "Restored from $(FILE). Row counts after the restore:"
	@$(PROD_COMPOSE) exec -T db psql -U $(DB_USER) -d $(DB_NAME) -tA -c "$(VERIFY_SQL)"
	@echo "Run 'make prod-up' to start the app again."
