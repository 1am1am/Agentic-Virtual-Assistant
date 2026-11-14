# Module M09 — Ingestion Pipeline, User Verification & Reports

| Item | Value |
|---|---|
| Owner | **M9** |
| Reviewer | M6 (catalog apply functions), M1 (SSRF/security), M2 (uncertainty codes) |
| Requirements | ING-01, ING-02, CAT-04, CAT-05 (P0); ING-04 poster (P1) |
| Product AI features | None of its own in P0 (orchestrates M2's extraction). P1: poster transcription (Gemini multimodal) |
| Packages | `app/modules/ingestion/`, `app/modules/verification/`, `data/config/{ingestion,verification}.yaml`, `data/vocab/report_fields.yaml`, `prompts/poster/` (P1), templates `ingestion/*`, `verification/*`, `components/{feedback_panel,open_tasks}.html` |

**Project context.** CampusQuest Assistant (Python, FastAPI, PostgreSQL, Gemini; localhost) collects HCMUS activity announcements and turns them into structured activities with ĐRL (Điểm Rèn Luyện) estimates. There is **no moderator team**: when the AI is unsure, the **submitting user** checks and confirms; any user can report wrong information. This module is the entry point (text, URL; P1 poster), runs the pipeline (save → extraction M2 → catalog M6), and owns all questions asked to users (verification tasks) and user reports.

## 1. Purpose
Accept announcements safely, never lose input, run the pipeline in the background with clear outcomes, and replace moderator review with a simple, honest confirmation screen and a report mechanism.

## 2. Scope and responsibilities
**Ingestion (P0):** `/submit` (tabs: Dán nội dung / Đường dẫn / Ảnh poster P1), `/submissions/{id}` with HTMX polling, length limits, content-hash reuse, URL fetcher with SSRF guard, robots.txt, unsupported domains, main-content extraction, publish-date detection, pipeline orchestration, retry, manual form ("Đây là hoạt động"), re-fetch ("Kiểm tra cập nhật"), Week-1 source feasibility note.

**Verification (P0, CAT-04):** create tasks from pipeline outcomes; confirmation screen per pending activity: original text on the left, extracted fields on the right, uncertain fields highlighted with reasons, field source labels; actions *Đúng*, *Sửa*, *Không phải hoạt động*, *Cùng hoạt động với…*, *Khác hoạt động*; conflicting-update screen (existing vs new value per field); open-tasks list and home banner; expiry after 14 days; submitter edit of a published activity.

**Reports (P0, CAT-05):** "Báo sai thông tin" (field + optional correct value) and "Thông tin đúng" on every published activity; threshold 2 distinct users → banner + `report_received` notification + `report_resolution` task; resolution page (accept with an edit form pre-filled with the suggestion / keep).

**Poster (P1):** upload (≤ 5 MB, magic bytes), Gemini transcription (`purpose="poster"`), user edits transcription, normal text flow; image not stored.

## 3. Inputs and outputs
| Input | Output |
|---|---|
| Text / URL / image | `raw_announcements`, `SubmissionDTO`, pipeline outcomes |
| Pipeline outcomes from M6 | `verification_tasks`, `verification_needed` notifications |
| Confirmation / report forms | Catalog apply calls, tasks answered, `activity_feedback` rows |

## 4. Data structures
Tables: `raw_announcements`, `verification_tasks`, `activity_feedback`. DTOs: doc 03 §3.3, §3.5. `FetchResult(status, text, final_url, published_date, error_vi)`.

`data/config/ingestion.yaml`: unsupported domains (facebook.com, fb.com, zalo.me, messenger.com, instagram.com, tiktok.com, discord.com), limits (text 30–20,000 chars; fetched ≥ 100; 10 s; 2 MB; 3 redirects), user agent "CampusQuestBot/1.0 (university course project)".
`data/config/verification.yaml`: `{task_expiry_days: 14, report_threshold_users: 2, auto_apply_when_submitter_deleted: true, auto_apply_fields: [title, organizer, location, registration_url]}`.
`data/vocab/report_fields.yaml`: keys are `ActivityField` values (v1.3): `title`, `start`, `location`, `format`, `registration_deadline`, `registration_url`, `explicit_drl`, `eligibility`. Labels come from `data/vocab/activity_fields.yaml`. No free "Khác" entry.

## 5. APIs and interfaces
Doc 03 §4.2 and §4.5. Exposes `list_reported_activity_ids` for M7's mandatory warning. Routes: see doc 03 §8 (M9 rows).

## 6. Dependencies
| Needs | From | When | If late |
|---|---|---|---|
| Auth, background tasks | M1 | Day 3 | — |
| `extract()` | M2 | Day 3 stub / Day 5 | Fixture result |
| `upsert_from_extraction`, apply functions, `link_source`, `find_by_canonical_url` | M6 | Day 3 stub / Day 6 | Stubs |
| `notify` | M4 | Day 6 | Stub that logs |
| Guardrails | M3 | Day 4 | Local trivial version |

## 7. Main processing flows
**Submit text:** validate length → normalize → hash → if a `done` raw with the same hash has `extraction_prompt_version == extraction.current_prompt_version()` → new raw with outcome `reused_previous`, linked to the same activities with `catalog.link_source` → else save (`received`), commit, schedule pipeline → redirect to status page.

**Submit URL:** canonicalize (`core.urls.canonicalize_url`) → unsupported domain → message "Trang này (Facebook/Zalo/…) không hỗ trợ đọc tự động. Hãy dán nội dung thông báo." + text form pre-filled → SSRF check (resolve DNS; block private, loopback, link-local, reserved, multicast IPv4/IPv6; ports 80/443; re-check every redirect) → robots.txt → GET with limits, HTML/text only → trafilatura (BeautifulSoup fallback) → < 100 chars → failed ("Trang yêu cầu đăng nhập hoặc không có nội dung đọc được") → save raw → schedule pipeline. URL already in the catalog (`catalog.find_by_canonical_url`) → show the activity + "Kiểm tra cập nhật".

**Pipeline (`process_raw_announcement`, background, own session, idempotent):** `processing` → `extract()` → `not_activity` → outcome + "Đây là hoạt động" link → `failed/invalid` → outcome + retry → for each activity: `upsert_from_extraction(submitter=raw.submitted_by)` → map:

| UpsertOutcome | Tasks created (for the submitter) | PipelineOutcome |
|---|---|---|
| created, published | — | `created_published` |
| created, pending (uncertain) | `uncertain_fields` | `needs_confirmation` |
| POSSIBLE | `possible_duplicate` (+ `uncertain_fields` if any) | `needs_confirmation` |
| SAME, no conflicts | — | `merged` ("Hoạt động này đã có") |
| SAME with conflicts / cancellation conflict | `conflicting_update` | `merged_needs_confirmation` |

Each activity runs in its own SAVEPOINT: an exception in one activity becomes a `failed` outcome for it only. `raw.status=done` when at least one activity was handled, else `failed` with a retry button. Store `ExtractionResult.prompt_version` in `raw_announcements.extraction_prompt_version`.

**Manual form (`/activities/new?from={raw_id}`):** shown after "Đây là hoạt động" (non-activity verdict) or a failed extraction; pre-filled with anything extracted; title and start date required → `catalog.create_manual_activity` → published, or a `possible_duplicate` task if the catalog finds a candidate.

**Confirmation screen (`/confirm/{activity_id}`):** loads `ConfirmationView` (only the submitter). Sections in order: (1) duplicate question if open — candidate shown side by side: *Cùng hoạt động* / *Khác hoạt động*; (2) edit form with every field, uncertain ones highlighted + reason, each with "Đúng" checkbox; (3) *Không phải hoạt động* button. `submit_confirmation`:
- `is_activity=false` → `reject_activity(not_activity)`; tasks answered.
- `duplicate_choice="same"` → `merge_into(field_choices)` (conflicting fields shown as existing vs new radio buttons); tasks answered.
- otherwise → every highlighted field must be confirmed or edited (else 422 "Vui lòng kiểm tra các mục được tô sáng") → `publish_activity(edit, confirmed_fields)`; tasks answered.

**Conflicting update (`/confirm/{activity_id}` for a published activity):** per conflict show existing vs new + source text; user chooses; chosen "new" values → `apply_user_changes(conflict_resolution)`; cancellation chosen → `set_cancelled`; task answered.

**Reports:** `submit_feedback` → reject if the user is the submitter, or duplicate (`DUPLICATE_FEEDBACK`) → if ≥ 2 distinct users report the same open field → create `report_resolution` task (payload: field + grouped suggestions) + `report_received` notification to the submitter (once per field). `answer_report`: accept → `apply_user_changes(report_correction)` with the submitter's edit; feedback for that field → `applied` (banner disappears); keep → feedback → `kept` (banner stays with the count and "Người đăng đã kiểm tra và giữ nguyên"). Submitter deleted → when two reports suggest the same normalized value for an `auto_apply_fields` field, apply it automatically (source `user`, reason `report_correction`, `actor_user_id=None`); otherwise the banner stays [R].

**Feedback panel (`/partials/feedback/{id}`):** banner if `show_banner`; "3 người xác nhận đúng"; buttons hidden for the submitter and for fields the viewer already reported.

**Expiry job (hourly + start-up):** open tasks past `expires_at` → `expired`; `uncertain_fields`/`possible_duplicate` → `reject_activity(expired)`; `conflicting_update` → existing values kept; `report_resolution` → banner stays.

## 8. Error handling and edge cases
- Redirect to a login page → login wall → failed with manual fallback.
- Same URL submitted again → existing activity + "Kiểm tra cập nhật" (re-fetch → same-URL policy, no tasks).
- User leaves the confirmation screen → activity stays pending, visible only to them; home banner "Bạn có N hoạt động cần kiểm tra".
- Activity merged while a task is open → `ActivityMerged` handler closes tasks of the merged-away activity.
- Report on a cancelled or past activity → allowed (history accuracy).
- Poster with people → transcribe text only, never describe people (P1).

## 9. Testing requirements
- Unit: SSRF guard (127.0.0.1, 10.x, 192.168.x, 169.254.169.254, `[::1]`, redirect to private IP, `file://`, port 8080), unsupported domains, length limits, hash reuse, outcome → task mapping table, report threshold, confirmation validation.
- Fetcher tests with `respx` (article, login wall, robots disallow, oversized, timeout).
- Integration (fake LLM, real M6): text → published; uncertain → pending → confirm → published with "Người dùng xác nhận"; possible → same → merged; conflicting update → task → choose new → revision + tracker notification; two reports → banner + task → accept → revision; expiry after 14 days (frozen clock).
- Authz: another user's confirmation/report pages → 404.

## 10. Files / components
`app/modules/ingestion/{service,pipeline,fetcher,ssrf,content,poster,web}.py`, `app/modules/verification/{service,tasks,feedback,forms,jobs,handlers,web}.py`, `app/models/{ingestion,verification}.py`, `data/config/{ingestion,verification}.yaml`, `data/vocab/report_fields.yaml`, `prompts/poster/v1.md` (P1), templates `ingestion/{submit,submission,status_partial,manual_form}.html`, `verification/{confirm,conflict,report_resolution,tasks}.html`, `components/{feedback_panel,open_tasks,activity_form}.html`, tests.

## 11. Acceptance criteria
- ING-01, ING-02, CAT-04, CAT-05 rows (spec §6.8.3); MVP script steps 2–5 and 7 (report part); S6 (submitter decides), S7.
- Status page updates without reload; URL outcome within 30 s p90.
- Confirmation screen usable in ≤ 1 minute for a typical uncertain announcement (hallway test with 2 non-team students).
- Source feasibility note `docs/notes/sources.md` (3 URLs, method, robots/terms, result) in Week 1.
- (P1) 5 real posters transcribed and extracted.

## 12. AI coding assistant handoff
**Your task:** implement ingestion, pipeline, verification tasks, confirmation and report screens above; poster behind `FEATURE_POSTER`.
**You may modify:** files in §10 and their tests; `data/config/{ingestion,verification}.yaml`; `data/vocab/report_fields.yaml`.
**You must not modify:** extraction (M2), catalog internals (M6 — call its apply functions), notifications storage (M4), contracts, gateway.
**Hard rules:** never bypass logins, CAPTCHAs or robots.txt; no social-media scraping; SSRF guard on every server-side fetch; raw input saved before any LLM call; only the submitter can confirm, edit or resolve their activity; uncertain fields are never published without the submitter's confirmation; never show reporters' or submitters' identities to other users.
**Definition of done:** §11 passes; SSRF test list and screenshots of the confirmation and report screens in the PR.
