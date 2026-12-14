# Module M08 — Profile, Schedule, Conflicts & Activity Tracker

| Item | Value |
|---|---|
| Owner | **M8** |
| Reviewer | M7 (conflicts consumer, calendar), M5 (score hooks), M4 (notifications) |
| Requirements | PRO-01, PRO-04, PRO-05 (P0 note/link; P1 file), PRO-06 (P1), REC-02, TRK-01, TRK-03 (scheduling), TRK-04 (recipients) |
| Product AI features | None in P0 (deterministic conflict detection). P1: timetable parsing from pasted text (Gemini) |
| Package | `app/modules/profile/`, `app/modules/tracker/`, `prompts/timetable/` (P1), templates `onboarding/*`, `profile/*`, `tracker/*`, `components/{track_button,conflict_badge}.html` |

**Project context.** CampusQuest Assistant (Python, FastAPI, PostgreSQL, Gemini; localhost) helps HCMUS students plan activities that give ĐRL (Điểm Rèn Luyện). Students record their profile and class schedule (manually, or by connecting Google Calendar — owned by M7), track activities through a lifecycle and get reminders. Profiles, schedules and calendar data are **personal: never sent to an LLM** (only the P1 pasted timetable, with a warning, not stored).

## 1. Purpose
Own the student profile, terms, manual busy slots, the merged view of busy time, conflict detection, onboarding, the participation lifecycle, reminder scheduling and change-notification recipients.

## 2. Scope and responsibilities
- Profile, terms (seeded current term), manual busy slots (weekly + one-off), `/profile`.
- Onboarding wizard: step 1 profile; step 2 embeds M5's score form; step 3 schedule = M7's "Kết nối Google Calendar" button + preview, and/or manual weekly slots.
- `get_busy_intervals`: manual + Google (via `calendar.list_busy_intervals`) + other planned/registered sessions; self-conflict rule (ADR-12). Returns `Interval` with `kind` (`class`, `busy`, `google`, `activity`). `profile` reads the `participations` table directly (same owner) and never imports `tracker`.
- `detect_conflict` (pure) and `check_conflict`; conflict partial for the activity page.
- Participation state machine (spec §6.6.9), session selection, role, evidence note/link, `/tracker`, Track button partial; includes M7's add-to-calendar partial from `planned` onward.
- Calls `drl.sync_participation_scores(snapshot)` after every transition (same transaction, ADR-15).
- Reminder scheduling via M4's `notify`/`cancel_pending`; event handlers for changed / cancelled / merged activities.
- Publishes `UserContextChanged` after profile, slot or participation changes (the recommendation cache listens).
- P1: timetable parsing (`FEATURE_TIMETABLE_PARSE`), evidence upload (`FEATURE_EVIDENCE_UPLOAD`).

## 3. Inputs and outputs
| Input | Output |
|---|---|
| Profile/onboarding/slot forms; pasted timetable (P1) | `student_profiles`, `busy_slots` |
| Track/transition actions | `participations`, M5 score sync, scheduled notifications |
| Events from M6 | `activity_changed` notifications, moved participations |
| `ActivityDTO` + busy intervals | `ConflictResult` |

## 4. Data structures
Tables: `terms`, `student_profiles`, `busy_slots`, `participations`, `evidence`. DTOs: doc 03 §3.7, §3.10. `data/config/reminders.yaml`: `{deadline_before_hours: [24], start_before_hours: [24, 2], time_unknown_after_days: 3}`.

| From | Allowed to |
|---|---|
| interested | planned, registered\*, attended\*\*, withdrawn |
| planned | interested (rút khỏi kế hoạch), registered, attended\*\*\*, missed\*\*\*, withdrawn |
| registered | interested (rút khỏi kế hoạch), attended\*\*\*, missed\*\*\*, withdrawn |
| attended | confirmed, not_awarded, missed (sửa kết quả) |
| withdrawn | planned (chỉ khi hoạt động chưa kết thúc) |
| missed | attended (sửa kết quả), planned (chỉ khi hoạt động chưa kết thúc) |
| confirmed / not_awarded | — (điểm chính thức chỉnh sửa trên bảng điểm ĐRL, M5) |

\* `interested → registered` bị chặn nếu hoạt động đã hủy hoặc đang tạm hoãn; vẫn áp dụng yêu cầu chọn buổi bắt buộc (`specific_sessions`).
\*\* `interested → attended` chỉ cho phép khi hoạt động đã kết thúc (ghi nhận tham gia trong quá khứ mà không mời lên kế hoạch tương lai).
\*\*\* `planned/registered → attended/missed` yêu cầu hoạt động đã có ngày bắt đầu hợp lệ và thời điểm hiện tại đã qua giờ bắt đầu của buổi đã chọn (hoặc của hoạt động). Rút khỏi kế hoạch (`planned/registered → interested`) giữ hoạt động trong danh sách theo dõi, gỡ sự kiện lịch tự đồng bộ & điểm tiềm năng và không hủy đăng ký với ban tổ chức; bấm bỏ bookmark mới chuyển sang `withdrawn`.

## 5. APIs and interfaces
Doc 03 §4.8 and §4.11. `resolve_term(user)` decides the term for every module. Routes: `/onboarding`, `POST /onboarding/{step}`, `/profile`, `POST /profile/busy-slots`, `POST /profile/busy-slots/{id}/delete`, `/tracker`, `POST /tracker/track/{activity_id}`, `POST /tracker/{pid}/transition`, `POST /tracker/{pid}/evidence`, `/partials/track-button/{activity_id}`, `/partials/conflict/{activity_id}`; P1 `/profile/timetable/parse|confirm`.

## 6. Dependencies
| Needs | From | When | If late |
|---|---|---|---|
| Auth, events, scheduler | M1 | Day 3 | — |
| `get_activity` | M6 | Day 3 stub | Fixtures |
| `list_busy_intervals` | M7 | Day 3 stub / Day 8 real | Returns `[]` |
| `sync_participation_scores`; score form partial | M5 | Day 6 | No-op stub; placeholder |
| `notify`, `cancel_pending` | M4 | Day 6 | Stubs that log |
| Add-to-calendar partial | M7 | Day 8 | Hidden |
| Calendar auto-sync (Plan 6) | M7 `calendar_service.reconcile/remove_activity_events` via `tracker/integrations.py` only | P6.4 | When automatic sync is on the manual Google link is hidden ("Đã tự đồng bộ"); `service.resync_calendar_events` backfills on enable, `resync_calendar_for_activity` follows organizer changes; handlers write desired state only, the push job calls Google |

## 7. Main processing flows
**Busy intervals:** expand weekly slots for each date in [start, end] ∩ term dates (local → UTC); add one-off slots (label "Lịch học: …" / "Lịch bận: …"); add Google intervals (label "Lịch Google"); add sessions (or overall range when no sessions and both times known) of the user's `planned`/`registered` participations except `exclude_activity` (kind `activity`, shown "Hoạt động khác: …"); drop Google intervals whose start and end are within ±5 min of a session of `exclude_activity`.

**Conflict detection (pure, spec §6.6.7):**
1. Options by attendance: `all_sessions` → [all sessions] (or overall range if no sessions and times known); `any_one_session` → each session; `specific_sessions` → selected sessions else each; `unknown` → each session (result capped at `partial`).
2. An option is timed if every session has a start time and an end (missing end → start + 2 h, noted).
3. No timed option → `unknown` ("Chưa rõ thời gian nên chưa kiểm tra được trùng lịch").
4. Overlap is half-open. All options conflict → `conflict`; some → `partial` (feasible sessions listed); none → `no_conflict`. `conflicts_with` lists labels (e.g. "Lịch Google").
5. Multi-day ranges never block whole days unless the option is one timed continuous range.

**Transition:** owner check → allowed + timing → apply (sessions required for `specific_sessions` when planning) → history → `drl.sync_participation_scores(snapshot)` (new status, role, evaluation at planning, official points) → reminders: (re)schedule on planned/registered/session change, `cancel_pending` on withdrawn/missed/attended → return DTO with `allowed_transitions` and fresh conflict.

**Reminder scheduling:** deadline −24 h (interested/planned); each selected session −24 h and −2 h (planned/registered); time unknown → one `time_unknown` note +3 days after planning. M4 builds the dedupe key from the payload (`session_id`) and `due_at`; payload includes `activity_end_at` (used by M4's start-up catch-up). Only future `due_at` values are created.

**Handlers:** `ActivityChanged(significant)` → for each planned/registered user except the actor: `activity_changed` with old → new values and "Hãy cập nhật sự kiện trong Google Calendar của bạn nếu đã thêm" → reschedule reminders. `ActivityCancelled` → notify + cancel reminders. `ActivityMerged` → move participations (keep the more advanced status if duplicated).

## 8. Error handling and edge cases
- Overnight slot → validation error; slot outside term → ignored in expansion.
- Activity cancelled → participations unchanged; notification asks the user to withdraw.
- Calendar not connected or expired → manual slots only; conflict message adds "(chưa có lịch Google)".
- All comparisons use `timeutil.now()`.
- Many changes at once → one notification per revision (payload carries `revision_id`, which M4 uses in the dedupe key).

## 9. Testing requirements
- Pure `detect_conflict`: REC-02 scenarios (a)–(e), S3, S4, S9, boundary (end == start not overlapping), missing end, self-conflict exclusion.
- State machine table test (all allowed and disallowed transitions).
- Reminder scheduling with frozen clock (TRK-03); handler recipients only planned/registered (TRK-04); merge moves participations.
- Authz on `/profile`, `/tracker`, transitions.
- P1: 3 fixture timetables (fake LLM) + 1 real check.

## 10. Files / components
`app/modules/profile/{service,schedule,conflicts,onboarding,timetable,web}.py`, `app/modules/tracker/{service,state_machine,reminders,handlers,evidence,web}.py`, `app/models/{profile,tracker}.py`, `prompts/timetable/v1.md` (P1), `data/config/reminders.yaml`, templates `onboarding/{step1,step3}.html`, `profile/*.html`, `tracker/*.html`, `components/{track_button,conflict_badge}.html`, tests.

## 11. Acceptance criteria
PRO-01, PRO-04, REC-02, TRK-01, TRK-03 (scheduling), TRK-04 rows; S3, S4, S9; onboarding completable in < 3 minutes (with or without Google); tracker shows allowed actions only; no LLM call contains profile, slot or calendar data (privacy suite).

## 12. AI coding assistant handoff
**Your task:** implement profile, schedule, busy-interval merge, conflict detection, onboarding, tracker, reminder scheduling and handlers above (timetable parsing and file evidence behind flags).
**You may modify:** files in §10 and their tests; `data/config/reminders.yaml`; review `data/vocab/campuses.yaml` and `faculties.yaml`.
**You must not modify:** score math (call M5), notification storage/delivery (M4), Google Calendar code (M7), activity data (M6), contracts, schema.
**Hard rules:** never report "conflict" when times are unknown; status changes only through `transition`; "attended" never means officially confirmed; personal and calendar data never go to the LLM.
**Definition of done:** §11 passes; conflict scenario table in the PR description.
