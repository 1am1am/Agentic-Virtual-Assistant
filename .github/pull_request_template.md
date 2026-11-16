## Task
Task ID (e.g. T9.5) and issue link:

## What and why

## Tests run

## Screenshots (UI changes)

## Checklist
- [ ] Commit messages follow `type(scope): Tx.y summary`
- [ ] Contracts changed? Y/N (if Y: link the approved "Contract change" issue)
- [ ] Dependency added or changed? Y/N (if Y: approved by M1; only M1 edits `pyproject.toml` / `uv.lock`)
- [ ] Prompt changed? Y/N (if Y: attach the eval report)
- [ ] Personal or calendar data sent to the LLM? **must be N**
- [ ] Follows the module doc and docs/03 signatures; imports other modules only via `service.py` / `app/contracts`
- [ ] Every user-owned query filters by `user_id`; pending activities only for their submitter
- [ ] Unknown values are `None`; times timezone-aware, stored in UTC
- [ ] Templates autoescaped; labels per Frontend doc §5
- [ ] I/O checklist in `docs/handoff/Module_IO_Rules.md` §18 passes
- [ ] I can explain every line (DEV-04); unfamiliar library calls checked against the docs (DEV-07)

## AI assistant used and for what (DEV-09)
