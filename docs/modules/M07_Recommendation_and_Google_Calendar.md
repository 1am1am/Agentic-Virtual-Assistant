# Module M07 — Recommendation & Google Calendar

| Item | Value |
|---|---|
| Owner | **M7** |
| Reviewer | M5 (useful gain), M8 (conflicts, busy intervals), M1 (OAuth security) |
| Requirements | REC-01, REC-03, REC-04, REC-05 (P1); CAL-01, CAL-02; MAP-01 and CAL-03 are P2 (not planned) |
| Product AI features | None in P0 (deterministic, explainable ranking). P1: embedding-based interest matching (REC-05) |
| Packages | `app/modules/recommendation/`, `app/modules/calendar/`, `data/config/ranking.yaml`, templates `recommendation/*`, `calendar/*`, `components/{for_me_box,add_to_calendar}.html` |

**Project context.** CampusQuest Assistant (Python, FastAPI, PostgreSQL, Gemini; localhost) helps HCMUS students reach their ĐRL target (Điểm Rèn Luyện: 5 categories with maxima, total ≤ 100). This module owns **personalization**: (1) ranking published activities for one student with explanations, using only local computation on personal data; (2) the **Google Calendar** integration — importing busy times (free/busy only) for conflict checks and offering "Thêm vào Google Calendar" for tracked activities. No personal or calendar data is ever sent to the LLM.

## 1. Purpose
Return a ranked, explained list of activities that best close the student's ĐRL gap without schedule conflicts, let the student correct the system (hide, not interested), connect Google Calendar safely, and let the student put tracked activities into Google Calendar with one click.

## 2. Scope and responsibilities
**Recommendation**
- Eligibility (pure); ranking pipeline (hard filters → components → weighted score → reasons/warnings); templates; home page, `/recommendations`, "Dành cho bạn" box; hide / not interested; per-user cache (60 s, cleared on `UserContextChanged`); scenario suite (10 synthetic students).
- P1: interest embeddings (weight in config).

**Google Calendar**
- Google Cloud project setup in testing mode (Day 1–2): OAuth consent screen, Web client with redirect `http://localhost:8000/calendar/oauth/callback`, all team/demo Google accounts as test users; client ID/secret shared via the password manager.
- Verify scopes and API calls with a smoke script (DEV-07).
- `google_client.py` (real + fake), OAuth with `state` + PKCE, Fernet-encrypted refresh token, free/busy sync (now → +60 days), optional calendar selection, start-up sync of stale connections, disconnect (revoke + delete), `/calendar/settings` page with preview of imported busy blocks (times only).
- CAL-01: `google_calendar_link` and `.ics` (pure), add-to-calendar partial for the tracker.

## 3. Inputs and outputs
| Input | Output |
|---|---|
| Profile, busy intervals (M8), score summary (M5), candidates (M6), evaluations (M5), participations (M8), hidden IDs, reported activity IDs (M9) | `RecommendationList` |
| User actions | `hidden_activities`; profile update via M8 |
| OAuth code; Google free/busy responses | `calendar_connections`, `calendar_busy_intervals` |
| Participation + activity | Google Calendar link, `.ics` |

## 4. Data structures
Tables: `hidden_activities`, `calendar_connections`, `calendar_busy_intervals`. DTOs: doc 03 §3.8–3.9.

`data/config/ranking.yaml`:
```yaml
weights: {drl: 0.35, preference: 0.20, schedule: 0.15, location: 0.10, urgency: 0.10, certainty: 0.10}
drl_points_for_full_score: 5
schedule_fit: {no_conflict: 1.0, partial: 0.6, unknown: 0.5, conflict: 0.0}
location_fit: {preferred_or_online: 1.0, other: 0.3, unknown: 0.5}
urgency: {full_within_days: 3, zero_after_days: 14, no_deadline: 0.3}
certainty: {explicit: 1.0, estimated_medium: 0.6, estimated_low: 0.4, unknown: 0.2}
preference: {no_interests_default: 0.5, format_bonus: 0.1, embedding_weight: 0.0}   # 0.4 when REC-05 is on
```

Settings: `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`, `CALENDAR_TOKEN_KEY`, `GOOGLE_CALENDAR_MODE=real|fake`, `PUBLIC_BASE_URL=http://localhost:8000`.

## 5. APIs and interfaces
Doc 03 §4.9, §4.10, §7. Pure ranking helpers: `components_for(...)`, `rank_score(...)`, `reasons(...)`. Routes: `/`, `/recommendations`, `/partials/for-me/{id}`, `POST /recommendations/hide`, `POST /recommendations/not-interested`, `/calendar` (month view), `/calendar/day/{date}`, `/calendar/busy/{date}`, `/calendar/modal/activity/{id}`, `/calendar/settings`, `POST /calendar/connect|sync|calendars|disconnect`, `/calendar/oauth/callback`, `/partials/add-to-calendar/{participation_id}`, `/activities/{id}/calendar.ics`.

## 6. Dependencies
| Needs | From | When | If late |
|---|---|---|---|
| `list_recommendable_activities`, `get_activities` | M6 | Day 3 stub / Day 5 | Fixtures |
| `get_current_evaluations`, `get_score_summary`, `compute_useful_gain` | M5 | Day 3 stub / Day 6 | Gain = explicit points only |
| `get_profile`, `get_busy_intervals`, `detect_conflict` | M8 | Day 3 stub / Day 5 | Conflict = unknown |
| `get_participation` (selected sessions) | M8 | Day 7 | Button per activity start |
| `list_reported_activity_ids` | M9 | Day 9 | No 'reported' warning |
| `encrypt_secret`, settings | M1 | Day 3 | — |
| Google Cloud project + test users | M7 (Day 1–2) | Day 2 | Fake mode; manual slots |

## 7. Main processing flows
**Recommendations:** load profile, term, summary, busy intervals [now, +60 d], participations, hidden → candidates minus tracked/hidden, filters → hard filters (ineligible, deadline passed, ended, cancelled) → batch evaluations → per activity: `detect_conflict` on the busy intervals loaded once (candidates exclude tracked activities, so no self-exclusion is needed), `compute_useful_gain`, components, score → target reached → drl weight to preference → sort (score desc, earlier start, id) → reasons (top 2–4) + mandatory warnings (conflict/partial, eligibility unknown, estimated/unknown ĐRL, year inferred, time unknown, **reported as possibly wrong** (from `verification.list_reported_activity_ids`)). Banner "Kết nối Google Calendar để kiểm tra trùng lịch chính xác hơn" if not connected.

**Reason templates (examples):** "Có thể giúp bạn thêm {min}–{max} điểm ở {category}, nơi bạn còn thiếu {remaining} điểm." · "{category} của bạn đã đạt tối đa nên hoạt động này không giúp tăng điểm." (warning) · "Không trùng lịch học và Google Calendar." · "Bạn có thể tham gia buổi {session}." · "Diễn ra tại {campus} — cơ sở bạn đã chọn." · "Phù hợp sở thích: {tags_vi}." · "Hạn đăng ký còn {days} ngày."

**Connect Google Calendar:**
1. `POST /calendar/connect` → `start_oauth` → state + PKCE verifier stored in the signed session → redirect to Google.
2. Callback: compare `state`; error/denied → message "Bạn chưa cấp quyền. Bạn vẫn có thể nhập lịch bận thủ công." → `exchange_code` → require a refresh token → encrypt and store, scopes, `calendar_ids=["primary"]` → `sync_busy_intervals` → redirect to `/calendar/settings` (or back to onboarding step 3).
3. Sync: refresh access token (in memory) → free/busy for selected calendars, now → +60 days, `timeZone=Asia/Ho_Chi_Minh` → delete + insert intervals in one transaction → `last_synced_at` → `UserContextChanged(reason="calendar")`.
4. `invalid_grant` (expired after ~7 days in testing mode, or revoked) → status `expired`, banner "Kết nối Google Calendar đã hết hạn — Kết nối lại"; keep old intervals but label them "có thể đã cũ".
5. Disconnect: revoke (best effort) → delete connection + intervals → `UserContextChanged(reason="calendar")`.

**Add to Google Calendar (CAL-01):** for each selected session (or the activity if no sessions) with a start time: `https://calendar.google.com/calendar/render?action=TEMPLATE&text=…&dates=<UTC start>/<UTC end>&location=…&details=…<activity URL>` (end missing → start + 2 h, noted in details); `.ics` with the same events (`icalendar`, UID = `<session id>@campusquest.local`). No start time → disabled with "Chưa rõ thời gian nên chưa thể thêm vào lịch". Available from `planned` onward.

**Reminders of synced events (Plan 7):** each CampusQuest event carries up to 5 popup reminders (`reminders.overrides`, never email). Default set: 1 week before, 1 day before, 06:30 on the same day, 1 hour before. A student may replace it at `/calendar/settings` ("Nhắc lịch": up to 5 rules, furthest 4 weeks; a rule is "X before the start" or "HH:MM, N days before"). The rules live in `calendar_connections.reminder_rules` (`NULL` = default; saving exactly the default set also stores `NULL`; disconnecting Google deletes the row, so reminders return to default). `reminder_rules.to_override_minutes` turns the rules into Google minutes per event; all-day events: "before X" with X ≥ 1 day remind at 09:00 that many whole days before, shorter ones are dropped, and a fixed-time rule on the same day is dropped. **Fallback to the defaults (Plan 7c):** a reminder exactly at the start (0 minutes) is kept; one after the start is dropped for that event only; duplicates by minutes are merged (a 07:30 start gives `[10080, 1440, 60]`); when every custom reminder of an event is dropped, the default rules are used for that event (`reminder_rules.resolve_override_minutes` returns `used_default`; for all-day events the defaults give `[9540, 900]`, and `900` alone is only a last resort). A student on the default rules never gets a notice. The partial `add-to-calendar` explains the fallback (`service.reminder_fallbacks`) and the settings card shows a standing hint plus a warning when every rule is a same-day fixed time or stays within the event day. Existing events pick up the change on the next `reconcile` (the content hash changes). Saving or resetting queues every upcoming synced event (`_backfill_and_push`) so the push job patches Google; past events are untouched; a cancelled activity keeps `overrides: []`. A reminder change alters the content hash but not start, end or place, so no "[Đổi giờ]" notice is added. The route never calls Google itself.

## 8. Error handling and edge cases
- No profile → neutral preferences, banner "Hoàn thành hồ sơ để có gợi ý chính xác hơn". No scores → current 0. No evaluation → certainty 0.2, warning "Chưa có đánh giá ĐRL".
- OAuth not configured → connect button hidden with "Chưa cấu hình Google Calendar"; manual slots only.
- Google returns no refresh token (account previously granted) → force `prompt=consent` and retry once.
- Google API error/timeout → keep previous intervals; show "Không cập nhật được lịch Google lúc này".
- All-day events: Google free/busy reports them busy only if marked busy — no special handling.
- Self-conflict after adding an activity to Google: handled in `get_busy_intervals` (ADR-12, M8).
- Browser opened on `127.0.0.1` → redirected to `localhost` (M1) so the callback cookie matches.

## 9. Testing requirements
- Pure: eligibility matrix; each component; weight redistribution; reasons/warnings; determinism; Google link builder (UTC format, encoding, end fallback); `.ics` round trip with `icalendar`.
- Scenario suite: 10 synthetic students, expected top-3 written **before** implementation, incl. S5 and S9 (Google busy block → conflict).
- Calendar with `FakeGoogleClient`: connect, sync replaces rows, expired token, disconnect deletes everything, no title columns, token stored encrypted (ciphertext ≠ plaintext), payload privacy (no calendar data in gateway calls).
- Manual: real OAuth on localhost with a test account (Day 7 and before the demo).
- Performance: 1,000 activities, p95 ≤ 2 s.

## 10. Files / components
`app/modules/recommendation/{service,eligibility,ranking,explain,config,handlers,web}.py` (P1: `interest.py`), `app/modules/calendar/{service,google_client,oauth,links,ics,jobs,web,event_sync,reminder_rules}.py`, `app/models/{recommendation,calendar}.py`, `data/config/ranking.yaml`, `scripts/smoke_google_calendar.py`, templates `recommendation/{home,list,item}.html`, `calendar/{month,settings,_reminder_card,preview,_grid,_day_list,_busy_modal,_event_modal}.html`, `components/{for_me_box,add_to_calendar}.html`, `tests/fixtures/calendar/default.json`, tests.

## 11. Acceptance criteria
REC-01, REC-03, REC-04, CAL-01, CAL-02 rows (spec §6.8.3); S3, S5, S9; scenario suite passes; every item shows 2–4 reasons and all mandatory warnings; free/busy sync ≤ 10 s; no calendar titles in the DB; disconnect leaves no calendar rows.

## 12. AI coding assistant handoff
**Your task:** implement recommendation ranking/pages and the Google Calendar module above.
**You may modify:** files in §10 and their tests; `ranking.yaml` values (document changes in the PR).
**You must not modify:** conflict detection and busy-interval merging (M8), useful gain/score math (M5), catalog queries (M6), contracts, `app/core/crypto.py`.
**Hard rules:** no LLM calls with personal or calendar data; store busy intervals only (never titles/details); never log tokens; ranking deterministic and explainable; never hide mandatory warnings; no API writes to the user's own Google events (Plan 6: only into the "CampusQuest" calendar the app created, and only after the student switches automatic sync on) (P0 uses links only).
**Verify first:** Google OAuth scopes, `freeBusy.query` and revoke endpoint against official docs with `scripts/smoke_google_calendar.py` (DEV-07). Local http redirects may need `OAUTHLIB_INSECURE_TRANSPORT=1` in development — confirm and document.
**Definition of done:** §11 passes; scenario table and a screenshot of the calendar preview in the PR.
