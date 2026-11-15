# Changelog

Contract and documentation versions (`docs/03_API_and_Integration_Contracts.md` §10). Newest first.

## Unreleased — 2026-11-15 (T1.1 Foundation; contracts stay `1.3.0`)

Tooling and runtime
- `pyproject.toml` + `uv.lock` (full stack of `docs/01` §6; only M1 edits them), ruff, pytest and coverage config, `.python-version`.
- `Makefile` (`dev`, `up`, `down`, `test`, `lint`, `db-reset`, `backup`, `restore`), `Dockerfile`, `docker-compose.yml` (database on `127.0.0.1:${DB_PORT:-5432}`, app on `127.0.0.1:8000`), `.dockerignore`.
- CI (`Lint`, `Tests` with Postgres + pgvector, `Secret scan`), pre-commit (ruff, gitleaks), `.gitleaks.toml`, `.gitleaksignore`.
- Minimal `app/config.py`, `app/db.py`, `app/main.py` (`GET /health`), `alembic.ini` and `alembic/env.py`; unit tests in `tests/unit/core/`.
- `.env.example`: `DATABASE_URL` uses `postgresql+psycopg://`; new `DB_PORT`.

Documentation
- Database port wording fixed (`docs/01` §3, `planning/03` §8, `planning/04` §2); technology and configuration tables updated; setup notes in `Module_Workflow_Guide.md` §8; decisions logged in `docs/notes/decisions.md`; PR template asks about dependency changes.

## 1.3.0 — 2026-11-14

Documentation
- Moved the documentation from `rules/` to `docs/`; superseded proposals are in `docs/archive/`.
- `AGENTS.md` is the single source of the AI coding rules; `CLAUDE.md` imports it; `.github/copilot-instructions.md` and `.cursor/rules/` point to it.
- Adopted the module I/O rules (`docs/handoff/Module_IO_Rules.md`) and merged them into doc 01/02/03, the module docs, the Frontend doc and planning.
- `docs/Module_Workflow_Guide.md`: per-module "what the AI must read" table, Windows setup, Git rules.
- Planning: calendar for D1–D15 (D1 assumed Mon 16/11/2026), Conventional Commits, labels, issue templates, Windows-friendly setup without `make`, contract test layer.
- New `docs/notes/decisions.md` for open decisions.

Contracts (`CONTRACTS_VERSION = "1.3.0"`)
- New enums: `ExtractionStatus`, `LLMPurpose`, `LLMCallStatus`, `FeedbackStatus`, `RegulationStatus`, `TermScope`, `BusySlotKind`, `BusySlotSource`, `EvidenceKind`, `IntervalKind`, `ScoreStage`, `UncertaintyCode`, `WarningCode`.
- New DTOs: `CurrentUser`, `ConflictSource`, `PointRange`, `Suggestion`, `FetchResult`, `DedupFeatures`, `ParticipationSnapshot`, `RankComponents`, `ActivityCardExtras`, `StatusHistoryEntry`, `NotificationPayload`.
- Field references use `ActivityField` everywhere; `FieldWarning.message` → `message_vi`; `Interval.kind`; typed payloads replace `dict`, `Any` and tuples.
- `drl.sync_participation_scores(snapshot)` replaces `on_participation_attended`, `on_participation_unattended` and `record_official_result`; new job `sweep_unevaluated`.
- `notify` takes a typed `payload`; the notifications service builds `dedupe_key`.
- New functions: `extraction.current_prompt_version`, `catalog.link_source`, `catalog.find_by_canonical_url`, `catalog.dedup_features`, `verification.list_reported_activity_ids`, `profile.resolve_term`, `core.urls.canonicalize_url` / `activity_url` / `safe_next`, `core.stubs.load_fixture`.
- Event `UserContextChanged` replaces `CalendarSynced` and the public `invalidate_user_cache`; catalog events carry `actor_user_id`; `ActivityChanged` carries `changes`.
- New error code `INVALID_STATE`; exception class per code.

Database
- `raw_announcements.extraction_prompt_version`, `score_entries.stage`, `overall_basis` in the view `activity_drl_filter`.

## 1.2.0 — 2026-11-13

- Localhost instead of hosting; Google Calendar (busy-time import + add-to-calendar); user verification instead of moderators; chatbot removed (`docs/README.md`).
