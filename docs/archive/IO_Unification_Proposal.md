> **Archived.** Superseded by `docs/handoff/Module_IO_Rules.md` v1.3, adopted on 2026-11-14 and merged into doc 01/02/03. Kept for history only; do not follow it.

# Đề xuất thống nhất Input/Output giữa 9 module (CampusQuest v1.2)

| Mục | Giá trị |
|---|---|
| Trạng thái | **Đề xuất — chưa áp dụng.** Không file hiện có nào bị sửa |
| Phạm vi đã đọc | `README`, `00`–`03`, `handoff/AI_Coding_Ground_Rules.md`, `modules/*` (10 file), `planning/01`–`04` |
| Mục tiêu | Mỗi module có I/O cụ thể, có kiểu, không mơ hồ → AI assistant của 9 người sinh code khớp nhau, merge dễ, lỗi dễ khoanh vùng |
| Áp dụng qua | Quy trình contract change (doc 03 §10), **trước khi freeze D3** |

## 0. Tóm tắt

Doc 03 đã là "nguồn sự thật" khá tốt: có enum, DTO, chữ ký hàm, event, route. Vấn đề nằm ở các khe giữa doc 03 và từng module doc. Tôi tìm thấy **41 điểm lệch hoặc thiếu**, chia làm 5 nhóm:

1. **Kiểu được dùng nhưng chưa định nghĩa** (ví dụ `FetchResult`, `CurrentUser`, `DedupFeatures`, các class event, các class lỗi). Mỗi AI assistant sẽ tự bịa một phiên bản khác nhau.
2. **Phụ thuộc vòng giữa các module** (M5↔M6, M5↔M8, M7↔M8, M1→M8). Hậu quả: lỗi `ImportError` lúc khởi động, hoặc mỗi người tự import "lười" theo một kiểu.
3. **Tên field không thống nhất**: cùng một khái niệm có 3–4 cách gọi (`overall_start` / `start_at` / `start` / `start_date`).
4. **`dict` / `Any` / `list[dict]` / `tuple` trong DTO** nên payload JSONB không có hình dạng cố định.
5. **Hàm còn thiếu trong contract** mà module doc lại mô tả là cần dùng (link nguồn, tìm theo URL, sweep đánh giá, hook "planned", phiên bản prompt...).

Đề xuất gồm: **(A)** 10 quy ước I/O chung, **(B)** sơ đồ phân tầng phụ thuộc để phá vòng, **(C)** "thẻ interface" chuẩn cho từng module, **(D)** danh sách sửa cụ thể theo mức ưu tiên, **(E)** test tự động giữ contract không bị lệch sau khi merge.

---

## A. Quy ước I/O chung (áp dụng cho cả 9 module)

| # | Quy ước | Lý do |
|---|---|---|
| A1 | Module chỉ lộ ra ngoài qua 4 file: `service.py` (hàm public), `handlers.py` (subscriber event), `jobs.py` (job định kỳ), `web.py` (route). Input/Output của hàm public **chỉ được là** DTO trong `app/contracts/*`, enum, hoặc kiểu nguyên thủy (`UUID`, `datetime`, `date`, `str`, `int`, `float`, `bool`, `None`). Không trả ORM, không trả `dict` tự do | Một module đổi ORM không làm vỡ module khác |
| A2 | Mỗi hàm có đúng **một nhãn** trong doc 03: `[service]` (nhận `db` ở vị trí đầu, không commit), `[service, commits]`, `[pure]` (không `db`, không mạng), `[job]` (không nhận `db`, tự mở session, tự commit, trả `int` = số bản ghi xử lý), `[background]` (như job, chạy từ `BackgroundTasks`) | Hiện có hàm không ghi rõ commit hay không (§D-29) |
| A3 | Thứ tự tham số: `db, actor_user_id/user_id, <id của đối tượng>, <DTO input>, *, <tuỳ chọn>`. Hàm thao tác trên dữ liệu người dùng **luôn** có `user_id` | Hiện có `on_participation_unattended(db, participation_id)` thiếu `user_id` |
| A4 | **Tên field liên module = `ActivityField`.** Mọi chỗ cần chỉ ra "field nào" (uncertain, warning, missing, evidence, revision, conflict, feedback, nhãn golden) đều dùng giá trị `ActivityField`. Ánh xạ sang cột DB nằm ở `FIELD_COLUMNS`, sang key LLM nằm ở `LLM_FIELD_KEYS`, sang nhãn tiếng Việt nằm ở một file `data/vocab/activity_fields.yaml` | Hiện có 4 hệ tên song song (§D-17) |
| A5 | **Không có `dict`, `Any`, `list[dict]` hay `tuple` trong DTO đi qua ranh giới module.** Thay bằng model có tên. Cột JSONB luôn ghi bằng `model.model_dump(mode="json")` và đọc bằng `Model.model_validate` | Payload JSONB round-trip làm `datetime` thành `str`, `tuple` thành `list` |
| A6 | **Mọi tập giá trị chuỗi cố định là `StrEnum`** trong `enums.py`, kể cả những tập đang là `Literal` hoặc chỉ có trong `CHECK` (§D-37) | CHECK trong DB và code sinh từ cùng một nguồn |
| A7 | Lỗi: module chỉ raise các class có trong bảng code → class (§D-7, §E.2). **Quy tắc 404/403**: đối tượng người khác không được thấy (pending, task, report, calendar) → `NotFoundError`. Đối tượng thấy được nhưng không được sửa (activity đã publish của người khác) → `NotSubmitterError` (403) | Tránh mỗi người tự đặt tên lỗi |
| A8 | Chuỗi phiên bản thống nhất: prompt = `"<purpose>/vN"` (ví dụ `extraction/v3`), evaluator = `"rules-<semver>+drl_tagger/vN"`, contracts = `CONTRACTS_VERSION` semver | Hiện đang lẫn `v3`, `extraction/v3`, `tagger/v2` |
| A9 | **Phụ thuộc một chiều theo tầng** (mục B). Gọi xuống tầng dưới thì gọi trực tiếp. Muốn báo ngược lên tầng trên thì phát event. Cấm import "lười" bên trong thân hàm để né vòng | Phá vòng import |
| A10 | Stub (D3) và fixture: stub chỉ được `return load_fixture(DTOType, "<tên>")`, đọc từ `tests/fixtures/contracts/<DTOType>/<tên>.json`, và fixture được validate bằng DTO trong CI. Khi thay stub bằng code thật, chữ ký giữ nguyên | "Stub trả dữ liệu hợp lệ" trở thành điều kiểm tra được bằng máy |

---

## B. Phân tầng phụ thuộc (phá vòng)

### B.1 Các vòng hiện có trong tài liệu

| Vòng | Bằng chứng | Hậu quả |
|---|---|---|
| **M5 ↔ M6** | M6 cần `get_current_evaluations` để điền `ActivitySummaryDTO.overall_basis` (doc 03 §3.4, M06 §6). M5 cần `catalog.get_activity` để đánh giá (M05 §6) | `catalog.service` và `drl.evaluation` import lẫn nhau |
| **M5 ↔ M8** | M8 gọi hook của M5 (`on_participation_attended`...). M5 tính *potential* từ "estimates of planned/registered participations" (M05 §7) nên phải đọc participation của M8, nhưng M05 §6 không liệt kê M8 | M5 hoặc phải query bảng của M8 (vi phạm luật 4), hoặc import tracker (tạo vòng) |
| **M7(rec) ↔ M8** | M7 gọi `get_profile`, `get_busy_intervals`. M8 gọi `recommendation.invalidate_user_cache` (M08 §2) | Vòng import |
| **M5 → M7(rec)** | Doc 03 §4.10: `invalidate_user_cache` được gọi "after profile/**score**/calendar/participation changes", nhưng M05 không nhắc tới. Nếu M5 gọi thì tạo thêm vòng M5→M7→M5 | Cache gợi ý bị cũ sau khi nhập điểm |
| **M1 → M8** | M01 §7 Login: "redirect to `/onboarding` if not onboarded". `onboarding_completed` nằm ở `student_profiles` (M8) | Tầng core phụ thuộc vào một module nghiệp vụ |

### B.2 Tầng đề xuất (chỉ được gọi xuống)

```
L0  app/contracts, app/core, app/llm                                   (M1)
L1  quality.guardrails (M3) · drl.regulation (M4) · notifications (M4)
L2  extraction (M2) · calendar (M7)
L3  catalog (M6)
L4  drl.evaluation + scores (M5) · profile (M8)
L5  tracker (M8) · verification + ingestion (M9)
L6  recommendation (M7)
L7  web.py của mọi module (route được gọi service bất kỳ, vì đây là tầng ghép giao diện)
```

### B.3 Cách phá từng vòng

| Vòng | Đề xuất | Thay đổi contract |
|---|---|---|
| M5 ↔ M6 | M6 **không gọi** M5. `overall_basis` được lấy từ view `activity_drl_filter` (M6 đã được phép đọc view này), thêm một cột `overall_basis` vào view. M5 vẫn là chủ của view | Sửa view trong doc 02 §4.6 (thêm `e.overall_basis`) |
| M5 ↔ M8 | **Khuyến nghị:** M8 gọi thêm hook `on_participation_planned(...)` và `on_participation_unplanned(...)`. M5 tự ghi các dòng ước tính có `stage='planned'` vào bảng của mình, nên tính *potential* chỉ cần dữ liệu của M5. *Phương án thay thế:* `get_score_summary(..., planned: list[PlannedEstimate])`, caller tự truyền vào (nhưng mọi caller phải gọi tracker trước, dễ sai hơn) | Thêm 2 hàm vào §4.7; thêm cột `score_entries.stage` (`planned`/`attended`, nullable) |
| M7 ↔ M8, M5 → M7 | Bỏ lời gọi trực tiếp `invalidate_user_cache`. Thay bằng event **`UserContextChanged(user_id, reason)`**: M5, M8 và M7-calendar phát, M7-recommendation nghe. Event này thay luôn `CalendarSynced` | §4.10 bỏ `invalidate_user_cache` khỏi danh sách public; §5 thêm event |
| M1 → M8 | Login luôn redirect về `/`. Route `/` (M7, tầng L6) kiểm tra `profile.onboarding_completed` rồi redirect sang `/onboarding` nếu cần | Sửa M01 §7 |

---

## C. Thẻ interface chuẩn của từng module

Đây là bản "một trang" mỗi module nên dán lên đầu file module doc (thay cho bảng §3 Inputs/Outputs hiện đang viết bằng lời). **In đậm** = mới hoặc đổi so với doc 03 hiện tại.

### M1 — Platform & LLM gateway (L0)
| | |
|---|---|
| Cung cấp | `get_db`, `require_user → `**`CurrentUser`**, `publish`, `subscribe`, `now/to_local/LOCAL_TZ`, `encrypt_secret/decrypt_secret`, `generate_structured → LLMResult[T]`, `generate_text`, `embed_texts → list[list[float]]`, `load_prompt → PromptTemplate`, **`canonicalize_url`** (chuyển từ M6/M9 về `app/core/urls.py`), **`activity_url(activity_id) → str`** |
| Tiêu thụ | Không có |
| Event | Không phát, không nghe |
| Job | Đăng ký mọi job từ `app/jobs.py` (registry tập trung) |
| Bảng | `users`, `llm_call_logs`, `llm_cache` |
| Quy tắc I/O | Gateway ghi log và cache bằng **session riêng, tự commit** (để log không mất khi caller rollback). `purpose: `**`LLMPurpose`** |

### M2 — Extraction (L2)
| | |
|---|---|
| Cung cấp | `extract(db, raw) → ExtractionResult` (**thêm `prompt_version`**), `normalize` [pure], `parse_local_datetime` [pure], `compute_confidence` [pure], `uncertainty` [pure], **`current_prompt_version() → str`** [pure] |
| Tiêu thụ | M1 gateway, M3 guardrails, M4 `get_active_regulation`, `check_explicit_claims` |
| Input | `RawAnnouncementDTO` (chỉ dữ liệu public) + `RegulationDTO \| None` |
| Output | `ExtractionResult.activities: list[NormalizedActivity]`. Mọi tên field trong `uncertain_fields`, `warnings`, `missing_fields`, `field_evidence` đều là `ActivityField` |
| Bảng | `extraction_runs` |

### M3 — Quality & test infra (L1 + tests)
| | |
|---|---|
| Cung cấp | `prepare_untrusted_text`, `wrap_untrusted`, `excerpt_in_source` [pure], `contains_injected_value`; test helper `login_as`, `freeze_now`, `fake_calendar`, **`load_fixture(DTOType, name)`** |
| Tiêu thụ | `extract` (M2), `similarity` + `decide` + **`dedup_features(...)`** (M6), `evaluate_with_rules` (M5) |
| Định dạng dữ liệu | Golden item dùng **tên `NormalizedActivity`** cho `null_fields` và **`ActivityField`** cho `should_flag_uncertain` (§D-21) |

### M4 — Regulation & notifications (L1)
| | |
|---|---|
| Cung cấp | `get_active_regulation`, `get_regulation`, `map_category_alias` [pure], `check_explicit_claims` [pure], `load_regulation_file`, `activate_version`; `notify`, `cancel_pending`, `list_notifications`, `unread_count`, `mark_read`, `mark_all_read` |
| Input của `notify` | **`payload: NotificationPayload`** (có kiểu, thay cho `dict`), **`dedupe_key` theo mẫu chuẩn** (§D-24) |
| Event | Phát `RegulationActivated` |
| Job | `deliver_due_notifications(now, *, startup) → int` |
| Bảng | `regulation_versions`, `drl_categories`, `drl_rules`, `regulation_passages`, `notifications` |

### M5 — ĐRL evaluation & scores (L4)
| | |
|---|---|
| Cung cấp | `evaluate_activity`, `get_current_evaluation(s)`, `get_evaluation`, `evaluate_with_rules` [pure], `compute_useful_gain` [pure], `get_score_summary`, `list/add/update/delete_score_entry`, `set_target`; hook: **`on_participation_planned`**, `on_participation_attended` (**thêm `activity_id`**), **`on_participation_unplanned`**, `on_participation_unattended` (**thêm `user_id`**), `record_official_result` |
| Tiêu thụ | M4 regulation, M6 `get_activity` / `get_activities`, M1 gateway |
| Event | Nghe `ActivityPublished`, `ActivityChanged(drl_relevant)`, `RegulationActivated`. Phát **`UserContextChanged(reason="scores"/"target")`** |
| Job | **`sweep_unevaluated(now) → int`** (hiện chưa có trong contract) |
| Bảng | `drl_evaluations`, `drl_award_options`, `score_entries` (**+`stage`**), `term_targets`, view `activity_drl_filter` (**+`overall_basis`**) |

### M6 — Catalog & dedup (L3)
| | |
|---|---|
| Cung cấp | `upsert_from_extraction → UpsertOutcome`, `create_manual_activity`, `get_activity`, `get_activities`, `search_activities`, `list_recommendable_activities`, `list_revisions`, **`get_revision`**, `publish_activity`, `merge_into`, `apply_user_changes`, `set_cancelled`, `reject_activity`, **`link_source(db, activity_id, raw_announcement_id, url)`**, **`find_by_canonical_url(db, url, *, viewer_user_id) → UUID \| None`**; [pure] `similarity`, `decide`, `merge_plan`, **`dedup_features(activity, embedding) → DedupFeatures`** |
| Tiêu thụ | M1 gateway (embedding), view `activity_drl_filter` (đọc). **Không gọi M5** |
| Event | Phát `ActivityPublished`, `ActivityChanged`, `ActivityCancelled`, `ActivityMerged` (đều có kiểu, §D-6) |
| Bảng | `activities`, `activity_sessions`, `activity_source_links`, `activity_revisions` |

### M7 — Recommendation (L6) & Google Calendar (L2)
| | |
|---|---|
| Cung cấp (calendar, L2) | `is_configured`, `get_connection`, `start_oauth`, `finish_oauth`, `list_calendars`, `select_calendars`, `sync_busy_intervals`, `list_busy_intervals → list[Interval]` (**`kind=GOOGLE`**), `disconnect`, `google_calendar_link` [pure], `build_ics` [pure] |
| Cung cấp (rec, L6) | `check_eligibility` [pure], `get_recommendations`, `explain_for_user`, `hide_activity`, `mark_not_interested` |
| Tiêu thụ | M6, M5, M8 profile/tracker (gọi xuống), M1 crypto |
| Event | Calendar phát **`UserContextChanged(reason="calendar")`**. Rec nghe `UserContextChanged`, `ActivityMerged` |
| Job | `sync_stale_connections(now) → int` |
| Bảng | `hidden_activities`, `calendar_connections`, `calendar_busy_intervals` |
| Output cố định | `RecommendationItem.components: `**`RankComponents`** (6 key cố định theo `ranking.yaml`) |

### M8 — Profile, schedule, tracker (profile L4, tracker L5)
| | |
|---|---|
| Cung cấp | `get_current_term`, `get_term_for`, **`resolve_term(db, user_id) → TermDTO`**, `get_profile`, `update_profile`, `list/add/delete_busy_slot`, `get_busy_intervals → list[Interval]`, `detect_conflict` [pure], `check_conflict`; tracker: `track`, `transition`, `get_participation`, `list_participations`, `get_participation_for_activity`, `list_tracker_user_ids`, `add_evidence_note`, `schedule_reminders_for` |
| Tiêu thụ | M6, M7-calendar `list_busy_intervals`, M5 hook, M4 `notify`/`cancel_pending` |
| Event | Nghe `ActivityChanged(significant)`, `ActivityCancelled`, `ActivityMerged`. Phát **`UserContextChanged(reason="profile"/"busy_slots"/"participation")`** |
| Bảng | `terms`, `student_profiles`, `busy_slots`, `participations`, `evidence` |

### M9 — Ingestion & verification (L5)
| | |
|---|---|
| Cung cấp | `submit_text`, `submit_url`, `refetch_activity_source`, `get_submission`, `get_raw_text`; verification: `create_task`, `list_open_tasks`, `get_confirmation_view`, `submit_confirmation`, `submit_feedback`, `get_feedback_summary`, `answer_report` |
| Tiêu thụ | M2 `extract` + `current_prompt_version`, M6 (upsert + mọi hàm apply + `link_source` + `find_by_canonical_url`), M4 `notify`, M3 guardrails, `canonicalize_url` (M1) |
| Event | Nghe `ActivityMerged` (đóng task của activity bị merge) |
| Job / background | `process_raw_announcement(raw_id)` [background], `expire_tasks(now) → int` [job] |
| Bảng | `raw_announcements`, `verification_tasks`, `activity_feedback` |

---

## D. Danh sách điểm cần sửa (theo mức ưu tiên)

Mức: **[A] chặn**, phải chốt trước freeze D3 · **[B] quan trọng**, trước D7 · **[C] nhỏ**.

### D.1 Kiểu được dùng nhưng chưa định nghĩa

| ID | Mức | Chỗ | Vấn đề | Đề xuất |
|---|---|---|---|---|
| D-1 | A | doc 03 §4.1 | `require_user → CurrentUser` nhưng `CurrentUser` chưa có | `class CurrentUser(BaseModel): id: UUID; email: str; display_name: str \| None` trong `app/contracts/common.py` |
| D-2 | A | doc 03 §4.2, M09 §4 | `FetchResult` chỉ nằm trong comment | Thêm vào `ingestion.py`: `status: FetchStatus; text: str \| None; final_url: str \| None; published_date: date \| None; error_code: str \| None; error_vi: str \| None` |
| D-3 | A | doc 03 §4.4, M03 §6 | `DedupFeatures` và `MergePlan` "internal" của M6, nhưng M3 phải gọi `similarity(a, b)` từ golden pairs, nên phải tự dựng `DedupFeatures` | Đưa `DedupFeatures` vào contract **hoặc** (khuyến nghị) lộ ra `dedup_features(activity: NormalizedActivity \| ActivityDTO, embedding: list[float] \| None) → DedupFeatures` để M3 không cần biết cấu trúc bên trong |
| D-4 | A | doc 03 §7 | `GoogleTokens` chỉ có trong comment | Định nghĩa trong `calendar.py` (nội bộ M7, nhưng có kiểu rõ ràng vì fake client của M3 dùng) |
| D-5 | A | doc 03 §6, M01 §4 | `Part`, `PromptTemplate` chưa định nghĩa | `PromptTemplate(purpose: LLMPurpose, version: str, system: str, user_template: str)` trong `app/llm/schema.py` |
| D-6 | A | doc 03 §5 | Event chỉ có bảng, chưa có class; kiểu của `changed_fields`, `summary_vi` chưa rõ | Xem đoạn code E.1. Mọi event kế thừa `DomainEvent(occurred_at)`. Thêm `actor_user_id` cho mọi event của catalog. **Thêm `changes: list[FieldChange]` vào `ActivityChanged`** để M8 dựng thông báo cũ → mới mà không phải gọi ngược M6 |
| D-7 | A | doc 03 §9 | Có code lỗi nhưng chưa có tên class. Module doc lại nhắc `LLMUnavailableError`, `LLMOutputInvalidError`, `CalendarAuthExpiredError`, `NotFoundError` | Bảng cố định code → class trong `app/core/errors.py` (xem E.2) |

### D.2 Hàm còn thiếu trong contract

| ID | Mức | Ai cần | Vấn đề | Đề xuất |
|---|---|---|---|---|
| D-8 | A | M9 | M09 §7: dùng lại kết quả khi "same hash used the current prompt version", nhưng `raw_announcements` không có prompt version, còn `extraction_runs` là bảng của M2 | Thêm `ExtractionResult.prompt_version` và `extraction.current_prompt_version()`. M9 lưu prompt version vào `raw_announcements.outcome` (hoặc thêm cột `extraction_prompt_version`) |
| D-9 | A | M9 | Kết quả `reused_previous` phải "linking the same activities", nhưng `activity_source_links` là bảng của M6 và chưa có hàm nào để ghi | `catalog.link_source(db, activity_id, raw_announcement_id, url) → None` (idempotent) |
| D-10 | A | M9 | ING-02: "URL already in catalog → show the activity". Chưa có hàm tra cứu | `catalog.find_by_canonical_url(db, url, *, viewer_user_id) → UUID \| None` |
| D-11 | A | M6, M9 | Cả M6 (`catalog/urls.py`) và M9 đều tự chuẩn hoá URL → hai bản cài khác nhau thì so URL sẽ lệch | Một hàm duy nhất `canonicalize_url` ở `app/core/urls.py` (M1), hoặc lộ từ `catalog.service` |
| D-12 | A | M5 | Contract có `on_participation_attended(..., evaluation_id: UUID \| None, ...)` nhưng **không có `activity_id`**. Khi `evaluation_id=None` (M05: "or current") thì M5 không biết tìm đánh giá hiện hành của activity nào | Thêm tham số `activity_id: UUID` |
| D-13 | B | M5 | Kiến trúc §8 và M05 §2 có "hourly sweep", nhưng §4.7 không có hàm | `sweep_unevaluated(now) → int` [job] |
| D-14 | B | M5 ↔ M8 | Tính *potential* cần dữ liệu planned (mục B.3) | `on_participation_planned(db, participation_id, user_id, term_id, activity_id, evaluation_id, role)` + `on_participation_unplanned(db, participation_id, user_id)` |
| D-15 | B | M8 | Handler `ActivityChanged` cần giá trị cũ → mới; hiện chỉ có `list_revisions(activity_id)` | Ưu tiên D-6 (nhét `changes` vào event). Nếu không thì thêm `catalog.get_revision(db, revision_id)` |
| D-16 | B | M5, M7, M8 | Hai nguồn "học kỳ hiện tại": `terms.is_current` và `ProfileDTO.current_term_id`. Không có quy tắc chọn. Participation dùng học kỳ nào khi `start_at` = null? | `profile.resolve_term(db, user_id) → TermDTO` = `profile.current_term_id` nếu có, ngược lại `get_current_term()`. Participation: `get_term_for(activity.start_at)`, nếu `None` thì dùng `resolve_term`. Mọi module dùng đúng hai hàm này |

### D.3 Tên field và dữ liệu không thống nhất

| ID | Mức | Chỗ | Vấn đề | Đề xuất |
|---|---|---|---|---|
| D-17 | A | doc 03 §3.1–3.4 | `UncertainField.field: ActivityField`, nhưng `FieldWarning.field: str`, `missing_fields: list[str]`, `field_evidence: dict[str, str]` (key LLM là `overall_start`, `location_text`), `FieldChange.field: str` | Tất cả dùng `ActivityField` (A4). `FieldWarning.field: ActivityField \| None` (cảnh báo toàn activity như `too_many_activities` thì để `None`) |
| D-18 | A | doc 03 §3.1 | Mã uncertainty là "fixed list" nhưng kiểu là `str`. Mã warning (`too_many_activities`, truncation, session ngoài khoảng, deadline sau start...) chưa có danh sách nào | `UncertaintyCode` và `WarningCode` là `StrEnum` |
| D-19 | B | doc 03 §3.1 | `FieldWarning.message` nhưng `UncertainField.message_vi` (quy tắc §1.7: chuỗi hiển thị phải là `*_vi`) | Đổi thành `FieldWarning.message_vi` |
| D-20 | A | M09 §4, doc 02 §4.2 | `report_fields.yaml` có các nhãn gộp (*Thời gian*, *Hạn/đường dẫn đăng ký*, *Khác*), trong khi `activity_feedback.field` phải là giá trị `ActivityField` → không ánh xạ 1-1 được | Key của `report_fields.yaml` **bắt buộc** là giá trị `ActivityField`: tách `registration_deadline` và `registration_url`; *Thời gian* → `start`; bỏ *Khác* ở P0 (báo cáo dạng tự do không giải quyết được bằng form sửa). Có test kiểm tra key ⊆ `ActivityField` |
| D-21 | B | M03 §4 | Golden item dùng `start_date`/`start_time`, `null_fields: ["online_platform"]` (tên cột), còn `should_flag_uncertain` chưa nói dùng hệ tên nào | Ghi rõ: các trường kỳ vọng dùng tên của `NormalizedActivity`; `should_flag_uncertain: list[ActivityField]`; viết JSON Schema `data/golden/item.schema.json` và validate trong CI |
| D-22 | B | doc 03 §3.1, M08 §7, Frontend §5 | Nhãn xung đột lịch có ba kiểu: "Lịch học: CTDL" / "Hoạt động: Ngày hội X" (doc 03, M08) và "Hoạt động khác" (Frontend) | `Interval.kind: IntervalKind` (`class`, `busy`, `google`, `activity`) và `label` chỉ chứa phần chi tiết. Template ghép tiền tố cố định theo `kind`. `ConflictResult.conflicts_with: list[ConflictSource(kind, label)]` |
| D-23 | B | doc 03 §2, §3.3–3.5 | Enum `ActivityTag` và file `activity_tags.yaml` cùng định nghĩa mã tag. Nhãn field có hai nguồn: filter `field_label` (M1) và `report_fields.yaml` (M9) | Enum là nguồn **mã**, YAML chỉ chứa **nhãn**; test đảm bảo hai tập bằng nhau. Một file nhãn duy nhất `data/vocab/activity_fields.yaml` (M1 giữ) cho `field_label` và form báo cáo |

### D.4 `dict` / `Any` / `tuple` trong DTO

| ID | Mức | Chỗ | Đề xuất |
|---|---|---|---|
| D-24 | A | `NotificationDTO.payload: dict`, `notify(payload: dict)` | `NotificationPayload(link: str \| None, task_id, session_id, revision_id: UUID \| None, activity_end_at: datetime \| None, changes: list[FieldChange] = [])`. Thêm bảng **mẫu `dedupe_key`** cho từng `NotificationType`, ví dụ `reminder_start:{user}:{activity}:{session}:{due_at:%Y%m%dT%H%M}`, `activity_changed:{user}:{revision}`, `verification_needed:{task}`, `report_received:{user}:{activity}:{field}` |
| D-25 | B | `ParticipationDTO.status_history: list[dict]` | `list[StatusHistoryEntry(status: ParticipationStatus, at: datetime)]` |
| D-26 | B | `FieldConflict.existing/new: Any` (lưu trong JSONB của task) | `existing/new: JsonValue` cộng thêm `existing_display_vi: str`, `new_display_vi: str` do M6 tạo sẵn. M9 chỉ hiển thị, không tự format |
| D-27 | C | `VerificationPayload.suggestions`, `FieldReportSummary.suggestions: list[tuple[str, int]]` | `list[Suggestion(value: str, users: int)]` |
| D-28 | B | `RecommendationItem.components: dict[str, float]`, `UsefulGain.by_category: dict[str, float]` (chỉ một số, không rõ là min hay max) | `RankComponents(drl, preference, schedule, location, urgency, certainty: float)`; `by_category: dict[str, PointRange(min, max)]` |

### D.5 Ngữ nghĩa giao dịch, trạng thái và quyền

| ID | Mức | Chỗ | Vấn đề | Đề xuất |
|---|---|---|---|---|
| D-29 | A | doc 03 §4 | Nhiều hàm chưa đánh dấu commit: `refetch_activity_source` (phải commit raw trước khi lên lịch pipeline), `finish_oauth`, `select_calendars` | Gắn nhãn A2 cho **mọi** hàm |
| D-30 | A | M09 §7 | Pipeline xử lý tới 5 activity nhưng chưa nói phạm vi transaction. Nếu activity thứ 2 lỗi thì activity thứ 1 còn hay mất? | Mỗi `NormalizedActivity` chạy trong một SAVEPOINT. Một activity lỗi chỉ sinh outcome `failed` của riêng nó. `raw.status=done` khi ít nhất một activity thành công |
| D-31 | A | M01 §7, doc 03 §6 | Gateway ghi `llm_call_logs`/`llm_cache` bằng session nào? Nếu dùng session của caller thì log mất khi rollback | Gateway dùng session riêng và tự commit |
| D-32 | B | doc 03 §4.4, M06 §7 | Kiểm tra quyền submitter: `publish_activity` ghi "submitter only", trong khi M06 ghi "called by M9 only after it checked", còn `apply_user_changes` ghi "caller checks". Không rõ ai chịu trách nhiệm | **M6** kiểm tra quyền sở hữu activity (đã có `actor_user_id`). **M9** kiểm tra trạng thái task. Ghi rõ trong từng docstring |
| D-33 | B | M06 §8 | M6 raise `TASK_CLOSED` khi `publish_activity` trên activity không còn pending. Đây là mã lỗi của verification | Thêm mã chung `INVALID_STATE` (409) cho catalog; M9 tự chuyển thành `TASK_CLOSED` nếu cần |
| D-34 | B | M09 §7 (submitter đã xoá tài khoản) | Auto-apply gọi `apply_user_changes(actor_user_id: UUID, ...)`, nhưng lúc này không có một actor duy nhất | Cho phép `actor_user_id: UUID \| None` với `reason=report_correction` (giống `set_cancelled`); revision có `changed_by = None` |
| D-35 | C | doc 03 §2 | `ActivityField.STATUS` ("chỉ dùng cho cancellation conflict") trùng nghĩa với `UpsertOutcome.cancellation_conflict` và `VerificationPayload.cancellation` | Giữ cờ boolean, bỏ `STATUS` khỏi danh sách field dùng cho conflict (hoặc ngược lại, chỉ giữ một cách) |
| D-36 | C | doc 03 §4.4 | `create_manual_activity`: "title and start date required", nhưng chưa nói ai validate | M6 raise `ValidationError` với `details` theo `ActivityField`. Form của M9 chỉ hiển thị lỗi |

### D.6 Enum, chuỗi phiên bản và khớp nối UI

| ID | Mức | Vấn đề | Đề xuất |
|---|---|---|---|
| D-37 | B | Các tập đang là `Literal` hoặc chỉ có trong CHECK: `ExtractionResult.status`, `llm_call_logs.purpose/status`, `activity_feedback.status`, `regulation_versions.status`, `BusySlot.kind/source`, `evidence.kind`, `term_scope` | Thêm `ExtractionStatus`, `LLMPurpose`, `LLMCallStatus`, `FeedbackStatus`, `RegulationStatus`, `BusySlotKind`, `BusySlotSource`, `EvidenceKind`, `TermScope`, `IntervalKind`, `UncertaintyCode`, `WarningCode` |
| D-38 | C | Chuỗi phiên bản không đồng nhất (A8) | Chuẩn `"<purpose>/vN"`; CLI `--prompt-version extraction/v3` |
| D-39 | B | Route cần trang sau khi submit một partial nhúng của module khác: bước 2 onboarding nhúng form điểm của M5 (POST `/scores`), bước 3 cần OAuth callback quay lại onboarding | Chuẩn **HX-Trigger**: route của chủ partial trả header `HX-Trigger: <event>` (`scoresSaved`, `targetSaved`, `profileSaved`, `busySlotsChanged`, `participationChanged`, `feedbackSent`, `calendarChanged`); trang chứa lắng nghe để tự chuyển bước hoặc refresh partial. Redirect về nơi cũ dùng tham số `next` (chỉ chấp nhận path nội bộ trong whitelist) |
| D-40 | C | `activity_card(activity, extras=None)`: `extras` chưa có hình dạng | Cố định `extras: ActivityCardExtras(conflict: ConflictResult \| None, useful_gain: UsefulGain \| None, reasons_vi: list[str], warnings_vi: list[str])` |
| D-41 | C | `google_calendar_link(..., activity_url)`: ai dựng URL? | `core.activity_url(activity_id)` dựa trên `PUBLIC_BASE_URL` (M1) |

---

## E. Bản nháp contract cho các phần mới

### E.1 Events (`app/contracts/events.py`)

```python
class DomainEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    occurred_at: datetime

class ActivityPublished(DomainEvent):  activity_id: UUID; actor_user_id: UUID | None
class ActivityChanged(DomainEvent):
    activity_id: UUID; revision_id: UUID; changed_fields: list[ActivityField]; changes: list[FieldChange]
    significant: bool; drl_relevant: bool; summary_vi: str | None; actor_user_id: UUID | None
class ActivityCancelled(DomainEvent):  activity_id: UUID; revision_id: UUID; actor_user_id: UUID | None
class ActivityMerged(DomainEvent):     from_activity_id: UUID; into_activity_id: UUID; actor_user_id: UUID
class RegulationActivated(DomainEvent): regulation_version_id: UUID
class UserContextChanged(DomainEvent):  # thay cho CalendarSynced + invalidate_user_cache
    user_id: UUID
    reason: Literal["profile", "busy_slots", "calendar", "scores", "target", "participation", "hidden"]
```

| Event | Phát | Nghe |
|---|---|---|
| `ActivityPublished` | M6 | M5 |
| `ActivityChanged` | M6 | M5 (nếu `drl_relevant`), M8 (nếu `significant`) |
| `ActivityCancelled` | M6 | M8 |
| `ActivityMerged` | M6 | M8, M7-rec, M9 |
| `RegulationActivated` | M4 | M5 |
| `UserContextChanged` | M5, M7-cal, M8 | M7-rec |

### E.2 Lỗi (`app/core/errors.py`)

| Code | Class | HTTP | Được raise bởi |
|---|---|---|---|
| `VALIDATION_ERROR` | `ValidationError` | 422 | mọi module |
| `NOT_FOUND` | `NotFoundError` | 404 | mọi module |
| `UNAUTHENTICATED` | `UnauthenticatedError` | 401 | M1 |
| `INVALID_TRANSITION` | `InvalidTransitionError` | 409 | M8 |
| **`INVALID_STATE`** | **`InvalidStateError`** | 409 | M6 |
| `TASK_CLOSED` | `TaskClosedError` | 409 | M9 |
| `NOT_SUBMITTER` | `NotSubmitterError` | 403 | M6, M9 |
| `DUPLICATE_FEEDBACK` | `DuplicateFeedbackError` | 409 | M9 |
| `UNSUPPORTED_SOURCE` / `FETCH_FAILED` / `BLOCKED_URL` | `UnsupportedSourceError` / `FetchFailedError` / `BlockedUrlError` | 422 | M9 |
| `TEXT_TOO_SHORT` / `TEXT_TOO_LONG` | `TextTooShortError` / `TextTooLongError` | 422 | M9 |
| `LLM_UNAVAILABLE` / `LLM_INVALID_OUTPUT` | `LLMUnavailableError` / `LLMOutputInvalidError` | 503 / 502 | M1 (gateway) |
| `CALENDAR_NOT_CONFIGURED` / `CALENDAR_AUTH_EXPIRED` / `CALENDAR_UNAVAILABLE` | `CalendarNotConfiguredError` / `CalendarAuthExpiredError` / `CalendarUnavailableError` | 503 / 409 / 503 | M7 |
| `RATE_LIMITED` | `RateLimitedError` | 429 | M1 |
| `INTERNAL` | `AppError` | 500 | — |

### E.3 DTO bổ sung (tóm tắt)

```python
# common.py
class CurrentUser(BaseModel):      id: UUID; email: str; display_name: str | None
class Interval(BaseModel):         start: datetime; end: datetime; kind: IntervalKind; label: str | None = None
class ConflictSource(BaseModel):   kind: IntervalKind; label: str | None
class UncertainField(BaseModel):   field: ActivityField; code: UncertaintyCode; message_vi: str
class FieldWarning(BaseModel):     field: ActivityField | None; code: WarningCode; message_vi: str
class PointRange(BaseModel):       min: float; max: float
class Suggestion(BaseModel):       value: str; users: int
# notifications.py
class NotificationPayload(BaseModel):
    link: str | None = None; task_id: UUID | None = None; session_id: UUID | None = None
    revision_id: UUID | None = None; activity_end_at: datetime | None = None; changes: list[FieldChange] = []
# tracker.py
class StatusHistoryEntry(BaseModel): status: ParticipationStatus; at: datetime
# recommendation.py
class RankComponents(BaseModel): drl: float; preference: float; schedule: float; location: float; urgency: float; certainty: float
```

---

## F. Giữ contract không bị lệch sau khi merge (test tự động, không thêm dependency)

| Test | Cách làm | Bắt được lỗi gì |
|---|---|---|
| `tests/contract/test_signatures.py` | Dùng `inspect.signature` cho mọi hàm public trong `app/modules/*/service.py`, so với snapshot `tests/contract/signatures.txt` sinh vào D3. Mọi thay đổi hiện thành diff, và CODEOWNERS yêu cầu M1 duyệt | AI assistant tự ý đổi chữ ký |
| `tests/contract/test_layering.py` | Quét import của `app/modules/**` bằng `ast` (thư viện chuẩn), so với bảng tầng ở mục B.2 | Vòng phụ thuộc, import ORM hoặc internals của module khác |
| `tests/contract/test_fixtures.py` | Mọi file trong `tests/fixtures/contracts/<DTO>/*.json` phải `DTO.model_validate` thành công | Stub trả dữ liệu sai hình dạng |
| `tests/contract/test_vocab_sync.py` | Tập key YAML (`activity_tags`, `report_fields`, `activity_fields`) so với enum tương ứng | Tag hoặc field lệch giữa enum và YAML |
| `tests/contract/test_events.py` | Mọi event đều có ít nhất một subscriber đã đăng ký; handler không raise | Event phát ra mà không ai nghe |
| `tests/contract/test_enum_checks.py` | CHECK constraint trong migration khớp với giá trị của `StrEnum` | DB và code lệch nhau |

---

## G. Cách áp dụng (đề xuất lịch)

1. **M1** mở một issue "Contract change: I/O unification v1.3", gom các mục **[A]** (D-1→D-12, D-17, D-18, D-20, D-24, D-29→D-31) và các thay đổi phá vòng ở mục B. Mỗi chủ module duyệt phần của mình theo doc 03 §10.
2. Cập nhật **doc 03** (nguồn sự thật) trước, rồi **doc 02** (view `activity_drl_filter`, cột `score_entries.stage`, prompt version của raw), sau đó mỗi chủ module thay bảng §3 trong module doc của mình bằng thẻ interface ở mục C.
3. M1 merge contracts + migration và sinh snapshot chữ ký. M3 thêm 6 test ở mục F vào CI.
4. Các mục **[B]** đi theo cùng PR nếu kịp D3 (vì đều là thay đổi bổ sung, chỉ cần M1 duyệt theo §10.3), nếu không thì trước D7. Các mục **[C]** làm bất cứ lúc nào.
5. Bump `CONTRACTS_VERSION` lên `1.3.0` và ghi vào `CHANGELOG.md`.
