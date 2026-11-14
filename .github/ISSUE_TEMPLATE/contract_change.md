---
name: Contract change
about: Change a DTO, enum, event, public function or table shared between modules (docs/03 §10)
title: "Contract change: <what>"
labels: contract-change
---

## What changes
<!-- DTO / enum / event / function signature / table; exact before and after -->

## Why

## Affected modules and owners
<!-- every module that imports the changed type or calls the function -->

## Type
- [ ] Additive (new optional field, new function, new enum member) — M1 approves
- [ ] Breaking (rename, removal, type change) — M1 + every affected owner; after D7 a team decision

## Checklist for the PR
- [ ] Only `app/contracts/`, `docs/03_API_and_Integration_Contracts.md` (and a migration + `docs/02` if a table changes)
- [ ] `CONTRACTS_VERSION` bumped and `CHANGELOG.md` updated
- [ ] `tests/contract/signatures.txt` updated
- [ ] `docs/handoff/Module_IO_Rules.md` updated if a rule or a module card changes
