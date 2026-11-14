# Decisions and open items

| Item | Value |
|---|---|
| Owner | M1 (Tech Lead); updated in stand-up |
| Last update | 2026-11-14 |

Spec decisions are in `docs/00_Product_Specification.md` §6.9.3. This file tracks what is still **open** or **assumed**, and the GitHub setup status.

## Open decisions

| ID | Question | Owner | Needed by | Status |
|---|---|---|---|---|
| D-01 | Gemini model ID, embedding model ID, quota and data terms | M1 | D1 | Open |
| D-02 | Does the course accept a non-conversational assistant (no chatbot) and a localhost demo? | Team | D3 | Open |
| D-08 | Official HCMUS ĐRL regulation document received | M4 | D3 | Open |
| D-14 | ĐRL period: semester or school year (from the regulation) | M4 | D3 | Open |
| D-16 | Course rubric and deliverables shared | Team | Week 1 | Open |
| — | Kickoff date: D1 assumed **Mon 16/11/2026** (`docs/planning/01` §1.1) | M1 | D1 | Assumed; confirm |
| — | Name mapping M1–M9 (`docs/planning/02` §1) and GitHub handles in `.github/CODEOWNERS` | Team | D1 | Open |

## Decided

| Date | Decision |
|---|---|
| 2026-11-14 | Module I/O rules v1.3 adopted (`docs/handoff/Module_IO_Rules.md`); contracts `1.3.0` |
| 2026-11-14 | Documentation lives in `docs/`; `AGENTS.md` is the single source of the AI rules |
| 2026-11-14 | Docker runs only the database in development; the app runs on the host (ADR-17) |
| 2026-11-14 | Conventional Commits `type(scope): Tx.y summary` |

## GitHub setup (repository `1am1am/Agentic-Virtual-Assistant`)

Done in the repository files: PR template, issue templates (Task, Contract change), CODEOWNERS skeleton, `.gitattributes`.

To do in the GitHub web UI by a repository admin:

| Step | Where | Setting |
|---|---|---|
| 1 | Settings → Branches → Add branch protection rule (or Rules → Rulesets) for `main` | Require a pull request before merging, 1 approval; block force pushes; block deletion. Add "Require status checks" once CI exists (M1, T1.1). Turn on "Require review from Code Owners" once CODEOWNERS has real handles |
| 2 | Issues → Labels | Create `P0-blocker`, `bug`, `contract-change`, `regulation`, `oauth`, `task`, and `module:core`, `module:llm`, `module:contracts`, `module:extraction`, `module:quality`, `module:regulation`, `module:notifications`, `module:drl`, `module:catalog`, `module:calendar`, `module:recommendation`, `module:profile`, `module:tracker`, `module:ingestion`, `module:verification`, `module:web` |
| 3 | Projects → New project (Board) | Columns Backlog, Ready, In progress, Review, Done, Blocked; one issue per task T1.1…T9.9 |
| 4 | Settings → General → Pull Requests | Allow squash merging only; automatically delete head branches |

Note: on GitHub Free, branch protection for **private** repositories is not available; if the repository is private, use a public repository, GitHub Team/Pro, or agree to follow the rule manually.
