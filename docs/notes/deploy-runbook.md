# CampusQuest production runbook (one VPS)

| Item | Value |
|---|---|
| Owner | M1 (Tech Lead) |
| Task | T1.14.6 (first deploy and runbook), T1.14.7 (backups and restore, section 8), T1.14.8 (public-exposure hardening, sections 6.1 to 6.3) and T1.14.9 (release gate and go-live, section 11); renamed from T1.12.x in the plan `2026-12-03-vps-production.md` |
| Status | First deploy done on 2026-12-05. Backup and restore targets and section 8 written in T1.14.7; the drill results (section 10) are filled in after the drill. T1.14.8 put the security headers and the Vietnamese 413 page in the `Caddyfile`; its live results (section 10) are filled in after the server steps. T1.14.9 (section 11) is in progress: preflight and the tag `v0.9-prod` are recorded; rows marked `pending` are filled in during the freeze and go-live |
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
- Backups are files in `~/campusquest/backups/` (git-ignored, directory mode 700). They hold account data: treat them like `.env.production`.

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
| `EXTRACTION_PROVIDER` | yes | Default provider. Set `gemini` during canary and `jev` after approval for the general rollout. |
| `DRL_TAGGER_PROVIDER` | optional | `gemini` by default. Set `jev` for M5 with the TypeSafe key present. |
| `TEXT_EMBEDDINGS_PROVIDER` | optional | `gemini` by default. Set `lexical` for deterministic catalog dedup and regulation search. |
| `JEV_CANARY_USER_IDS` | optional | JSON array of account UUIDs for the Jev v23 canary while Gemini is the default. Use `[]` to clear the cohort. |
| `TYPESAFE_API_KEY` | for Jev | Set on the server through the existing secret workflow |
| `TYPESAFE_MODEL`, `TYPESAFE_MAX_CALLS_PER_MINUTE`, `JEV_EXTRACTION_TIMEOUT_SECONDS` | for Jev | Pilot values are `jev-1.14.0`, 30 calls/minute and 18 seconds per extraction |
| `JEV_GEMINI_ASSIST` | for Jev | Leave `false` until excerpt proposals improve both evaluation sets |
| `GOOGLE_CALENDAR_MODE` | yes | Must be `real` in production (guard) |
| `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | for calendar | Empty means the calendar answers `CALENDAR_NOT_CONFIGURED`. The guard does not check them |
| `CHANGE_EMAIL_SINCE` | optional | Empty = change emails off. See section 7.1 |
| `ALLOW_TEST_REGULATION` | yes | `false` (INV-9) |
| `SHOW_LLM_LOG_PAGE` | yes | `false` (the guard also forces it; Caddy blocks `/dev/*` anyway) |
| `FEATURE_GOOGLE_CALENDAR` | yes | `true` |
| `FEATURE_POSTER`, `FEATURE_TIMETABLE_PARSE`, `FEATURE_EVIDENCE_UPLOAD`, `FEATURE_LLM_CHANGE_SUMMARY`, `FEATURE_REGULATION_PASSAGES`, `FEATURE_INTEREST_EMBEDDING` | yes | `false` (P1 flags) |

### 1.2 Mail settings (needed for registration and change emails)

In production, `/register` sends a code by email. With `AUTH_SMTP_HOST` empty it answers **503**. The names are in `.env.production.example`; fill in these values:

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

`SECRET_KEY` length, valid Fernet `CALENDAR_TOKEN_KEY`, https public `PUBLIC_BASE_URL`, `LLM_MODE=real`, `GOOGLE_CALENDAR_MODE=real`. One error lists all problems and names variables, never values. `make prod-env-check` checks required values for the database, application and selected extraction provider.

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
- A change to the `Caddyfile` is **not** picked up by `make prod-up` alone: follow section 6.3.

### 3.1 Jev extraction rollout

Use the [M2 acceptance report](../../prompts/extraction/2026-12-07_extraction_jev_pilot.md)
and green CI for the reviewed tag. Update the checkout in `/home/deploy/campusquest-eval/repo`
to the reviewed commit. Set `CQ_EVAL_IMAGE` to an app image built with the same
`uv.lock`. The protected evaluation file defaults to
`/home/deploy/campusquest-eval/eval.env` and contains the TypeSafe configuration.
The checkout is mounted read-only so the CLI can access the documentation and
fixtures excluded from the image.

The evaluation container uses the dedicated `campusquest-jev-eval` network and
`campusquest_jev_eval` database. That database has no published port. Set up the
approved regulation there using `scripts.load_regulation` before the benchmark.
Use a fresh evaluation cache for the cold run and the same cache for replay.
The inference probe and cold run are billable.

~~~bash
(
  set -eu
  root=/home/deploy/campusquest-eval
  : "${CQ_EVAL_IMAGE:?Set CQ_EVAL_IMAGE for the reviewed lockfile}"
  CQ_EVAL_ENV="${CQ_EVAL_ENV:-$root/eval.env}"
  test -r "$CQ_EVAL_ENV"
  test -r "$root/reviewed-inputs.json"
  docker start campusquest-jev-eval-db >/dev/null
  trap 'docker stop --time 8 campusquest-jev-eval-db >/dev/null' EXIT
  for attempt in $(seq 1 20); do
    docker exec campusquest-jev-eval-db pg_isready -q -h 127.0.0.1 -U campusquest_eval -d campusquest_jev_eval && break
    sleep 1
  done
  docker exec campusquest-jev-eval-db pg_isready -q -h 127.0.0.1 -U campusquest_eval -d campusquest_jev_eval

  cq_eval() {
    docker run --rm --network campusquest-jev-eval --user "$(id -u):$(id -g)" \
      --mount "type=bind,src=$root/repo,dst=/app,readonly" --workdir /app \
      --mount "type=bind,src=$root/reports,dst=/eval-out" \
      --mount "type=bind,src=$root/reviewed-inputs.json,dst=/reviewed-inputs.json,readonly" \
      --env-file "$CQ_EVAL_ENV" --env APP_ENV=development --env PYTHONDONTWRITEBYTECODE=1 \
      --env DATABASE_URL=postgresql+psycopg://campusquest_eval@eval-db:5432/campusquest_jev_eval \
      --env JEV_GEMINI_ASSIST=false --entrypoint python "$CQ_EVAL_IMAGE" "$@"
  }

  cq_eval -m scripts.llm_smoke --provider jev --check-config
  cq_eval -m scripts.llm_smoke --provider jev
  cq_eval -m scripts.run_eval --suite extraction --extraction-engine jev --llm-mode real \
    --public-inputs /reviewed-inputs.json --out /eval-out/jev-cold
  cq_eval -m scripts.run_eval --suite extraction --extraction-engine jev --llm-mode replay \
    --public-inputs /reviewed-inputs.json --out /eval-out/jev-replay
)
~~~

Use the same input and database for both runs. Record cold p90, scored outcomes
and the per-model token and cache counters in each report. For the rollout gate,
check that both reports contain all 57 items and pass all 10 thresholds, that
the scored outcomes agree item by item, and that cold p90 is at most 20 seconds. Use the evaluation
deployment for the four notice workflows, repeat-submission check and provider
rollback drill. The eval CLI writes cache and usage records in the evaluation
database and captures extraction outputs without publishing activities or
confirmation tasks.

[M2 rollout gates](../../prompts/extraction/JEV_MIGRATION_PLAN.md#6-kế-hoạch-đo-và-cổng-nghiệm-thu)

#### Production canary

Use the reviewed release with green CI. Back up the database using section 8 and
confirm that the rollback image supports the current Alembic revision. In the protected
`.env.production`, provision `TYPESAFE_API_KEY` for the production service and configure
the selected test accounts. Keep the Gemini credentials for the default provider.

~~~dotenv
EXTRACTION_PROVIDER=gemini
JEV_CANARY_USER_IDS=["00000000-0000-0000-0000-000000000001"]
JEV_GEMINI_ASSIST=false
TYPESAFE_MODEL=jev-1.14.0
~~~

Replace the example UUID with the enrolled test account IDs. Run `make prod-env-check`,
deploy the reviewed image and recreate `app` to load the configuration. Check
`/health`. Submit a new approved public announcement from an enrolled account and
another from an account outside the cohort. Check their saved extraction versions
for `extraction/v23` and `extraction/v7` respectively. Use new announcements to exercise
the extraction path. Automated sources without a submitter follow the default.
Review the canary's provider usage and errors using section 3.2 before expanding.

Switch the default to `EXTRACTION_PROVIDER=jev` and clear `JEV_CANARY_USER_IDS` after
canary acceptance. Keep `JEV_GEMINI_ASSIST=false`. To roll back the provider, set
`EXTRACTION_PROVIDER=gemini` and `JEV_CANARY_USER_IDS=[]`. Recreate `app`, then
check health and processing with a new submission. Use section 4 for an image rollback.

#### ĐRL and text embeddings

After the release is reviewed, set `DRL_TAGGER_PROVIDER=jev` for new evaluations
and re-evaluations. Check that a newly published activity gets an evaluation with
`rules-1.0.0+drl_tagger/v3` and that `drl_tagger` usage records a Jev model.
The regular hourly sweep still handles activities that lack an evaluation.

Set `TEXT_EMBEDDINGS_PROVIDER=lexical` to use the tested Python policy in M6 and
M4. Check that potential duplicates go to user confirmation and run a lookup
with the regulation passages feature enabled in the evaluation environment.
Stored vectors remain available for rollback. Set the relevant provider
back to `gemini` and recreate `app` to roll back either change.

[ĐRL benchmark](../../prompts/drl_tagger/2026-12-08_drl_jev.md)

### 3.2 Jev usage budget

Set the monthly allowance from the available TypeSafe credit balance. Use 15,000 input tokens
per newly processed announcement as the initial planning estimate, then replace it after the
first week of the canary. Include both submissions and automated source refreshes in the count.
The provider's request rate and the app's minute limit govern throughput.
[Usage estimate](../../prompts/extraction/JEV_MIGRATION_PLAN.md#9-ngân-sách-jev-trên-web)

From an authorized read-only PostgreSQL session, aggregate the last seven days of app-side
gateway usage without selecting hashes, users or request content.

~~~sql
SELECT (created_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date AS day_vn,
       count(*) FILTER (WHERE NOT cache_hit) AS uncached_operations,
       count(*) FILTER (WHERE cache_hit) AS cache_hits,
       count(*) FILTER (WHERE status <> 'ok') AS failed_operations,
       coalesce(sum(input_tokens) FILTER (WHERE NOT cache_hit), 0) AS input_tokens,
       round(coalesce(sum(input_tokens) FILTER (WHERE NOT cache_hit), 0)
             * 0.042 / 1000000, 6) AS estimated_usd
FROM llm_call_logs
WHERE model_id LIKE 'jev-%'
  AND purpose IN ('extraction', 'drl_tagger')
  AND created_at >= current_timestamp - interval '7 days'
GROUP BY 1
ORDER BY 1;
~~~

Compare the app totals with the TypeSafe organization Usage view before expanding the canary.
Review the workloads when the app reaches 3 million input tokens in a day or the projected
month exceeds its allowance. Check available credits on HTTP 402. An administrator can
check whether prepaid credits have auto-recharge enabled.
[TypeSafe billing](https://help.typesafe.ai/articles/5187202169-how-much-does-jev-cost)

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

**Migrations only go forward.** Checking out an older tag does not undo database changes. Alembic compares the database revision with the revisions in the checked-out files. If the database is **newer** than the tag, `alembic upgrade head` is expected to fail (revision not found), and then `app` will not start. Safe options:

- Roll back only to a tag whose migrations already include the database revision, or
- restore a dump taken **before** the upgrade (see section 8, Task 7), then deploy the old tag.

Check before every rollback: `git diff --stat <old-tag> <current> -- alembic/versions`. Empty: the plain commands above are enough. Not empty: use the order below.

**Order when a restore is needed** (section 11.2 records the drill). Run `make prod-restore` while the **newer** code is still checked out: an older tag may not have the target (`v0.9-prod` has no `prod-restore`).

```bash
cd ~/campusquest
make prod-restore FILE=backups/<dump taken before the upgrade>.dump   # type the database name; it takes a safety dump first
git checkout <old-tag>
make prod-up                                                          # migrate stops at the old head
curl -s https://campusquest.online/health; echo
```

Every change made after that dump is lost on the live database (it stays only in the safety dump `cq-prerestore-*.dump`, which cannot be merged back). Do it in an announced maintenance window, with M1.

## 5. Logs, restart, stop

```bash
dcp ps -a                                          # state of every container, including migrate
make prod-logs                                     # follow all services
make prod-logs SERVICE=app                         # follow one service
dcp logs --no-color --tail=100 app                 # last lines, no colors
dcp restart app                                    # restart only (does not re-read env_file)
dcp up -d --force-recreate app                     # apply .env.production changes
make prod-migrate                                  # run migrations on their own
make prod-backup                                   # dump the database into backups/ (section 8)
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

Public routes (no login): `/`, `/login`, `/register`, `/privacy`, `/terms`, `/health`, `/static/*`. Everything else requires a session. Caddy returns 404 for `/internal*` and `/dev*`. The request body limit is 6 MB (413 above that, answered by Caddy with a Vietnamese text, see 6.1).

### 6.1 Security headers and the 413 page (T1.14.8)

Caddy sends three headers on every response, including its own 404 and 413 answers:

| Header | Value | Why |
|---|---|---|
| `Strict-Transport-Security` | `max-age=86400` | Browsers keep HSTS for the whole `max-age` and a server cannot clear it. One day limits the damage if the certificate ever breaks. No `includeSubDomains` and no `preload` on purpose (`preload` is practically irreversible). Raise the value only in a later, deliberate change after go-live is stable; `tests/unit/core/test_prod_deploy_files.py` pins an upper bound of seven days, so raising it also means editing that test |
| `X-Content-Type-Options` | `nosniff` | The browser must not guess a content type |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | Other sites get the origin only |

There is no `Content-Security-Policy` yet: the inline `hx-headers` and the HTMX config would need nonces first.

Check from any machine (on Windows PowerShell use `curl.exe` and `Select-String` instead of `curl` and `grep`):

```bash
curl -sI https://campusquest.online/login | grep -iE '^(strict-transport|x-content-type|referrer-policy)'
curl -sI https://campusquest.online/dev/x | grep -iE '^(HTTP|strict-transport|x-content-type|referrer-policy)'
```

Both must show the three headers (the second one with `404`).

A body above 6 MB gets a `413` and a short Vietnamese text. Caddy answers before the app and before login, so no session is needed. No upload form exists while `FEATURE_POSTER` and `FEATURE_EVIDENCE_UPLOAD` are `false`, so test it with a generated file:

```powershell
[Console]::OutputEncoding = [Text.Encoding]::UTF8
[IO.File]::WriteAllBytes("$env:TEMP\big.bin", (New-Object byte[] 8388608))
curl.exe -si -X POST --data-binary "@$env:TEMP\big.bin" https://campusquest.online/login
Remove-Item "$env:TEMP\big.bin"
```

Expected: `HTTP/1.1 413`, `Content-Type: text/plain; charset=utf-8`, the three headers, and the body `Tệp quá lớn. Hãy chọn tệp nhỏ hơn 5 MB (với ảnh: chụp lại ở độ phân giải thấp hơn).` Run it once more with `-H "Transfer-Encoding: chunked"` (a body without a length takes another path inside Caddy). A browser may show a connection reset instead of the text when it is still sending a large body; the curl result is the reference. The "5 MB" in the text is not tied to a verified app limit (the poster limit of M9 was not found in `data/config/ingestion.yaml`): check it before posters are enabled.

Known limits seen on the live site (2026-12-06): (1) a chunked body above 6 MB is cut off by Caddy but the app answers its own generic `400` page instead of the Vietnamese 413. Browsers send forms with a length, so only scripts hit this; accepted. (2) Pages that set their own `Referrer-Policy` (the login page sends `no-referrer`) carry two values; browsers use the last valid one, which is the stricter `no-referrer`. Accepted.

`/health` stays public and shows `llm_mode` and `calendar_mode` (accepted risk, open item 5). A test pins its body to `status`, `db`, `llm_mode`, `llm` and `calendar_mode`.

### 6.2 Security checklist for public exposure (`planning/03` §8, adapted to production)

The checklist was written for the localhost demo. The "bound to 127.0.0.1" row becomes "only Caddy publishes ports" and the log check looks at the server logs.

| Check | How | Result |
|---|---|---|
| SSRF test list passes (M9) | M9 runs its SSRF tests and walks the `/submit/url` path | pending (with M9) |
| Authorization suite covers every user-owned route | CI: `tests/integration/test_authz.py` | pass: CI green on PR #88 (the suite runs on every PR) |
| XSS test on list, detail and confirmation pages | CI | pass: CI green on PR #88 |
| Privacy suite: no personal fields in a gateway payload | CI: `tests/integration/test_privacy.py` | pass: CI green on PR #88 |
| No tokens, prompts, emails or keys in logs; refresh tokens encrypted | `dcp logs --no-color app` searched for key and token patterns, counts only (never paste the lines) | pass 2026-12-06: 0 matches for each of 7 patterns (email addresses, Gemini key shape, `refresh_token`/`access_token`, `Bearer`, `client_secret`, `cq_session=`, `csrf_token=`) in the logs of `app` (since its start, about 22 h) and `caddy` (since its recreate only). Re-run after a day of real use |
| Only Caddy publishes ports (replaces "bound to 127.0.0.1") | `Test-NetConnection` on 5432 and 8000 (section 6) | pass 2026-12-06: 22, 80 and 443 reachable; 5432 and 8000 closed |
| Secret scan clean; `.env` and `.env.production` never committed | CI secret scan; `git ls-files` lists only the `.example` files | pass 2026-12-06: only `.env.example`, `.env.production.example` and `workers/facebook_crawler/.env.example`; CI green on PR #88 |
| Login rate limit | CI test of T1.5; not repeated on production (it would lock an account) | covered by CI |
| TEST regulation cannot be active in production | Not covered: open item 1 (M4 loader refuses only for `demo`). The official regulation is active today | known gap, M4 |

### 6.3 Changing the Caddyfile

`Caddyfile` is bind-mounted as a single file. A `git pull` replaces the file with a new one, and the running container can keep seeing the old one, so neither `caddy reload` nor `make prod-up` is guaranteed to pick up the change. Always compare what the container sees, and recreate the container:

```bash
cd ~/campusquest && git pull --ff-only
# 1. Validate the new file with the real image (a fresh container sees the new file)
docker run --rm -e DOMAIN=campusquest.online -v "$PWD/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2 caddy validate --config /etc/caddy/Caddyfile
# 2. Recreate caddy (a few seconds; certificates live in the caddy_data volume and are kept)
dcp up -d --force-recreate --no-deps caddy
# 3. The running container must now hold the new text
dcp exec caddy cat /etc/caddy/Caddyfile | grep -c security_headers
dcp logs --no-color --tail 20 caddy
```

Roll back with `git revert` (or checkout of the previous tag) and the same three steps. Then run section 6 and 6.1.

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

### 7.1 Change emails

Emails about significant changes of planned or registered activities, sent through the same relay. They share the Resend limit of 100 per day; the app sends at most 60 change emails per 24 hours (`data/config/notification_email.yaml`). How the switch works: [account-email.md](account-email.md).

1. The release adds migration `0011`. Back up first (section 8.3), then deploy (section 3). Leave `CHANGE_EMAIL_SINCE` empty.
2. Check `/health`, and that the Account page loads.
3. To switch on, set `CHANGE_EMAIL_SINCE` to the current time with its offset (for example `2026-12-13T09:00:00+07:00`), then `dcp up -d --force-recreate app`.
4. `dcp logs --no-color app | grep "change emails"` should show `change emails: on`.
5. Smoke test with team accounts: change a planned activity, leave the notification unread for about 10 minutes, and check that one email arrives. Open its two links, also while signed out.
6. To switch off, empty the value and recreate `app`.

Sent and failed emails are visible in the Resend dashboard. The app log holds counts and error class names only.

## 8. Backups and restore

### 8.1 What is and is not in a backup

- `make prod-backup` writes a custom-format `pg_dump` of the database `campusquest`: accounts (emails, password hashes), activities, scores, participations, Google calendar connections with their **encrypted** refresh tokens, the LLM cache and the regulation.
- Not in it: `.env.production` (all secrets), the code (git) and the Caddy certificate volumes (Caddy gets new certificates by itself).
- A dump on the VPS disk does not survive the loss of the VPS. The copy off the server (8.7) is part of the backup, not an extra.
- Dumps are named `backups/cq-<UTC date>-<HHMM>.dump`. The directory is mode 700 and each file mode 600.

### 8.2 Secrets that must also live outside the server

`.env.production` exists only on the VPS. If the server is lost, so are its secrets. Keep a copy of each in the team **password manager**, in one entry for production, with the names of the people who have access recorded in that entry (not in this file):

| Name | If it is lost |
|---|---|
| `CALENDAR_TOKEN_KEY` | Every stored Google refresh token in any dump becomes unreadable. Nothing else breaks: users reconnect Google. A restored database needs the **same** key |
| `POSTGRES_PASSWORD` | A new database can use a new value (it is only used between `app` and `db`) |
| `SECRET_KEY` | Everybody is logged out |
| `GEMINI_API_KEY`, Resend API key, `GOOGLE_OAUTH_CLIENT_SECRET` | Create new ones in the provider consoles |

How to copy a value without writing it anywhere else: open `.env.production` on the server with `nano` or `less`, copy the single line into the password manager from your own screen, then run `clear`. Never paste a value into a chat, a ticket, the repository, `backups/` or this file. Do not do this while sharing your screen. If a value leaks, rotate it.

### 8.3 Make a backup

```bash
cd ~/campusquest
make prod-backup
ls -l backups/
```

Expected: `Backup written:` and one new `cq-...dump` file, non-empty, mode `-rw-------`, and no `.part` file. The target dumps inside the `db` container, checks that the dump lists the `users` table data, copies it out and only then gives it its final name. If a check fails it stops and leaves nothing in `backups/`.

### 8.4 Restore drill into a scratch database (does not touch the live data)

Run it after the first backup and again before every go-live. The live database and the app stay untouched.

```bash
cd ~/campusquest
alias dcp='docker compose -f docker-compose.prod.yml --env-file .env.production'
LATEST=$(ls -1t backups/cq-20*.dump | head -1); echo "$LATEST"

dcp exec -T db createdb -U campusquest cq_restore_check
dcp cp "$LATEST" db:/tmp/cq-drill.dump
dcp exec -T db pg_restore -U campusquest -d cq_restore_check --no-owner --single-transaction /tmp/cq-drill.dump
dcp exec -T db rm -f /tmp/cq-drill.dump

# Counts only; run the two lines back to back
dcp exec -T db psql -U campusquest -d campusquest -tA -c "select count(*) from users"
dcp exec -T db psql -U campusquest -d cq_restore_check -tA -c "select count(*) from users"

# The extensions came back
dcp exec -T db psql -U campusquest -d cq_restore_check -tA -c "select extname from pg_extension order by 1"

dcp exec -T db dropdb -U campusquest cq_restore_check
```

Expected: both counts equal, the extensions include `pg_trgm`, `pgcrypto` and `vector`, and `dropdb` prints nothing. The app keeps running, so a sign-up between the dump and the count can make the numbers differ by a few rows: take a fresh backup and repeat before you suspect the dump. The role `campusquest` is the superuser of the container, which is why it can create the extensions.

### 8.5 Restore the live database (destructive)

```bash
cd ~/campusquest
make prod-restore FILE=backups/cq-<date>-<time>.dump
```

- Refuses without `FILE`, with a missing or empty file, and with a file that is not a CampusQuest dump.
- Asks you to type the database name. Without a terminal (cron, a pipe) it cancels.
- Takes a safety backup `backups/cq-prerestore-<UTC>.dump` of what is there now, then stops `app`, drops and recreates the database and restores in one transaction. It prints row counts only.
- Afterwards run `make prod-up`: it re-runs the migrations (a dump older than the code is brought forward) and starts `app`. Then check `/health` (section 6).
- If the restore fails after the database was recreated, the database may be empty: restore the safety dump with the same command.
- **New or empty database** (for example a new VPS: `make prod-up` first, with the **same** `CALENDAR_TOKEN_KEY` in `.env.production`): add `SKIP_SAFETY=1`, because there is nothing worth dumping first.
- A dump taken after a newer migration cannot be used with older code: see section 4.

### 8.6 Nightly backup (cron)

Cron has no aliases and a small `PATH` (`/usr/bin:/bin`), so the line uses absolute paths, and it has no percent sign because cron treats an unescaped one as a newline. The 7-day cleanup runs only after a successful backup.

```bash
timedatectl | grep 'Time zone'      # the cron hour is in the SERVER's time zone
systemctl is-active cron            # expect: active
command -v make docker              # expect /usr/bin/make and /usr/bin/docker; otherwise add a PATH= line to the crontab
crontab -e
```

Add this line (20:00 UTC is 03:00 in Vietnam; change the hour if the server is not on UTC):

```cron
0 20 * * * cd /home/deploy/campusquest && /usr/bin/make prod-backup >> /home/deploy/campusquest/backups/backup.log 2>&1 && find /home/deploy/campusquest/backups -maxdepth 1 -name 'cq-*.dump' -mtime +7 -delete
```

Check it in cron's own environment before waiting for the night:

```bash
crontab -l
env -i HOME="$HOME" PATH=/usr/bin:/bin sh -c 'cd /home/deploy/campusquest && make prod-backup'
tail -n 5 ~/campusquest/backups/backup.log     # after the first scheduled run
```

- `-mtime +7` keeps about 8 nightly dumps. It also removes old `cq-prerestore-*` files.
- Nobody is notified when a run fails: look at `backups/backup.log` and `ls -l backups/` after each deploy (open item 12).

### 8.7 Copy a dump off the server (pull from the Windows laptop)

The VPS cannot push to a laptop behind a home router, so the laptop pulls. In PowerShell (OpenSSH is part of Windows 10 and 11):

```powershell
New-Item -ItemType Directory -Force "$HOME\campusquest-backups" | Out-Null
scp "deploy@campusquest.online:/home/deploy/campusquest/backups/cq-*.dump" "$HOME\campusquest-backups\"
Get-ChildItem "$HOME\campusquest-backups" | Select-Object Name, Length
```

- Expected: the newest dump is listed with a non-zero length. To copy one file, write its exact name instead of `cq-*.dump`.
- Keep the folder on an encrypted disk (BitLocker) and **outside** OneDrive, Google Drive or any shared folder. Delete copies older than about 7 days.
- It runs only when you run it. Windows Task Scheduler can run the same `scp` command later; that is not set up (open item 10). If your provider offers VPS snapshots, they are an extra safety net, not a replacement.

### 8.8 Privacy note

`scripts/delete_user.py` removes an account from the live database only. The account stays in older dumps until they are deleted: up to 7 days on the server, plus every off-server copy. Delete old copies; the privacy page wording is an open item (11).

## 9. Known open items (2026-12-05)

| # | Item | Owner | Note |
|---|---|---|---|
| 1 | INV-9 does not cover production: `app/modules/drl/regulation_loader.py` refuses the TEST regulation only when `app_env == "demo"` | M4 | Refuse for `demo` and `production`. Official file loads fine today |
| 2 | Google OAuth: `redirect_uri_mismatch`. The app sends `https://campusquest.online/calendar/oauth/callback` (confirmed on the Google error page) | M7 | Register this exact URI on the OAuth Web client; add test users; decide consent-screen publishing status (Testing status limits refresh-token lifetime; check Google's docs) |
| 3 | Unexplained system activity: 58 of 59 `raw_announcements` (all `url`, no submitter) were created by the app itself, the first at 04:12:50 UTC on the first start, before any user existed. Likely writer: `ingestion.refresh_source_links` (start-up and every 3 hours). No migration inserts rows and `data/config/ingestion.yaml` lists no URLs; why `activity_source_links` had rows at that moment is not known. Effect: outbound fetches and Gemini quota (about 5,000 input tokens per extraction) at each start and every 3 hours; 2 of 4 activities are `pending_confirmation` and may have no visible creator. Evidence says nothing came in from outside | M1 + M9 | Not blocking, handle after Task 7. Next: read `first_seen_at` of the links, `activities.created_by`, and the body of `refresh_source_links`. `/health` does not call Gemini |
| 4 | `.env.production.example` has no `AUTH_*` lines | M1 | Done with the change-email release |
| 5 | `/health` is public and shows `llm_mode` and `calendar_mode` | M1 | Accepted risk (T1.14.8): a test pins the body to `status`, `db`, `llm_mode`, `llm`, `calendar_mode`. Trimming it needs a contract change (docs/03 §8) |
| 6 | Security headers and the Vietnamese 413 page | M1 | Done in T1.14.8 (`Caddyfile`, section 6.1). HSTS starts at one day; raising it is a later, deliberate change |
| 7 | Caddy has no ACME contact email | M1 | Optional: `email` global option for expiry notices |
| 8 | Rollback below the database revision: needs a restore first (section 4). `v1.0-rc1` adds `0004_moderation` over the live `0003`, so the Task 9 drill is restore, then `v0.9-prod` | M1 (Task 9) | Drill planned with M1 (option A, section 11.2); result: pending. Until then, rolling back past `0004` is unverified and loses every change made after the pre-upgrade dump |
| 9 | Resend free limits (100 per day) can be used up by sign-up traffic | M1 | Watch after go-live |
| 10 | Off-server backup is a manual pull (8.7). No automation, no second location. The backup laptop's disk is not encrypted (dumps hold emails and password hashes) | M1 + team | Decide after the first week: Task Scheduler on the laptop, or encrypted upload to cloud storage |
| 11 | Deleted accounts stay in backups for up to 7 days plus off-server copies | M1 + team | Check that the privacy page wording is true |
| 12 | A failed nightly backup is only visible in `backups/backup.log` | M1 | Look at it after each deploy; alerting is out of scope for the plan |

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
| `make prod-backup`: non-empty `cq-*.dump`, mode 600, no `.part`, directory mode 700 (T1.14.7) | pass 2026-12-05: 244,818 bytes |
| Restore drill into `cq_restore_check`: user counts equal, extensions present (T1.14.7) | pass 2026-12-05: `pg_restore` exit 0, users 4 and 4, public tables 33 and 33, extensions `pg_trgm`, `pgcrypto`, `plpgsql`, `vector`; scratch database dropped |
| Nightly cron installed and run once in cron's environment (T1.14.7) | pass 2026-12-05 (server on UTC, 20:00 UTC = 03:00 Vietnam; installed line run with `env -i`, exit 0, `backup.log` written). First scheduled run: pending (2026-12-05 20:00 UTC) |
| One dump copied to the backup laptop (T1.14.7) | pass 2026-12-05: `scp` of one file, size and SHA-256 equal to the server's; folder outside OneDrive; the laptop's device encryption is OFF, so turn it on or delete the copy (open item 10) |
| Caddy validates with the real `caddy:2` image; the new `Caddyfile` is live in the container (T1.14.8, section 6.3) | pass 2026-12-06: `Valid configuration`. Before the recreate the container saw 0 matches of `security_headers` while the file on disk had 3 (a single-file bind mount keeps the old file after `git pull`); after `up -d --force-recreate --no-deps caddy` it saw 3. Only `caddy` restarted, the certificate was kept |
| Security headers on `/login` and on a blocked path (T1.14.8, section 6.1) | pass 2026-12-06: the three headers on `/login` (GET), on the 404 of `/dev/x` and on the 413; `/health` body has the five documented fields; `http` still answers 308 |
| 8 MB upload gets the Vietnamese 413, with a length and chunked (T1.14.8, section 6.1) | pass with a length (413, `text/plain; charset=utf-8`, Vietnamese body). Chunked: the app's generic `400` page, not the 413 text (known limit, section 6.1). A small POST still reaches the app (303) |
| Public-exposure security checklist (T1.14.8, section 6.2) | 8 of 9 rows done 2026-12-06; the SSRF row is pending with M9 |

## 11. Go-live checklist and results

Task T1.14.9. Worksheet: `GO_LIVE_CHECKLIST.md` of the handoff. Times in UTC unless marked. `pending` means not run yet: replace it with the result, never delete the row.

### 11.1 Preflight (2026-12-06)

| Check | Result |
|---|---|
| Walkthrough with M1 | pending |
| SSH as `deploy` | pass |
| Nightly backup ran | pass: `cq-20261205-2000.dump`, 244,828 bytes; `backup.log` ends with `Backup written`, no error. First scheduled run of section 8.6 confirmed |
| Server working tree | pass: `git status --short` empty, branch `main` at `a707fd4` |
| Code that is really live | `27abd1c` (T1.14.6). The image `campusquest-app:prod` was built at 2026-12-05 10:12:41, 9 seconds after `git pull` moved `HEAD` to `27abd1c` (`git reflog`). Later pulls (to `a707fd4`) only recreated `caddy` (T1.14.8), so `git log` on the server is newer than the running app |
| Database revision | `0003` (`select version_num from alembic_version`). `0004_moderation` (merged 2026-12-05 18:06) never ran on the server |
| INV-9 for production (open item 1) | Fixed in code (`regulation_loader.py` refuses the TEST regulation when `app_env == production`, PR #79) and already in `27abd1c` |
| Server size | 4 vCPU, 7.8 GiB RAM (6.6 GiB available), 8 GiB swap, 27 GB free disk |
| M7: OAuth redirect URI, test users, consent-screen status | pending |
| CI green on `main` | pending |

### 11.2 Release candidate and rollback drill

Changes from the live `27abd1c` to `main` that matter for the drill: `alembic/versions/0004_moderation.py` (new), `Caddyfile` (T1.14.8 headers, already live in the container), `Makefile` (`prod-backup`, `prod-restore`).

Drill chosen with M1: **option A**, a real restore on the live server with M1 present, in an announced maintenance window, steps D3 to D9 back to back. Not chosen: B (restore into a scratch database only) and C (keep `0004` out of the candidate).

| # | Step | Result |
|---|---|---|
| D1 | Tag the live code: `v0.9-prod` → `27abd1c` (annotated, pushed from the laptop) | pass 2026-12-06: `git ls-remote` shows `refs/tags/v0.9-prod^{}` = `27abd1cf35d4` |
| D2 | Freeze announced; tag `v1.0-rc1` from `main`; `git diff --stat v0.9-prod v1.0-rc1 -- alembic/versions` | pending (expected: `0004_moderation.py`) |
| D3 | `make prod-backup` right before the deploy (the pre-upgrade dump, revision `0003`) | pending: file name and size |
| D4 | `git checkout v1.0-rc1`, `make prod-up`; `dcp ps -a`; `/health`; revision `0004` | pending: build seconds |
| D5 | Exposure checks (sections 6 and 6.1) on the candidate | pending |
| D6 | Users before the drill (count only) | pending |
| D7 | `make prod-restore FILE=<D3 dump>` while on `v1.0-rc1` | pending: seconds, safety dump name, row counts |
| D8 | `git checkout v0.9-prod`, `make prod-up`, `/health`, revision `0003` | pending: seconds (D7 and D8 together = "to old tag") |
| D9 | `git checkout v1.0-rc1`, `make prod-up`, `/health`, revision `0004` | pending: seconds ("back to candidate") |
| D10 | Under 5 minutes each way? | pending (a real number is a result even when slower) |

### 11.3 Smoke test on the candidate

| Step | Result |
|---|---|
| Register with the emailed code (test account, not a real student) | pending |
| Paste a short announcement; extraction finishes (real Gemini) | pending |
| Confirmation screen, if asked | pending |
| Activity page opens with a labelled ĐRL value | pending |
| Track the activity; it shows in `/tracker` | pending |
| `/recommendations` lists items with reasons | pending |
| Add-to-calendar link and `.ics` | pending |
| No 5xx in `dcp logs app` during the run | pending |

### 11.4 Restore on the backup laptop

| Check | Result |
|---|---|
| Dump size and SHA-256 equal to the server's | pending |
| `make restore FILE=...`: exit 0, row counts | pending |
| `uv run pytest -q` with the fake modes (one terminal) | pending: passed, failed, minutes |

### 11.5 Go-live

| Check | Result |
|---|---|
| Final `make prod-backup` | pending |
| Tag `v1.0` on the deployed commit | pending |
| `/health` | pending |
| Google connection, personal Gmail | pending (blocked until open item 2 is fixed) |
| Google connection, school account | pending (blocked until open item 2 is fixed) |
| Announcement sent by the team | pending |

### 11.6 Known gaps at go-live

- `make prod-restore` had never run on the real database before the drill of 11.2.
- Open items still open at the time of writing: 2 (Google OAuth), 3 (system-created `raw_announcements`), 10 (manual off-server backup, laptop disk not encrypted). Update this list on go-live day.
