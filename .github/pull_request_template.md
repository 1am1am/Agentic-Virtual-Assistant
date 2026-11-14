## Task
Task ID (e.g. T9.5):

## What and why

## Tests run

## Screenshots (UI changes)

## Checklist
- [ ] Contracts changed? Y/N (if Y: link the approved change request)
- [ ] Prompt changed? Y/N (if Y: attach the eval report)
- [ ] Personal or calendar data sent to the LLM? **must be N**
- [ ] Follows the module doc and rules/03 signatures; imports other modules only via `service.py` / `app/contracts`
- [ ] Every user-owned query filters by `user_id`; pending activities only for their submitter
- [ ] Unknown values are `None`; times timezone-aware, stored in UTC
- [ ] Templates autoescaped; labels per Frontend doc §5
- [ ] I can explain every line (DEV-04); unfamiliar library calls checked against the docs (DEV-07)

## AI assistant used and for what (DEV-09)
