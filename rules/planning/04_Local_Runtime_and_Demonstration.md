# Planning 04 — Local Runtime and Demonstration

| Item | Value |
|---|---|
| Project | CampusQuest Assistant (localhost web app for HCMUS ĐRL activities) |
| Owner | M1 (runtime), M4 (demonstration), M7 (Google Cloud project) |
| Version | v1.2 (2026-11-13) — replaces the v1.0 "Deployment" plan; there is **no public hosting** (D-05) |
| Related | `01_Architecture_Overview.md` §10, `03_Integration_and_Testing.md` §9 |

> **Summary.** The app runs on a laptop with Docker Compose (app + PostgreSQL/pgvector), opened at `http://localhost:8000`. Every member runs the same setup for development. One **demo laptop** is used for milestone reviews and the final demo; a **backup laptop** holds the same commit and a fresh database dump. Gemini and Google Calendar need internet; both have offline fallbacks (`replay` cache, fake calendar) for emergencies.

---

## 1. Environments

| Environment | Purpose | Database | Gemini | Google Calendar | URL |
|---|---|---|---|---|---|
| Developer laptops | Development | Compose Postgres | `fake` by default; `real` with own dev key | `fake` by default; `real` with the shared OAuth client | `http://localhost:8000` |
| CI (GitHub Actions) | Tests | Postgres service | `fake` | `fake` | — |
| Demo laptop (`APP_ENV=demo`) | Milestones, final demo | Compose Postgres (named volume) | `real` (switch to `replay` in emergencies) | `real` | `http://localhost:8000` |
| Backup laptop | Fallback | Restored from the latest dump | `real`/`replay` | `real`/`fake` | `http://localhost:8000` |

## 2. Setup (≤ 10 commands, in README)

```bash
git clone <repo> && cd campusquest
cp .env.example .env            # then fill secrets from the password manager
make up                         # docker compose up -d --build (app + db), runs migrations
make db-reset                   # optional: fresh DB + TEST regulation + base seed
open http://localhost:8000      # always "localhost", not 127.0.0.1
```

Development with auto-reload: `make dev` (DB in Docker, `uvicorn --reload` on the host). Tests: `make test`.

`docker-compose.yml` essentials: `app` port `127.0.0.1:8000:8000`; `db` image `pgvector/pgvector:pg16`, no published port (or `127.0.0.1:5432` only), named volume `pgdata`; app command `alembic upgrade head && uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000 --workers 1`. Inside the container the app listens on all interfaces, but Docker publishes it only on the laptop's loopback address.

## 3. Configuration (`.env`)

| Variable | Developer | Demo laptop |
|---|---|---|
| `APP_ENV` | `development` | `demo` |
| `DATABASE_URL` | compose default | compose default |
| `SECRET_KEY` | any random | random 64 bytes |
| `COOKIE_SECURE` | `false` | `false` (plain http on localhost) |
| `GEMINI_API_KEY` / `GEMINI_MODEL` / `GEMINI_EMBED_MODEL` | personal dev key / confirmed IDs (D-01, D-17) | demo key / same IDs |
| `LLM_MODE` | `fake` | `real` (`replay` in emergencies) |
| `LLM_MAX_CALLS_PER_MINUTE` | low | below quota |
| `GOOGLE_OAUTH_CLIENT_ID` / `_SECRET` | shared testing-mode client | same |
| `GOOGLE_OAUTH_REDIRECT_URI` | `http://localhost:8000/calendar/oauth/callback` | same |
| `GOOGLE_CALENDAR_MODE` | `fake` | `real` |
| `CALENDAR_TOKEN_KEY` | own Fernet key | demo key (changing it invalidates stored tokens → reconnect) |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | same |
| `ALLOW_TEST_REGULATION` | `true` | `false` once the official regulation is active |
| `SHOW_LLM_LOG_PAGE` | `true` | `true` (for the privacy segment) |
| `FEATURE_*` | as needed | P1 flags only after acceptance |

## 4. Google Cloud project (M7, Day 1–2)

1. Create one project for the team; enable the Google Calendar API.
2. OAuth consent screen: External, **testing mode**, app name "CampusQuest (course project)", minimal scopes (doc 03 §7, verified by the smoke script).
3. Add every member's and every demo account's Google address as **test users** (unverified-app warning is expected; click "Continue").
4. Create a **Web application** OAuth client; authorized redirect URI `http://localhost:8000/calendar/oauth/callback`.
5. Store client ID/secret in the password manager; never in Git or AI tools.
6. Remember: refresh tokens in testing mode expire after about 7 days → **reconnect demo accounts on D14 evening or D15 morning**.

## 5. Data operations

| Step | Command | Owner | When |
|---|---|---|---|
| Load regulation | `python scripts/load_regulation.py data/regulation/hcmus_drl_<ver>.yaml --activate --approved-by "M4,M5"` | M4 | D6 |
| Base seed (term, accounts `sv1`–`sv4`) | `python scripts/seed_demo.py --base` | M1 | D5 |
| Demo activities (real public announcements) | `python scripts/seed_demo.py --activities` | M3 + M4 | D12–D13 |
| Warm replay cache | `python scripts/warm_replay_cache.py data/demo/inputs/*.txt` | M4 | D13–D14 |
| Backup | `make backup` → `backups/campusquest_<date>.dump` (git-ignored) | M1 | Daily from D5 on the demo laptop |
| Restore | `make restore FILE=backups/<file>` | M1 | Tested on the backup laptop D11; final D14 |
| Account deletion | `python scripts/delete_user.py <email>` | M1 | On request |

Release: `git pull` on the demo laptop after each milestone; tag `ms2`, `mvp`, `v1.0`; the demo runs the tagged commit.

## 6. Demonstration plan

**Format assumption:** live demo (~15–20 min) + Q&A, then the report (confirm with the rubric, D-16).

**Accounts:** `sv1` (main persona, onboarded, Google-connected test account), `sv2` (submitter of seeded activities), `sv3` and `sv4` (reporters). Use separate browser profiles so sessions don't mix. Passwords in the password manager.

**Storyline (owner M4):**

| # | Segment | Presenter | Shows | Time |
|---|---|---|---|---|
| 1 | Problem & goal | M4 | Scattered announcements, ĐRL categories and caps | 1.5 min |
| 2 | Architecture & privacy | M1 | "LLM reads public text, Python decides"; localhost; `/dev/llm-logs` | 1.5 min |
| 3 | Onboarding + Google Calendar | M8 + M7 | Profile, scores, target; connect Google; imported busy blocks; one manual slot | 2.5 min |
| 4 | Submit announcements | M9 + M2 | Live text (real Gemini), URL, Facebook fallback | 2.5 min |
| 5 | User verification | M9 + M6 | Uncertain announcement → confirmation screen → "Người dùng xác nhận"; second source → same/different | 2 min |
| 6 | ĐRL evaluation | M4 + M5 | Explicit vs estimated vs unknown with citations | 1.5 min |
| 7 | Recommendations | M7 | Reasons, full category (S5), conflict with "Lịch Google" (S9), partial (S3) | 2 min |
| 8 | Track + calendar + reports | M8 + M9 | Plan → "Thêm vào Google Calendar"; `sv3`/`sv4` report → `sv2` accepts → `sv1` notified; attend → confirm → dashboard | 2.5 min |
| 9 | AI quality & how we built it | M3 | Metrics vs thresholds, injection test, limitations; how 9 members used AI assistants safely | 2 min |

**Prepared inputs** (`data/demo/inputs/`): 3 real announcement texts (one deliberately missing year/time), 1 tested URL + 1 spare, 1 Facebook URL, 1 duplicate text, 1 injection example. All pre-run once to warm the replay cache.

## 7. Contingency

| Failure | Fallback |
|---|---|
| Gemini slow/unavailable/quota | `LLM_MODE=replay` + restart (< 1 min); prepared inputs work from cache; say so honestly |
| Google OAuth/token problem | Reconnect (have the test account's password ready, typed by its owner); else `GOOGLE_CALENDAR_MODE=fake` + restart, and say so |
| Demo laptop failure | Backup laptop: same tag, latest dump restored, same accounts |
| Venue network down | Phone hotspot; then replay + fake calendar; recorded backup video |
| Bug in a segment | Skip; show the recorded clip for that segment |
| Live URL changed | Spare URL |
| Laptop clock/timezone wrong | Check `Asia/Ho_Chi_Minh` time on D14; reminders and conflicts depend on it |

## 8. Final checklist (D14)

- [ ] Demo laptop runs tag `v1.0`; backup laptop restored from the same-day dump and tested.
- [ ] Official regulation active; no test banner.
- [ ] P1 flags on only for accepted features.
- [ ] Accounts `sv1`–`sv4` work; Google accounts reconnected (token age < 7 days at demo time); notifications cleared; `seed_demo.py --reset-demo` tested.
- [ ] Replay cache warmed; replay and fake-calendar switches tested.
- [ ] Backup video recorded (M4).
- [ ] Final eval report and course report submitted (M3, M2).
- [ ] Each member rehearsed their segment twice.
