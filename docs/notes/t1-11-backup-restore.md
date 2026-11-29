# T1.11: backup, restore and the backup laptop (owner M1)

Human steps for the round trip required by M01 §11 ("`make backup` + `make restore` round trip tested once, Day 11") and for the backup laptop (planning 04 §5: "Tested on the backup laptop D11; final D14"). Commands are bash / Git Bash / WSL, because `make` needs it (planning 04 §2). Compare each result with "You should see". Anything else: stop and write it down.

Related: `docs/notes/t1-8-demo-laptop.md` §8 (first setup of a laptop), `scripts/delete_user.py` (account deletion, a different job).

## 1. What the targets do (changed in T1.11)

| Target | Behaviour |
|---|---|
| `make backup` | `pg_dump -Fc` inside the `db` container, then **checks the dump** (it must list the table data of `users`), then copies it to `backups/campusquest_<YYYYMMDD_HHMMSS>.dump`. A dump that fails the check is deleted and the target stops. |
| `make restore FILE=<dump>` | Checks the argument and the file (exists, not empty, valid CampusQuest dump) **before it changes anything**. Then stops the `app` container and runs `pg_restore --clean --if-exists --no-owner --single-transaction`: it either completes or leaves the database exactly as it was. Finally prints the row counts. |

The check and the single transaction were rehearsed against PostgreSQL 16 with pgvector (empty database, populated database, wrong-database dump, garbage file, truncated dump). What has **not** been run yet is the same thing through Docker Compose on a real laptop: that is step 2.

The dump contains every table, including `llm_cache`. A restored database therefore brings the replay cache with it: `LLM_MODE=replay` works offline on the backup laptop.

## 2. Round trip on the backup laptop (D11)

Needs: the demo laptop with a running app (`make up`, accounts `sv1`-`sv4` seeded) and the backup laptop set up as in T1.8 (same tag, `.env` created, Docker running, app **not** started yet).

**2.1 On the demo laptop**

```bash
make backup
```

You should see `Backup written to backups/. Latest:` and a file name `backups/campusquest_<date>.dump`. Note the file size and the output of `/health` (`db: ok`).

Copy the dump to the backup laptop with a USB stick, not a cloud drive (it holds password hashes and encrypted Google tokens of the demo accounts).

**2.2 On the backup laptop**

```bash
make restore FILE=backups/<file>.dump
```

You should see, in this order: the container starts, then `Restored from backups/<file>.dump. Row counts after the restore:` then one line like `users=4, activities=<n>, llm_cache=<n>, alembic=<revision>`, then the hint to run `make up`. The numbers must equal the demo laptop's (compare with `docker compose exec db psql -U campusquest -d campusquest -c "select count(*) from users"` there).

```bash
make up
```

You should see `http://localhost:8000/health` return 200 with `db: ok`. Open `http://localhost:8000`, log in as `sv1` with the demo password, open `/activities` and `/regulation`. If `LLM_MODE=replay`, submit one demo input and check that it answers without the network.

**2.3 Record**

Write in `docs/notes/decisions.md`: date, tag, dump size, time from "restore started" to "logged in", and anything unexpected. Tick the T1.8 checklist item "Dump made on the demo laptop and restored on the backup laptop".

## 3. Rules for the real demo

- Take the **final** dump after the replay cache is warmed and the demo data is seeded (MS5, D13), on the demo laptop, and restore it on the backup laptop on D14 (MS6).
- The backup laptop must run the **same tag** as the demo laptop. A dump from a newer migration than the code fails at start-up; code newer than the dump migrates forward on `make up`.
- `.env` on the backup laptop needs the **same `CALENDAR_TOKEN_KEY`**, or the encrypted Google refresh tokens in the dump cannot be decrypted. Plan to reconnect Google on the backup laptop anyway (MS6: "Google tokens reconnected").
- `SECRET_KEY` may differ: sessions are stateless, so everybody just logs in again.
- Stop `make dev` (uvicorn on the host) before a restore: a connected client that holds locks makes the restore wait. The `app` container is stopped by the target itself.
- Keep `backups/` out of git and out of shared drives. Delete old dumps from the backup laptop after the demo.

## 4. If something fails

| You see | Meaning | Do |
|---|---|---|
| `Usage: make restore FILE=...` | no `FILE` given | pass the path |
| `File not found` / `File is empty` | wrong path, or a failed copy | copy the dump again, compare the size |
| `Restore refused: ... not a valid CampusQuest dump. Nothing was changed.` | a corrupted file, a dump of another database, or a partial USB copy | copy again; if it still fails, take a new dump |
| `Restore failed and was rolled back` | `pg_restore` stopped part-way; the database is as before | read the `pg_restore:` lines just above; most common causes: a client holding locks (stop uvicorn), a dump made by a newer PostgreSQL major version, a disk that is full |
| `Backup failed: the dump is not a valid CampusQuest dump` | `pg_dump` ran against the wrong or an empty database | check `DB_NAME` / `DB_USER` and that the app has been started once (migrations ran) |
| `docker compose ... no such service: db` | the compose file is not in this folder | run from the repository root |

## 5. Not covered here

- Replay-cache warming: `scripts/warm_replay_cache.py` (M1 writes it, as decided on 2026-11-29; inputs from `data/demo/inputs/`). It must run after the prompts are frozen, before the final dump.
- The `v1.0` tag and the final checklist (planning 04 §8).
- Windows without Git Bash / WSL: `make` is not available. The plain-command equivalents belong in the README "Make shortcuts" section; check that they match the targets above (the validation and the single transaction are new).
