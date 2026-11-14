# CampusQuest Assistant — Documentation Index

CampusQuest Assistant is a **localhost** Python web app that helps HCMUS-VNU students discover, evaluate, organize and track activities that contribute to their **ĐRL** (Điểm Rèn Luyện). Gemini reads announcements; when it is unsure, the submitting student confirms; Google Calendar busy times make recommendations schedule-aware. No chatbot, no moderator team, no public hosting. Built by 9 members in 3 weeks, **all coding with AI assistants**.

Documentation version: **v1.3** (2026-11-14). Product Specification v1.2; architecture, contracts, database, module and planning documents v1.3 (module I/O rules adopted). Change history: [`../CHANGELOG.md`](../CHANGELOG.md).

## Read in this order

| # | Document | For |
|---|---|---|
| 0 | [Module_Workflow_Guide.md](Module_Workflow_Guide.md) | Everyone — how the repo is split and how to work module by module (Vietnamese) |
| 1 | [00_Product_Specification.md](00_Product_Specification.md) | Everyone — requirements (IDs like EXT-02), priorities, acceptance, decisions |
| 2 | [01_Architecture_Overview.md](01_Architecture_Overview.md) | Everyone — components, data flows, stack, repo layout |
| 3 | [03_API_and_Integration_Contracts.md](03_API_and_Integration_Contracts.md) | Everyone — **frozen** shared types, service functions, events, gateway, routes |
| 4 | [handoff/Module_IO_Rules.md](handoff/Module_IO_Rules.md) | Everyone + every AI assistant — input/output rules at module boundaries: layering, DTOs, field names, transactions, events, errors, per-module contracts (v1.3, adopted) |
| 5 | [02_Database_Design.md](02_Database_Design.md) | Everyone — tables, ownership, constraints |
| 6 | Your module doc in [modules/](modules/) | Your own work + AI handoff (§12) |
| 7 | [planning/01_Three_Week_Execution_Plan.md](planning/01_Three_Week_Execution_Plan.md) | Your tasks, milestones, dependencies |
| 8 | [planning/02_Team_Responsibilities.md](planning/02_Team_Responsibilities.md) | Roles, RACI, Git workflow, reviews, AI-assistant rules |
| 9 | [planning/03_Integration_and_Testing.md](planning/03_Integration_and_Testing.md) | Test layers, shared data, checkpoints, demo success |
| 10 | [planning/04_Local_Runtime_and_Demonstration.md](planning/04_Local_Runtime_and_Demonstration.md) | Localhost setup, Google Cloud project, backups, demo script, fallbacks |
| 11 | [../AGENTS.md](../AGENTS.md) | AI coding ground rules: single source at the repo root; `CLAUDE.md` imports it |
| 12 | [notes/decisions.md](notes/decisions.md) | Open decisions, assumptions and GitHub setup status |
| — | [archive/](archive/) | Superseded documents, kept for history |

## Module documents

| Module doc | Owner | Main responsibilities |
|---|---|---|
| [M01_Platform_and_LLM_Gateway.md](modules/M01_Platform_and_LLM_Gateway.md) | M1 | Skeleton, auth, Docker, contracts, LLM gateway |
| [M02_AI_Extraction.md](modules/M02_AI_Extraction.md) | M2 | Gemini extraction, validation, uncertain fields |
| [M03_AI_Quality_and_Safety.md](modules/M03_AI_Quality_and_Safety.md) | M3 | Golden dataset, metrics, guardrails, test suites |
| [M04_Regulation_and_Notifications.md](modules/M04_Regulation_and_Notifications.md) | M4 | Official ĐRL regulation data; in-app notifications |
| [M05_DRL_Evaluation_and_Scores.md](modules/M05_DRL_Evaluation_and_Scores.md) | M5 | ĐRL tagger + rule engine, score ledger, dashboard |
| [M06_Activity_Catalog_and_Dedup.md](modules/M06_Activity_Catalog_and_Dedup.md) | M6 | Catalog, duplicates, merge policy, revisions |
| [M07_Recommendation_and_Google_Calendar.md](modules/M07_Recommendation_and_Google_Calendar.md) | M7 | Ranking + explanations; Google Calendar connect, busy import, add-to-calendar |
| [M08_Profile_Schedule_and_Tracker.md](modules/M08_Profile_Schedule_and_Tracker.md) | M8 | Profile, busy time, conflicts, onboarding, tracker, reminders |
| [M09_Ingestion_and_User_Verification.md](modules/M09_Ingestion_and_User_Verification.md) | M9 | Text/URL submission, pipeline, confirmation screen, user reports |
| [Frontend_and_User_Interface.md](modules/Frontend_and_User_Interface.md) | M1 (conventions) | Pages, components, labels, HTMX patterns |

## Key dates

| Day | Milestone |
|---|---|
| D1 | Kickoff; Google Cloud project started; Gemini model ID confirmed |
| D3 | Contracts frozen, schema created, stubs everywhere, regulation document received |
| D5 | Walking skeleton on the demo laptop |
| D7 | **MVP checkpoint** |
| D10 | P0 hardened |
| D13 | **Feature freeze** |
| D15 | Final demo (demo laptop + backup laptop) |

## What changed in v1.3

Documentation moved from `rules/` to `docs/`; `AGENTS.md` is the single source of the AI rules. The module I/O rules (`handoff/Module_IO_Rules.md`) are adopted and merged into doc 01/02/03, the module docs and planning: layered dependencies, `UserContextChanged` event, one score-sync call `sync_participation_scores`, notification dedupe keys built by M4, `list_reported_activity_ids`, typed payloads and new enums. Planning adds a calendar (D1 assumed Mon 16/11/2026), Conventional Commits and a Windows-friendly setup without `make`. Details: `../CHANGELOG.md`.

## What changed from v1.0

Localhost instead of hosting; Google Calendar (busy-time import + add-to-calendar) added, map/distance deferred to P2; moderator review replaced by user confirmation and user reports; chatbot removed; email moved to P2; product AI features are owned by modules while every member codes with AI assistants. Module files renamed: M04 → `M04_Regulation_and_Notifications.md`, M07 → `M07_Recommendation_and_Google_Calendar.md`, M09 → `M09_Ingestion_and_User_Verification.md`; planning 04 → `04_Local_Runtime_and_Demonstration.md`.
