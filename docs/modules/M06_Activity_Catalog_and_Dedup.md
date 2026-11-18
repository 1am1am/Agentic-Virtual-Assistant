# Module M06 — Activity Catalog, Duplicate Detection & Revisions

[Ghi chú bàn giao M6](../notes/m6-handoff-index.md)

| Item | Value |
|---|---|
| Owner | **M6** |
| Reviewer | M9 (pipeline and verification caller), M3 (dedup evaluation) |
| Requirements | CAT-01, CAT-02, CAT-03 (template summaries; LLM summary P1); data side of CAT-04/CAT-05 |
| Product AI features | Semantic duplicate detection (Gemini embeddings + fuzzy + weighted similarity); P1: LLM "what changed" sentence |
| Package | `app/modules/catalog/`, `data/config/dedup.yaml`, `prompts/change_summary/` (P1), templates `catalog/*`, `components/activity_card.html` |

**Project context.** CampusQuest Assistant (Python, FastAPI, PostgreSQL + pgvector, Gemini; localhost) builds one **shared** catalog of HCMUS activities from announcements submitted by students. The same event is often announced in several places with different titles. There is no moderator: the catalog never asks people questions itself — it returns outcomes that the verification module (M9) turns into questions for the submitter, and it exposes functions to apply their answers. Every field records whether its value came from the AI or a user.

## 1. Purpose
Own activity records: create or merge them from extraction output, detect duplicates without merging unrelated activities, apply field-level updates with history and value sources, emit change events, and provide search, the catalog page and the activity page shell.

## 2. Scope and responsibilities
- `upsert_from_extraction`: dedup decision → create (published or pending) / merge / report conflicts.
- Embeddings of `title — summary` (`task="similarity"`).
- Merge policy (spec §6.6.5) including **user-sourced field protection**, revisions with `value_source`, significant / ĐRL-relevant classification, events.
- `create_manual_activity` for the "Đây là hoạt động" form (all fields user-sourced, duplicate check still runs).
- Apply functions for user answers: `publish_activity`, `merge_into`, `apply_user_changes`, `set_cancelled`, `reject_activity`.
- Visibility: pending activities only to their submitter.
- `link_source` and `find_by_canonical_url` for M9; `dedup_features` for M3. URLs are canonicalized only with `app.core.urls.canonicalize_url`.
- Search and filters (CAT-01), catalog page, activity page shell, revision history partial, field source labels ("AI trích xuất" / "Người dùng xác nhận").
- Change summary: template in P0 ("Cập nhật: {field_vi} đổi từ {old} sang {new}."); LLM sentence in P1 (flag).

## 3. Inputs and outputs
| Input | Output |
|---|---|
| `NormalizedActivity` + raw id + submitter + URL | `UpsertOutcome`; rows in `activities`, `activity_sessions`, `activity_source_links`, `activity_revisions` |
| User answers via M9 (`ActivityEdit`, choices) | Published / merged / rejected activities, revisions, events |
| Search query | `Page[ActivitySummaryDTO]` |

## 4. Data structures
Tables: `activities`, `activity_sessions`, `activity_source_links`, `activity_revisions`. DTOs: `ActivityDTO`, `ActivitySummaryDTO`, `ActivityEdit`, `ActivitySearchQuery`, `UpsertOutcome`, `FieldConflict`, `SimilarityBreakdown`, `RevisionDTO`. Internal: `DedupFeatures`, `MergePlan(apply: dict, conflicts: list[FieldConflict], cancellation_conflict: bool)`.

`data/config/dedup.yaml`:
```yaml
weights: {semantic: 0.35, fuzzy_title: 0.15, date: 0.20, organizer: 0.10, location: 0.10, url: 0.10}
thresholds: {same: 0.85, possible: 0.65}
blocking: {date_window_days: 7, unknown_date_created_within_days: 30, organizer_fuzzy: 85, max_candidates: 20}
```

## 5. APIs and interfaces
Doc 03 §4.4 (binding). `ActivitySummaryDTO.overall_basis` comes from the view `activity_drl_filter`; the catalog never calls M5 (ADR-14). Routes: `/activities`, `/activities/{id}` (shell including `/partials/drl-panel/{id}` M5, `/partials/for-me/{id}` M7, `/partials/track-button/{id}` M8, `/partials/conflict/{id}` M8, `/partials/feedback/{id}` M9, `/partials/revisions/{id}` M6).

## 6. Dependencies
| Needs | From | When | If late |
|---|---|---|---|
| Contracts | M1 | Day 3 | — |
| `embed_texts` | M1 | Day 3 | Fuzzy-only mode (more `possible`) |
| Dup pairs | M3 | Day 7 | Own pairs |
| View `activity_drl_filter` (filters and `overall_basis` badge) | M5 | Day 6 | No badge / no category filter |

## 7. Main processing flows
**Upsert:**
1. Canonicalize URL with `core.urls.canonicalize_url`; compute embedding (failure → `None`).
2. Candidates: published activities + the **same submitter's** pending ones, by blocking (doc 02 §9).
3. `similarity` + `decide` (spec §6.6.4): same URL + compatible dates, or total ≥ 0.85 with date score 1 → SAME; 0.65–0.85, or ≥ 0.85 with date < 1 → POSSIBLE; else DIFFERENT; known dates > 1 day apart → never SAME.
4. Best candidate:
   - **SAME** → `merge_plan` (step 5) → apply non-conflicting values (source `ai`) + source link + one revision → `ActivityChanged` if anything changed; return conflicts.
   - **POSSIBLE** → create the new activity as `pending_confirmation`, `candidate_activity_id` set, `needs_user_confirmation=true`.
   - **DIFFERENT / none** → create; `pending_confirmation` if `activity.needs_user_confirmation`, else `published` (+ `ActivityPublished`). All fields start with source `ai`.
5. **Merge plan per field:** existing null → fill; new null → keep; equal → nothing; different → same canonical URL re-fetched → overwrite (even user-sourced, reason `refetch`); different source → `FieldConflict` (not applied). Cancellation notice: same URL → `set_cancelled`; different source → `cancellation_conflict=true`.
6. Return `UpsertOutcome`.

**Apply user answers (called by M9 only after it checked the user may act):**
- `publish_activity`: apply `edit` (source `user`), mark `confirmed_fields` as `user`, clear `uncertain_fields`, set `confirmed_by/at`, status `published`, revision reason `user_confirmation` if values changed, `ActivityPublished`.
- `merge_into`: move source links from the pending activity; apply chosen "new" values (source `user`); pending → `rejected` (`merged`, `merged_into_id`); `ActivityMerged` (+ `ActivityChanged`).
- `apply_user_changes`: one revision (source `user`, given reason; `actor_user_id=None` only for report auto-apply); `ActivityChanged` if significant/ĐRL-relevant changes.
- `set_cancelled`, `reject_activity` as named.

**Significant / ĐRL-relevant fields:** doc 03 §3.4. Revisions always record `changed_by`; the UI shows "Người dùng cập nhật" or "Cập nhật từ nguồn mới", never a user's name.

**Search:** SQL filters + trigram/`ILIKE` on title, summary, organizer; category/basis via `activity_drl_filter`; past and cancelled hidden by default; only `published`/`cancelled` listed.

## 8. Error handling and edge cases
- Weekly seminar, same title, different dates → DIFFERENT.
- Same event, different titles → likely POSSIBLE → submitter decides.
- Merging into a tracked activity → `ActivityMerged` lets M8 move participations; the pending one kept as `rejected` for history.
- Concurrent submissions of the same new event → advisory lock on hash(canonical URL or normalized title + date) during upsert.
- Someone else's pending activity requested → `NotFoundError`.
- `publish_activity` on a non-pending activity → `INVALID_STATE` (`InvalidStateError`).

## 9. Testing requirements
- Pure: `similarity`, `decide` (all branches, boundaries), `merge_plan` table (incl. user-sourced protection and same-URL overwrite), significant classification, URL canonicalization.
- Integration (fake LLM, controlled embeddings): create published/pending, SAME merge, POSSIBLE, conflicts returned not applied, cancellation (same URL vs different source), apply functions, events after commit, visibility of pending.
- Dedup eval on M3 pairs: 0 false SAME, ≥ 80% recall of SAME/POSSIBLE.

## 10. Files / components
`app/modules/catalog/{service,dedup,merge,fields,search,summary,events,web}.py`, `app/models/catalog.py`, `data/config/dedup.yaml`, `prompts/change_summary/v1.md` (P1), templates `catalog/{list,detail,revisions}.html`, `components/{activity_card,field_source_label}.html`, tests.

## 11. Acceptance criteria
CAT-01, CAT-02, CAT-03 rows (spec §6.8.3) and the data side of CAT-04 (pending not public; confirmed fields labelled); dedup thresholds (§6.8.2); S6, S7; catalog list ≤ 1.5 s p95 with 2,000 activities.

## 12. AI coding assistant handoff
**Your task:** implement catalog, dedup, merge policy, revisions, apply functions and catalog pages above.
**You may modify:** files in §10 and their tests; `dedup.yaml` values (record tuning in the PR).
**You must not modify:** contracts, other modules' tables, extraction logic, verification UI/tasks (M9), ĐRL evaluation.
**Hard rules:** never auto-merge on title alone; never overwrite a non-null value with null; never overwrite a user-sourced value except by a user action or same-URL re-fetch; every change is a revision; events only after commit; pending activities only visible to their submitter; P1 change-summary prompt receives public fields only.
**Definition of done:** §11 passes; `run_eval.py --suite dedup` report attached.
