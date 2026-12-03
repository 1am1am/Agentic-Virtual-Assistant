# T1.8: demo-laptop checklist (owner M1)

Human steps for the first setup of the demo laptop (and, the same way, the backup laptop). Run each command, compare with "You should see". Anything else: stop and write it down (do not paste `.env` or passwords anywhere).
Commands are bash / Git Bash; PowerShell equivalents are in the comments. `make` is optional: every target has the plain command beside it.

## 0. Before you start

- Git and Docker Desktop (WSL 2 on Windows) installed. uv is **not** needed on the demo laptop (the app runs in Docker).
- Password manager open: you need a new shared password for `sv1`-`sv4` (at least 12 characters), a `SECRET_KEY` and a `CALENDAR_TOKEN_KEY`.
- Clock and time zone are right (Asia/Ho_Chi_Minh): reminders and conflicts depend on it.

## 1. Get the code

```bash
git clone https://github.com/1am1am/Agentic-Virtual-Assistant.git && cd Agentic-Virtual-Assistant
git checkout <tag>        # ms2 / mvp / v1.0; before a tag exists use main
git status                # You should see: working tree clean
```

## 2. Create `.env`

```bash
cp .env.example .env      # PowerShell: Copy-Item .env.example .env
```

Generate the two secrets (the container is not built yet, so use any machine with uv, or Python 3.12 with `cryptography` installed, and copy the values into `.env` yourself):

```bash
uv run python -c "import secrets; print(secrets.token_urlsafe(48))"
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Edit `.env`:

| Variable | Value on the demo laptop |
|---|---|
| `APP_ENV` | `demo` |
| `SECRET_KEY` | the first value (at least 16 characters) |
| `CALENDAR_TOKEN_KEY` | the second value |
| `COOKIE_SECURE` | `false` (http on localhost) |
| `LLM_MODE`, `GOOGLE_CALENDAR_MODE` | `fake` for this first setup (later `real` / `replay` as docs/planning/04 §3 says) |
| `ALLOW_TEST_REGULATION` | `false` (the signed official regulation is active; only set `true` temporarily if you want to test `TEST_fixture.yaml`) |

`DATABASE_URL` in `.env` is ignored inside Docker (compose overrides it with host `db`).
Without a `SECRET_KEY` of at least 16 characters the app refuses to start (bug bash #12): `docker compose ps` shows the `app` container as exited or unhealthy, and `docker compose logs app` says `SECRET_KEY is missing or shorter than 16 characters`.
A newly registered account lands on `/onboarding`. Until M7 delivers the home page, `/` is a temporary page (decisions.md, 2026-11-26).

## 3. Start the app and the database

```bash
make up                   # PowerShell: docker compose up -d --build --wait
docker compose ps         # You should see: db and app both "healthy"
curl http://localhost:8000/health     # PowerShell: Invoke-RestMethod http://localhost:8000/health
```

You should see `"status":"ok"` and `"db":"ok"` (plus the `llm_mode` and `calendar_mode` you set). `"db":"error"` or HTTP 503: the database is not up; run `docker compose logs db app` and stop.
After you change `.env` later, run `docker compose up -d` again: the container only reads `.env` when it is created.

## 4. The vendored files are served

```bash
curl -I http://localhost:8000/static/vendor/htmx.min.js     # You should see: HTTP/1.1 200 OK
curl -I http://localhost:8000/static/vendor/pico.min.css    # You should see: HTTP/1.1 200 OK
docker compose exec app sha256sum app/web/static/vendor/htmx.min.js app/web/static/vendor/pico.min.css
```

The two hashes must equal the table in `app/web/static/vendor/README.md`. Open http://localhost:8000/login: the page is styled (Pico).

## 5. Load the official regulation

```bash
docker compose exec app python -m scripts.load_regulation data/regulation/hcmus_drl_tt40_2026.yaml --activate --approved-by "M4,M5"
```

You should see: `Quy chế đã kích hoạt (<uuid>).` (activates `HCMUS-DRL-2026-COMBINED`, 5 categories, 29 rules, co-signed in `data/regulation/tt40_2026_rule_checklist.md`). If `TEST_fixture.yaml` was active earlier, this archives it, removes the test banner, and re-evaluates published open activities.
INV-9 check (optional, once): with `ALLOW_TEST_REGULATION=false` in `.env`, run `docker compose exec app python -m scripts.load_regulation data/regulation/TEST_fixture.yaml --activate --approved-by TEST`. You should see: `Không được kích hoạt quy chế TEST trong demo khi ALLOW_TEST_REGULATION=false.` and exit code 1.

## 6. Seed the base data

The shared password of `sv1`-`sv4` is **chosen by you now**: make up one of at least 12 characters and save it in the password manager (entry "CampusQuest demo accounts") **before** you run the command. It is stored nowhere else: the script never writes it to a file and the database keeps only an Argon2 hash.

```bash
export DEMO_SEED_PASSWORD='<password from the password manager>'   # PowerShell: $env:DEMO_SEED_PASSWORD = '...'
make demo-seed            # PowerShell: docker compose exec -e DEMO_SEED_PASSWORD app python -m scripts.seed_demo --base
unset DEMO_SEED_PASSWORD  # PowerShell: Remove-Item Env:DEMO_SEED_PASSWORD
```

If you do not set the variable, the script asks twice with a hidden prompt (needs a terminal, so do not add `-T`). You should see:

```
Học kỳ hiện tại: 2026-2027-HK1
Tài khoản mới: sv1, sv2, sv3, sv4
Tài khoản đã có (giữ nguyên): không
```

Run it a second time: `Tài khoản mới: không` and all four under "đã có". A line "sv1 chưa được đánh dấu đã onboarding" on stderr means M8 has not exported `complete_onboarding` yet: sv1 will see the onboarding wizard at first login.

Check the database:

```bash
docker compose exec db psql -U campusquest -d campusquest -c "select email, display_name from users order by email;"
docker compose exec db psql -U campusquest -d campusquest -c "select code, is_current from terms;"
docker compose exec db psql -U campusquest -d campusquest -c "select code, is_test_fixture, status from regulation_versions;"
```

You should see: four users `sv1@campusquest.test` ... `sv4@campusquest.test`; one term with `is_current` = t; one regulation (`HCMUS-DRL-2026-COMBINED`) with status `active` and `is_test_fixture` = f.

## 7. Log in

Open http://localhost:8000/login with `sv1@campusquest.test` and the shared password: **the one you chose in step 6**, i.e. the value of `DEMO_SEED_PASSWORD` or what you typed at the hidden prompt. Copy it from the password-manager entry you made before step 6. You should be redirected to `/`. Until M7 delivers the home route, `/` answers 404: that is expected, not a setup error. A wrong password three times shows the same Vietnamese error each time (5 wrong tries lock the account for 15 minutes).
Use one browser profile per account (docs/planning/04 §6).

Password lost or mistyped at the prompt? It cannot be recovered or shown (only a hash is stored), and running the seed again does not change an existing account. While the demo database holds no real data yet, reset the four accounts and seed again:

```bash
docker compose exec db psql -U campusquest -d campusquest -c "delete from users where email like 'sv_@campusquest.test';"
make demo-seed
```

The delete cascades to everything those accounts own (profile, scores, participations, notifications), so do not use it after the demo data exists; ask M1 for a password-reset script instead.

## 8. Backup and the backup laptop

```bash
make backup               # PowerShell: see README "Make shortcuts" (create backups/ first)
```

You should see `Backup written to backups/` and the file name. Copy the newest dump to the backup laptop (USB, not the cloud: it holds hashes of the demo accounts). On the backup laptop repeat steps 1-4 and 6 is replaced by:

```bash
make restore FILE=backups/<file>.dump
```

Then step 3's `curl` and step 7's login must work with the same accounts. Never run `make db-reset` on the demo laptop; if you really must, `make db-reset FORCE=1` wipes the database.

## 9. Done when

- [ ] `/health` shows `db: ok`; login page styled; both vendor URLs return 200 and the hashes match.
- [ ] Official regulation (`HCMUS-DRL-2026-COMBINED`) active; no TEST banner on `/regulation`.
- [ ] `sv1`-`sv4` exist and `sv1` can log in; the seed ran twice without changes.
- [ ] Dump made on the demo laptop and restored on the backup laptop (D11 test, D14 final).
