# CampusQuest production runbook (one VPS)

| Item | Value |
|---|---|
| Owner | M1 (Tech Lead) |
| Task | T1.14.6 (first deploy and runbook; renamed from T1.12.6 in the plan `2026-12-03-vps-production.md`) |
| Status | First deploy done on 2026-12-05. Sections marked `TODO Task 7` and `TODO Task 9` are placeholders |
| Server | Ubuntu VPS, user `deploy`, repository in `/home/deploy/campusquest` |
| Public URL | `https://campusquest.online` (Caddy gets and renews the certificate itself) |
| Rule | Secrets live **only** in `/home/deploy/campusquest/.env.production` (chmod 600, git-ignored). Never paste a value into a chat, a ticket or this file. If one leaks, rotate it |

## 0. Conventions

All production commands need the env file, because `docker-compose.prod.yml` has `${DOMAIN:?...}`. Without `--env-file .env.production` every compose command fails. Use the alias below (lasts one SSH session; put it in `~/.bashrc` to keep it):

```bash
cd ~/campusquest
alias dcp='docker compose -f docker-compose.prod.yml --env-file .env.production'
```

- Services: `db` (pgvector pg16, volume `pgdata`), `migrate` (one-off `alembic upgrade head`), `app` (uvicorn, one worker, port 8000 inside the network only), `caddy` (ports 80 and 443, the only published ports).
- Use `dcp ps -a`, not `dcp ps`: `migrate` exits after its run and `ps` hides exited containers.
- The app image has no `uv` and no `make`. Scripts run as `dcp exec app python -m scripts.<name>`.

## 1. Environment variables (names only)

Source: `.env.production.example`. One `KEY=value` per line, no spaces, no inline comments.

### 1.1 Set in `.env.production`

| Name | Needed | Notes |
|---|---|---|
| `DOMAIN` | yes | Public host name, no scheme. Set it **before** any compose command (placeholder in the template is `campusquest.example.com`). `make prod-env-check` does not check it |
| `APP_ENV` | yes | `production`. Turns on the settings guard in `app/config.py` |
| `POSTGRES_PASSWORD` | yes | Letters and digits only (it sits inside `DATABASE_URL`). `openssl rand -hex 24` |
| `SECRET_KEY` | yes | At least 16 characters. `openssl rand -hex 32`. A new value logs everybody out |
| `CALENDAR_TOKEN_KEY` | yes | Fernet key for Google refresh tokens. Generate once with the app image (section 2). A new key makes every stored token unreadable; keep it identical across restarts and backups |
| `COOKIE_SECURE` | yes | `true` (the guard also forces it) |
| `LLM_MODE` | yes | Must be `real` in production (guard) |
| `LLM_MAX_CALLS_PER_MINUTE` | yes | Gateway token bucket, template value `10` |
| `GEMINI_API_KEY` | yes | Type it yourself in `nano` |
| `GEMINI_MODEL`, `GEMINI_EMBED_MODEL` | yes | Model IDs the team confirmed (D-01). While empty, `/health` shows `llm: misconfigured` and calls fail. The guard does not check them |
| `GOOGLE_CALENDAR_MODE` | yes | Must be `real` in production (guard) |
| `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | for calendar | Empty means the calendar answers `CALENDAR_NOT_CONFIGURED`. The guard does not check them |
| `ALLOW_TEST_REGULATION` | yes | `false` (INV-9) |
| `SHOW_LLM_LOG_PAGE` | yes | `false` (the guard also forces it; Caddy blocks `/dev/*` anyway) |
| `FEATURE_GOOGLE_CALENDAR` | yes | `true` |
| `FEATURE_POSTER`, `FEATURE_TIMETABLE_PARSE`, `FEATURE_EVIDENCE_UPLOAD`, `FEATURE_LLM_CHANGE_SUMMARY`, `FEATURE_REGULATION_PASSAGES`, `FEATURE_INTEREST_EMBEDDING` | yes | `false` (P1 flags) |

### 1.2 Not in the template, but needed for registration (T1.15)

In production, `/register` sends a code by email. With `AUTH_SMTP_HOST` empty it answers **503**. Add these lines yourself (follow-up: add them to `.env.production.example`):

| Name | Value / note |
|---|---|
| `AUTH_SMTP_HOST` | `smtp.resend.com` (current provider) |
| `AUTH_SMTP_PORT` | `587` |
| `AUTH_SMTP_MODE` | `starttls` (`tls`, `plain` also exist; `plain` is refused outside localhost) |
| `AUTH_SMTP_USERNAME` | `resend` (a fixed string for Resend). Set username and password **both or neither** |
| `AUTH_SMTP_PASSWORD` | the Resend API key (starts with `re_`). Secret |
| `AUTH_MAIL_FROM` | an address on the verified domain, for example `no-reply@campusquest.online`. Use a plain address |

### 1.3 Derived by the compose file (setting them in `.env.production` has no effect)

| Name | Built from |
|---|---|
| `DATABASE_URL` | `postgresql+psycopg://campusquest:${POSTGRES_PASSWORD}@db:5432/campusquest` |
| `PUBLIC_BASE_URL` | `https://${DOMAIN}` |
| `GOOGLE_OAUTH_REDIRECT_URI` | `https://${DOMAIN}/calendar/oauth/callback` |

### 1.4 Checks the app does at start (APP_ENV=production)

`SECRET_KEY` length, valid Fernet `CALENDAR_TOKEN_KEY`, https public `PUBLIC_BASE_URL`, `LLM_MODE=real`, `GOOGLE_CALENDAR_MODE=real`. One error lists all problems and names variables, never values. `make prod-env-check` only checks that `SECRET_KEY`, `CALENDAR_TOKEN_KEY`, `GEMINI_API_KEY` and `POSTGRES_PASSWORD` are non-empty.

## 2. First deploy (order that worked on 2026-12-05)

The image must exist before the Fernet key can be generated with it, but `make prod-up` refuses empty secrets. So build first.

```bash
# 1. Code
git clone https://github.com/1am1am/Agentic-Virtual-Assistant ~/campusquest && cd ~/campusquest
git checkout main && git pull --ff-only

# 2. Env file with the real domain (no secrets yet)
cp .env.production.example .env.production && chmod 600 .env.production
sed -i 's|^DOMAIN=.*|DOMAIN=campusquest.online|' .env.production
alias dcp='docker compose -f docker-compose.prod.yml --env-file .env.production'

# 3. Build the image
dcp build app

# 4. Generate secrets straight into the file (nothing is printed). Run ONCE: a second run replaces them.
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(openssl rand -hex 32)|" .env.production
sed -i "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(openssl rand -hex 24)|" .env.production
sed -i "s|^CALENDAR_TOKEN_KEY=.*|CALENDAR_TOKEN_KEY=$(docker run --rm campusquest-app:prod python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')|" .env.production

# 5. Type the rest yourself: GEMINI_*, GOOGLE_OAUTH_*, AUTH_SMTP_*, AUTH_MAIL_FROM
nano .env.production

# 6. Show names and lengths only (never values)
awk '/^[A-Z_]+=/ {n=index($0,"="); print substr($0,1,n-1), "length=" length(substr($0,n+1))}' .env.production

# 7. Start
make prod-up
dcp ps -a
```

Expected after step 7: `db` Up (healthy), `migrate` Exited (0), `app` Up (healthy), `caddy` Up. The first start takes up to about 80 seconds because `caddy` waits for a healthy `app`.

### 2.1 Load the official regulation (once, after the first start)

```bash
dcp exec app ls data/regulation
dcp exec app python -m scripts.load_regulation data/regulation/hcmus_drl_tt40_2026.yaml --activate --approved-by "M4,M5"
```

- `--approved-by "M4,M5"` records those two people as approvers. Run it only after they signed off the official file.
- Never run `scripts.seed_demo` here: it refuses in production.
- The login-page footer shows no regulation version. To confirm: `dcp exec db psql -U campusquest -d campusquest -c "select id, status from regulation_versions;"` (expect one `active` row).
- Known gap: `regulation_loader.py` blocks the TEST regulation only for `APP_ENV=demo` (see section 9).

## 3. Update to the latest `main`

Production does not update itself. It runs whatever was last built on the server.

```bash
cd ~/campusquest
git fetch --tags
git rev-list --count HEAD..origin/main      # 0 = already current
git pull --ff-only
git log -1 --oneline
make prod-up                                # rebuilds, re-runs migrate, recreates changed services
dcp ps -a
curl -s https://campusquest.online/health; echo
```

- Deploy only after CI is green. For demo week, deploy tags, not `main`.
- `make prod-up` always runs `migrate` first. If a migration fails, `app` does not start (it waits for `migrate` to exit 0). Read `dcp logs --no-color migrate`.
- After editing `.env.production`, run `dcp up -d --force-recreate app`. A plain `restart` may not re-read `env_file` (verify against the Compose docs).

## 4. Rollback to a git tag

```bash
cd ~/campusquest
git fetch --tags
git checkout <tag>          # detached HEAD is expected
make prod-up
curl -s https://campusquest.online/health; echo
# back to the newest code later:
git checkout main && git pull --ff-only
```

**Migrations only go forward.** Checking out an older tag does not undo database changes. Alembic compares the database revision with the revisions in the checked-out files. If the database is **newer** than the tag, `alembic upgrade head` is expected to fail (revision not found), and then `app` will not start. This is not confirmed yet: test it in the Task 9 rollback drill. Safe options:

- Roll back only to a tag whose migrations already include the database revision, or
- restore a dump taken **before** the upgrade (see section 8, Task 7), then deploy the old tag.

## 5. Logs, restart, stop

```bash
dcp ps -a                                          # state of every container, including migrate
make prod-logs                                     # follow all services
make prod-logs SERVICE=app                         # follow one service
dcp logs --no-color --tail=100 app                 # last lines, no colors
dcp restart app                                    # restart only (does not re-read env_file)
dcp up -d --force-recreate app                     # apply .env.production changes
make prod-migrate                                  # run migrations on their own
make prod-down                                     # stop; keeps the database and certificate volumes
```

- **Never** run `docker compose ... down -v` here: it deletes the database and the certificates.
- Logs carry a request ID on every line and redact secrets. Do not paste logs with client IP addresses into public places.
- `make` and `git` are installed on the server. The app image has neither.

## 6. Exposure checks (run after every deploy)

From any machine:

```bash
curl -s -o /dev/null -w "/ -> %{http_code}\n" https://campusquest.online/
for p in docs internal/x dev/llm-logs; do curl -s -o /dev/null -w "/$p -> %{http_code}\n" https://campusquest.online/$p; done
curl -s https://campusquest.online/health; echo
curl -s -o /dev/null -w "http -> %{http_code} %{redirect_url}\n" http://campusquest.online/
curl -s -o /dev/null -D - https://campusquest.online/login | grep -iE '^(HTTP|set-cookie)' | sed 's/cq_session=[^;]*/cq_session=<hidden>/'
```

Expected:

| Check | Result |
|---|---|
| `/` | 200 (public landing page, intentional since T1.15) |
| `/docs`, `/internal/x`, `/dev/llm-logs` | 404 |
| `/health` | `{"status":"ok","db":"ok","llm_mode":"real","llm":"ok","calendar_mode":"real"}` |
| `http://` | 308 to `https://` |
| `cq_session` | `HttpOnly`, `Secure`, `SameSite=lax`, `Max-Age=604800` |

From a Windows laptop (PowerShell; `nc` does not exist there):

```powershell
Test-NetConnection -ComputerName campusquest.online -Port 5432 -WarningAction SilentlyContinue | Select-Object RemotePort,TcpTestSucceeded
Test-NetConnection -ComputerName campusquest.online -Port 8000 -WarningAction SilentlyContinue | Select-Object RemotePort,TcpTestSucceeded
```

Both must show `TcpTestSucceeded : False`. (Docker published ports bypass `ufw`, which is why only `caddy` may publish ports.)

Public routes (no login): `/`, `/login`, `/register`, `/privacy`, `/terms`, `/health`, `/static/*`. Everything else requires a session. Caddy returns 404 for `/internal*` and `/dev*`. The request body limit is 6 MB (413 above that).

## 7. Email (Resend) and DNS

- Registration and recovery codes go through Resend SMTP (free plan: 100 emails per day and 3,000 per month, one domain; sending pauses at the limit).
- Domain `campusquest.online` is verified in Resend. DNS is managed at the registrar panel (tenten). Records added besides the site's `A @`:

| Type | Name | Purpose |
|---|---|---|
| TXT | `resend._domainkey` | DKIM (value copied from the Resend domain page) |
| CNAME | `rsend` | sending (value from Resend) |
| CNAME | `send` | sending (value from Resend) |
| TXT | `_dmarc` | `v=DMARC1; p=none;` (recommended) |

- Record names are relative to the domain: type only the part before `.campusquest.online`. Do not touch the `A` record.
- Before verification, Resend delivers only to the account owner's email and needs its test sender as `AUTH_MAIL_FROM`. Restore the real sender after verification, then `dcp up -d --force-recreate app`.
- If registration answers 503, `AUTH_SMTP_HOST` is empty. If no email arrives, check `dcp logs --no-color --tail=40 app | grep -iE 'smtp|mail'` and the Resend dashboard log.

## 8. Backups and restore

<!-- TODO Task 7 (T1.14.7): `make prod-backup`, `make prod-restore FILE=...`, nightly crontab line, 7-day cleanup, off-server copy, restore drill results. Not written yet. -->

Until Task 7 is done there is **no backup**. Do not run risky changes on production.

## 9. Known open items (2026-12-05)

| # | Item | Owner | Note |
|---|---|---|---|
| 1 | INV-9 does not cover production: `app/modules/drl/regulation_loader.py` refuses the TEST regulation only when `app_env == "demo"` | M4 | Refuse for `demo` and `production`. Official file loads fine today |
| 2 | Google OAuth: `redirect_uri_mismatch`. The app sends `https://campusquest.online/calendar/oauth/callback` (confirmed on the Google error page) | M7 | Register this exact URI on the OAuth Web client; add test users; decide consent-screen publishing status (Testing status limits refresh-token lifetime; check Google's docs) |
| 3 | Gemini extraction calls at start-up and without a visible user: not explained yet. The `/health` check does not call Gemini (`llm_status` only reads settings) | M1 + M9 | Query `raw_announcements`, `activities`, `users` counts and find the source before go-live. Each restart may cost quota |
| 4 | `.env.production.example` has no `AUTH_*` lines | M1 | Follow-up PR |
| 5 | `/health` is public and shows `llm_mode` and `calendar_mode` | M1 (Task 8) | Decide whether to trim |
| 6 | No security headers (HSTS etc.) and no Vietnamese 413 page yet | M1 (Task 8) | In `Caddyfile` |
| 7 | Caddy has no ACME contact email | M1 | Optional: `email` global option for expiry notices |
| 8 | Rollback below the database revision unverified | M1 (Task 9) | Drill in section 4 |
| 9 | Resend free limits (100 per day) can be used up by sign-up traffic | M1 | Watch after go-live |

## 10. Verification record (first deploy, 2026-12-05)

| Plan step | Result |
|---|---|
| Server preflight (make, git, Compose v5.8.1, ufw 22/80/443, DNS) | pass |
| Clone `main`, `.env.production` mode 600, image built | pass |
| `make prod-up`: db healthy, migrate exited 0 (revisions 0001 to 0003), app healthy, caddy up, certificate obtained | pass |
| Official regulation loaded and activated | pass |
| Exposure: `/docs`, `/internal/x`, `/dev/llm-logs` 404; `http` 308; ports 5432 and 8000 closed; `/health` all `ok`/`real` | pass |
| Cookie flags (`Secure`, `HttpOnly`) | pass |
| Register with email code, log out, log in | pass (with Resend, domain verified) |
| Google connect redirects with the production redirect URI | pass for the URI; the consent step is blocked by item 2 |

## 11. Go-live checklist and results

<!-- TODO Task 9 (T1.14.9): v1.0-rc1 smoke on the VPS, rollback drill timings, restore on the backup laptop, final backup, tag v1.0, Google connection with a personal Gmail and a school account (record both results here). -->
