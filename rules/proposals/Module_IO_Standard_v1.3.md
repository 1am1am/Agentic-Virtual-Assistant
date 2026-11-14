# Chuẩn hóa Input/Output giữa các module — "Hộp đen" (CampusQuest v1.3, bản chốt đề xuất)

| Mục | Giá trị |
|---|---|
| Trạng thái | **Đề xuất để duyệt trước khi freeze D3.** Chưa sửa file nào khác |
| Dựa trên | `00`–`03`, `modules/*`, `planning/*`, và `proposals/IO_Unification_Proposal.md` (gọi tắt là **"đề xuất cũ"**) |
| Khác đề xuất cũ ở đâu | Đề xuất cũ là **danh sách 41 chỗ lệch**. Tài liệu này **chốt phương án** cho từng chỗ và viết lại interface của từng module ở dạng **hộp đen** (chỉ đầu vào, đầu ra, cam kết, lỗi). Những chỗ mình chọn khác đề xuất cũ được đánh dấu **⚑** |
| Sau khi duyệt | M1 chép §3 (kiểu chung), §5 (thẻ interface) và §7 (event, lỗi) vào doc 03; mỗi chủ module thay §3 "Inputs and outputs" trong module doc bằng thẻ của mình |

---

## 0. Ý tưởng cốt lõi: mỗi module là một hộp đen

Ví dụ trong đề bài: hàm `shortest_path(graph, start, end) → int`. Người gọi không cần biết đó là Dijkstra hay BFS. Họ chỉ cần biết **4 thứ**:

| # | Người gọi cần biết | Ví dụ shortest path | Ví dụ trong dự án |
|---|---|---|---|
| 1 | **Đầu vào** (kiểu + ý nghĩa) | đồ thị, điểm đầu, điểm cuối | `user_id`, khoảng thời gian `[start, end)` |
| 2 | **Đầu ra** (kiểu + ý nghĩa) | độ dài đường đi ngắn nhất (`int`) | `list[Interval]` — mọi khoảng bận của user |
| 3 | **Cam kết** (điều luôn đúng về kết quả) | `-1` nếu không có đường | Đã gộp lịch học + lịch Google + hoạt động đã lên kế hoạch; giờ UTC; khoảng nửa mở |
| 4 | **Lỗi** (khi nào hàm từ chối) | `ValueError` nếu đỉnh không tồn tại | `NotFoundError` nếu user không tồn tại |

Ví dụ thật: M7 (gợi ý) gọi `profile.get_busy_intervals(db, user_id, start, end)` và nhận về `list[Interval]`. M7 **không cần biết** M8 lấy lịch học theo tuần rồi trải ra từng ngày thế nào, đọc lịch Google ở bảng nào, hay bỏ qua khoảng tự trùng (ADR-12) ra sao.

**Mục tiêu của chuẩn này:** với bất kỳ hàm public nào, một thành viên (hoặc AI assistant của họ) chỉ cần đọc **thẻ hàm** trong §5 là gọi đúng, không phải mở code hay module doc của người khác.

---

## 1. Chẩn đoán: vì sao hiện tại các module "đá nhau"

Sau khi đọc toàn bộ tài liệu, mình gom các xung đột thành **6 nguyên nhân gốc**. Mỗi quy tắc ở §2 xử lý một hoặc nhiều nguyên nhân này.

| # | Nguyên nhân gốc | Ví dụ cụ thể trong tài liệu | Hậu quả khi 9 AI assistant cùng sinh code |
|---|---|---|---|
| G1 | **Một khái niệm, nhiều tên/kiểu** | Ngày bắt đầu có 4 tên: `overall_start` (LLM), `start_at` (DTO), `start` (`ActivityField`), `start_date` (golden). `FieldWarning.field: str` nhưng `UncertainField.field: ActivityField`. Nhãn xung đột lịch có 3 kiểu viết | Mỗi người tự đặt tên, so sánh chuỗi bị lệch, test của M3 không khớp output của M2 |
| G2 | **Kiểu chưa định nghĩa hoặc "mở"** | `CurrentUser`, `FetchResult`, `DedupFeatures`, `GoogleTokens`, các class event, class lỗi chỉ có trong comment. `payload: dict`, `old/new: Any`, `list[tuple[str, int]]`, `components: dict[str, float]` | Mỗi AI tự bịa một hình dạng; dữ liệu JSONB không đọc lại được |
| G3 | **Phụ thuộc vòng** | M5↔M6 (badge ĐRL / đọc activity), M5↔M8 (hook điểm / tính *potential* cần participation), M7↔M8 (`invalidate_user_cache`), M1→M8 (login cần biết onboarding) | `ImportError` lúc khởi động; mỗi người né vòng theo một cách |
| G4 | **Trách nhiệm chồng lấn: không rõ ai quyết định** | Cả M6 và M9 đều chuẩn hóa URL. "Submitter only" được ghi ở cả M6 lẫn M9, mỗi bên lại nói bên kia kiểm. Học kỳ hiện tại có 2 nguồn (`terms.is_current` và `profile.current_term_id`). `needs_user_confirmation` có ở cả M2 lẫn M6 | Kiểm tra bị làm 2 lần hoặc 0 lần; kết quả không nhất quán |
| G5 | **Ngữ nghĩa ẩn** | Hàm nào commit, hàm nào không. `None` nghĩa là "không có", "không biết" hay "lỗi"? Khi nào raise, khi nào trả kết quả lỗi? Pipeline 5 activity lỗi 1 cái thì sao? | Mất dữ liệu khi rollback, `if result:` sai nghĩa |
| G6 | **Hàm cần nhưng không có trong contract** | M9 cần ghi `activity_source_links` (bảng của M6), tra activity theo URL; M7 cần biết activity nào "bị báo sai"; M5 cần hàm sweep; `SubmissionDTO` không có chỗ báo "URL này đã có trong catalog" | Người cần sẽ query thẳng bảng của module khác (vi phạm luật 4 của kiến trúc) |

---

## 2. Mười hai quy tắc chuẩn hóa (ai cũng phải theo)

### R1. Mỗi module chỉ có một "cửa"
Module khác chỉ được import `app/modules/<m>/service.py` và `app/contracts/*`. Không import `models`, `dedup.py`, `rules_engine.py`... của module khác. Ngoại lệ đã có: M6 đọc view `activity_drl_filter` (do M5 sở hữu). *(G3, G4)*

### R2. Qua biên module chỉ có kiểu "đóng"
Tham số và giá trị trả về của hàm public chỉ được là: DTO trong `app/contracts`, `StrEnum`, `UUID`, `datetime` (có timezone), `date`, `time`, `str`, `int`, `float`, `bool`, `None`, `list[...]` của các kiểu này, hoặc `dict[K, V]` khi `K` là `UUID`/enum/mã chuỗi và `V` là một trong các kiểu trên.
**Cấm:** ORM object, `Any`, `dict` không ghi kiểu, `tuple` (kể cả ở hàm pure: dùng model có tên). *(G2)*

### R3. Mỗi hàm public có một **thẻ hàm** (docstring theo mẫu)
```python
def get_busy_intervals(db: Session, user_id: UUID, start: datetime, end: datetime,
                       *, exclude_activity: ActivityDTO | None = None) -> list[Interval]:
    """[read] Mọi khoảng bận của user trong [start, end).

    Đầu vào : start < end, có timezone. exclude_activity: activity đang được kiểm tra (để không tự trùng).
    Đầu ra  : list[Interval] sắp theo start; UTC; nửa mở; kind ∈ {class, busy, google, activity}.
    Cam kết : gồm lịch thủ công + lịch Google + buổi của hoạt động planned/registered (trừ exclude_activity).
              Không gọi LLM. Không cần Google online (đọc bản đã đồng bộ).
    Lỗi     : ValidationError nếu start >= end.
    Tác dụng: không.
    """
```
5 dòng **Đầu vào / Đầu ra / Cam kết / Lỗi / Tác dụng** là bắt buộc. AI assistant phải sinh docstring theo mẫu này và người review kiểm tra nó khớp §5. *(G5)*

### R4. Mỗi hàm có đúng một **nhãn giao dịch**
| Nhãn | Nghĩa |
|---|---|
| `[pure]` | Không `db`, không mạng, không đồng hồ (thời gian truyền vào). Unit test được |
| `[read]` | Nhận `db`, chỉ đọc |
| `[write]` | Nhận `db`, ghi, **không commit** (route/job chủ trì transaction) |
| `[commits]` | Nhận `db`, tự commit (chỉ khi phải chắc chắn dữ liệu đã lưu trước bước sau, ví dụ raw trước khi lên lịch pipeline) |
| `[job]` | Không nhận `db`; tự mở session, tự commit; trả `int` = số bản ghi đã xử lý |
| `[handler]` | Subscriber của event; session riêng, idempotent, không bao giờ raise ra ngoài |
*(G5)*

### R5. Thứ tự tham số và tham số keyword-only
1. Thứ tự: `db, user_id (hoặc actor_user_id), <id đối tượng chính>, <DTO đầu vào>, *, <tùy chọn>`.
2. **Hàm có từ 2 tham số `UUID` trở lên thì các UUID phụ phải là keyword-only** (sau `*`). Type checker không phát hiện được việc truyền nhầm `participation_id` vào chỗ `activity_id`, nên keyword là cách duy nhất chặn lỗi này. ⚑ *(mới, không có trong đề xuất cũ)*
3. Hàm thao tác trên dữ liệu cá nhân **luôn** có `user_id` và chỉ chạm vào dòng của user đó. *(G5)*

### R6. Một từ vựng chung (định nghĩa một lần trong §3)
- **Tên field liên module = `ActivityField`.** Dùng cho uncertain, warning, missing, evidence, revision, conflict, report và nhãn golden. Ánh xạ sang cột DB: `FIELD_COLUMNS`; sang key LLM: `LLM_FIELD_KEYS`; sang nhãn tiếng Việt: `field_label()` của M1 (đọc `data/vocab/activity_fields.yaml`, file nhãn **duy nhất**).
- **Mọi tập giá trị cố định là `StrEnum`** (kể cả các tập đang là `Literal` hoặc chỉ nằm trong `CHECK`). Danh sách enum mới ở §3.1.
- **Thời gian:** luôn có timezone, lưu và truyền UTC, chỉ đổi sang giờ VN trong template. Khoảng thời gian luôn **nửa mở** `[start, end)`.
- **Điểm:** `float` 2 chữ số thập phân trong DTO; khoảng điểm dùng `PointRange(min, max)`.
- **Chuỗi phiên bản:** prompt `"<purpose>/vN"` (ví dụ `extraction/v3`); evaluator `"rules-<semver>+drl_tagger/vN"`; contracts `CONTRACTS_VERSION` (semver).
- **Chuỗi hiển thị** luôn có hậu tố `_vi` và do **module sở hữu dữ liệu** tạo ra (ví dụ M6 tạo `old_vi/new_vi` cho thay đổi field), module hiển thị không tự format lại. *(G1)*

### R7. Ý nghĩa của `None`, `[]` và "không tìm thấy"
| Trả về | Nghĩa duy nhất |
|---|---|
| `X \| None` | "Chưa có" là **trạng thái hợp lệ** và được ghi rõ trong thẻ hàm (ví dụ chưa kết nối Google, chưa có đánh giá) |
| `[]` | Đã kiểm tra, thực sự rỗng |
| raise `NotFoundError` | ID không tồn tại **hoặc** không thuộc quyền xem của người gọi |
Hàm `get_<x>(id)` không bao giờ trả `None` để báo "không tìm thấy". ⚑ *(mới)* *(G5)*

### R8. Thất bại dự kiến nằm trong kết quả, vi phạm điều kiện thì raise
- **Thất bại của dịch vụ bên ngoài mà người dùng cần thấy** (Gemini bận, fetch URL lỗi, Google token hết hạn) → hàm "tác vụ" **trả về DTO kết quả có trạng thái lỗi** và không raise: `extract → ExtractionResult.status`, `submit_url → SubmissionDTO.fetch_status`, `sync_busy_intervals → CalendarSyncResult.error_code`.
- **Người gọi vi phạm điều kiện** (sai quyền, sai trạng thái, input sai) → raise một lớp trong bảng lỗi §7.2.
Quy tắc này hợp thức hóa cách doc 03 đang làm, để không ai phải bọc `try/except` quanh `extract()`. ⚑ *(mới)* *(G5)*

### R9. Phụ thuộc một chiều theo tầng
Chỉ được gọi **xuống** tầng thấp hơn. Muốn báo cho tầng trên thì **phát event**. Cấm import "lười" trong thân hàm để né vòng. Bảng tầng ở §4. *(G3)*

### R10. Mỗi quyết định nghiệp vụ có đúng một chủ
Bảng "ai quyết định cái gì" ở §6. Module khác chỉ **đọc kết quả** của quyết định, không tính lại. *(G4)*

### R11. Lỗi chỉ dùng các lớp trong bảng §7.2
- Đối tượng người khác **không được thấy** (activity pending của người khác, task, report, lịch) → `NotFoundError` (404).
- Đối tượng **thấy được nhưng không được sửa** (activity đã publish của người khác) → `NotSubmitterError` (403).
- Đối tượng ở sai trạng thái → `InvalidStateError` (409, catalog), `InvalidTransitionError` (409, tracker), `TaskClosedError` (409, verification).

### R12. Stub phải kiểm tra được bằng máy
Stub D3 chỉ được viết `return load_fixture(<DTO>, "<tên>")`, đọc từ `tests/fixtures/contracts/<DTO>/<tên>.json`. CI validate mọi fixture bằng DTO tương ứng. Khi thay stub bằng code thật, **chữ ký giữ nguyên** (có test snapshot chữ ký, §8). *(G2, G6)*

---

## 3. Từ vựng chung — các kiểu mới/đổi (`app/contracts`)

### 3.1 Enum mới (`enums.py`)
```python
class ExtractionStatus(StrEnum):   OK="ok"; NOT_ACTIVITY="not_activity"; INVALID="invalid"; FAILED="failed"
class UncertaintyCode(StrEnum):    MISSING="missing"; YEAR_INFERRED="year_inferred"; DATE_UNPARSEABLE="date_unparseable"
                                   END_BEFORE_START="end_before_start"; EXCERPT_NOT_FOUND="excerpt_not_found"
                                   CONTRADICTORY_VALUES="contradictory_values"; POINTS_OVER_CATEGORY_MAX="points_over_category_max"
                                   CATEGORY_UNMAPPED="category_unmapped"; CAMPUS_UNMAPPED="campus_unmapped"
class WarningCode(StrEnum):        TOO_MANY_ACTIVITIES="too_many_activities"; TEXT_TRUNCATED="text_truncated"
                                   SESSION_OUTSIDE_RANGE="session_outside_range"; DEADLINE_AFTER_START="deadline_after_start"
                                   ENDS_SWAPPED="ends_swapped"; POINTS_INVALID="points_invalid"; TAG_DROPPED="tag_dropped"
                                   EXCERPT_DROPPED="excerpt_dropped"; TITLE_MISSING="title_missing"
class IntervalKind(StrEnum):       CLASS="class"; BUSY="busy"; GOOGLE="google"; ACTIVITY="activity"
class LLMPurpose(StrEnum):         EXTRACTION="extraction"; DRL_TAGGER="drl_tagger"; EMBEDDING="embedding"
                                   REGULATION_DRAFT="regulation_draft"; POSTER="poster"; TIMETABLE="timetable"; CHANGE_SUMMARY="change_summary"
class LLMCallStatus(StrEnum):      OK="ok"; INVALID="invalid"; ERROR="error"; CACHE_HIT="cache_hit"
class FeedbackStatus(StrEnum):     OPEN="open"; APPLIED="applied"; KEPT="kept"
class RegulationStatus(StrEnum):   DRAFT="draft"; ACTIVE="active"; ARCHIVED="archived"
class TermScope(StrEnum):          SEMESTER="semester"; SCHOOL_YEAR="school_year"
class BusySlotKind(StrEnum):       WEEKLY="weekly"; ONE_OFF="one_off"
class BusySlotSource(StrEnum):     MANUAL="manual"; TIMETABLE_IMPORT="timetable_import"
class EvidenceKind(StrEnum):       NOTE="note"; LINK="link"; FILE="file"
class CalendarErrorCode(StrEnum):  AUTH_EXPIRED="auth_expired"; UNAVAILABLE="unavailable"; NOT_CONFIGURED="not_configured"
class UserContextReason(StrEnum):  PROFILE="profile"; BUSY_SLOTS="busy_slots"; CALENDAR="calendar"; SCORES="scores"
                                   TARGET="target"; PARTICIPATION="participation"; HIDDEN="hidden"
```
`ActivityField.STATUS` **giữ lại nhưng chỉ dùng trong revision** (ghi lại việc hủy). Xung đột "bị hủy hay không" chỉ biểu diễn bằng cờ `cancellation_conflict`/`cancellation`, không dùng `STATUS` (đề xuất cũ D-35).

### 3.2 DTO chung mới/đổi (`common.py`)
```python
JsonValue = str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]

class CurrentUser(BaseModel):     id: UUID; email: str; display_name: str | None
class Interval(BaseModel):        start: datetime; end: datetime; kind: IntervalKind; label: str | None = None
                                  # label chỉ là phần chi tiết ("CTDL"); template ghép tiền tố theo kind
class ConflictSource(BaseModel):  kind: IntervalKind; label: str | None
class UncertainField(BaseModel):  field: ActivityField; code: UncertaintyCode; message_vi: str
class FieldWarning(BaseModel):    field: ActivityField | None; code: WarningCode; message_vi: str   # None = cả activity
class PointRange(BaseModel):      min: float; max: float
class Suggestion(BaseModel):      value: str; users: int
class FieldChange(BaseModel):     field: ActivityField; old: JsonValue; new: JsonValue; old_vi: str; new_vi: str
class ParsedDateTime(BaseModel):  value: datetime | None; has_time: bool; year_inferred: bool        # thay tuple
```

### 3.3 Đổi trong DTO hiện có (tóm tắt)
| DTO | Field | Trước | Sau |
|---|---|---|---|
| `NormalizedActivity`, `ActivityDTO` | `missing_fields` | `list[str]` | `list[ActivityField]` |
| `NormalizedActivity`, `ActivityDTO` | `field_evidence` | `dict[str, str]` | `dict[ActivityField, str]` |
| `ExtractionResult` | `status` | `Literal[...]` | `ExtractionStatus` |
| `ExtractionResult` | — | — | **+ `prompt_version: str`** |
| `SubmissionDTO` | — | — | **+ `existing_activity_id: UUID \| None`** (URL đã có trong catalog) ⚑ |
| `FieldConflict` | `existing/new` | `Any` | `JsonValue` + `existing_vi`, `new_vi` (M6 tạo) |
| `RevisionDTO` | `changes` | `FieldChange(field: str, Any)` | `list[FieldChange]` (§3.2) |
| `VerificationPayload`, `FieldReportSummary` | `suggestions` | `list[tuple[str, int]]` | `list[Suggestion]` |
| `ConflictResult` | `conflicts_with` | `list[str]` | `list[ConflictSource]` |
| `BusySlotDTO`, `BusySlotCreate` | `kind`, `source` | `Literal` | `BusySlotKind`, `BusySlotSource` |
| `RegulationDTO` | `term_scope` | `Literal` | `TermScope` |
| `UsefulGain` | `by_category` | `dict[str, float]` | `dict[str, PointRange]` |
| `RecommendationItem` | `components` | `dict[str, float]` | `RankComponents(drl, preference, schedule, location, urgency, certainty)` |
| `ParticipationDTO` | `status_history` | `list[dict]` | `list[StatusHistoryEntry(status, at)]` |
| `NotificationDTO` | `payload` | `dict` | `NotificationPayload` (§5, M4) |

### 3.4 Kiểu đang "chỉ có trong comment" → định nghĩa thật
```python
# ingestion.py
class FetchResult(BaseModel):     status: FetchStatus; text: str | None; final_url: str | None
                                  published_date: date | None; error_vi: str | None
# activity.py (M3 cần để chạy đánh giá dedup)
class DedupFeatures(BaseModel):   title: str; summary: str | None; organizer: str | None; campus_code: str | None
                                  online_platform: str | None; start_at: datetime | None; end_at: datetime | None
                                  canonical_url: str | None; embedding: list[float] | None
# calendar.py
class OAuthStart(BaseModel):      authorization_url: str; state: str; code_verifier: str   # thay tuple
class GoogleTokens(BaseModel):    refresh_token: str | None; access_token: str; scopes: list[str]; expires_at: datetime
# app/llm/schema.py
class PromptTemplate(BaseModel):  purpose: LLMPurpose; version: str; system: str; user_template: str
```

---

## 4. Tầng phụ thuộc và cách phá vòng

### 4.1 Bảng tầng (chỉ gọi xuống)
```
L0  M1   app/core, app/llm, app/contracts
L1  M3   quality.guardrails      · M4 drl.regulation · M4 notifications
L2  M2   extraction              · M7 calendar
L3  M6   catalog
L4  M5   drl.evaluation + scores
L5  M8   profile + tracker       · M9 ingestion + verification
L6  M7   recommendation
L7  web.py của mọi module (tầng ghép giao diện: được gọi service bất kỳ)
```
⚑ **Khác đề xuất cũ:** đề xuất cũ đặt `profile` ở L4 và `tracker` ở L5. Nhưng `profile.get_busy_intervals` phải đọc các participation planned/registered (dữ liệu của tracker), nên tách tầng sẽ tạo vòng **ngay trong M8**. Không module nào ở L4 trở xuống cần gọi `profile`: M5 nhận `term_id` qua tham số, còn trang dashboard/onboarding nằm ở L7. Vì vậy cả M8 nằm chung ở **L5**.

### 4.2 Phá từng vòng
| Vòng | Cách phá | Ai đổi gì |
|---|---|---|
| M5 ↔ M6 | M6 **không gọi** M5. `ActivitySummaryDTO.overall_basis` lấy từ view `activity_drl_filter`, thêm cột `overall_basis` vào view | M5 sửa view (doc 02 §4.6) |
| M5 ↔ M8 | ⚑ M8 gọi **một** hàm `drl.sync_participation_scores(db, snapshot)` sau **mọi** lần đổi trạng thái participation. M5 tự quyết định ghi, xóa hay thay dòng nào (ước tính *planned*, ước tính *attended*, điểm chính thức). M5 tự lưu ước tính planned vào bảng của mình (`score_entries.stage`), nên tính *potential* không cần đọc bảng của M8 | Thay 3 hook cũ (§5, M5); thêm cột `score_entries.stage` |
| M7-rec ↔ M8; M5 → M7-rec | Bỏ `invalidate_user_cache` khỏi contract. M5, M8, M7-calendar phát event `UserContextChanged(user_id, reason)`; M7-rec nghe để xóa cache. Event này thay luôn `CalendarSynced` | §7.1 |
| M1 → M8 | Login luôn redirect về `/`. Route `/` (M7, L7) xem `profile.get_profile(...).onboarding_completed` để redirect sang `/onboarding` | Sửa M01 §7 |

**Vì sao một hook đồng bộ trạng thái tốt hơn 3–5 hook delta (⚑):** với hook kiểu delta (`on_attended`, `on_unattended`...), M8 phải biết chuyển trạng thái nào thì ảnh hưởng điểm, tức là biết logic của M5. Còn `sync_participation_scores` nhận **ảnh chụp trạng thái hiện tại** và M5 làm cho sổ điểm khớp với ảnh chụp đó. M8 không cần biết gì về điểm. Gọi 2 lần vẫn cho cùng kết quả (idempotent), và sửa sai (`attended → missed`) không cần thêm hook riêng.

---

## 5. Thẻ interface hộp đen của từng module

Cách đọc: **Vào** = đầu vào; **Ra** = đầu ra; **Cam kết** = điều người gọi được phép tin; **Lỗi** = lớp lỗi có thể raise (R11). Những hàm không có trong thẻ là **nội bộ**: module khác không được gọi, kể cả khi file đó import được.

### M1 — Platform & LLM gateway (L0)
| Hàm | Nhãn | Vào → Ra | Cam kết | Lỗi |
|---|---|---|---|---|
| `get_db()` | infra | → `Iterator[Session]` | Commit khi route thành công, rollback khi lỗi | — |
| `require_user(request)` | infra | → `CurrentUser` | HTMX nhận `HX-Redirect`, HTML nhận redirect `/login` | `UnauthenticatedError` |
| `publish(db, event)` | write | `DomainEvent` → `None` | Handler chạy **sau commit**; rollback thì event bị hủy | — |
| `subscribe(event_type, handler)` | infra | → `None` | Handler lỗi không ảnh hưởng handler khác | — |
| `now()` / `to_local(dt)` | pure* | → `datetime` | UTC có timezone; test thay được bằng `freeze_now` | — |
| `encrypt_secret(b)` / `decrypt_secret(b)` | pure | `bytes → bytes` | Fernet, khóa `CALENDAR_TOKEN_KEY` | `ValidationError` khi token hỏng |
| **`canonicalize_url(url)`** | pure | `str → str` | **Nguồn duy nhất** để so sánh URL (chuyển về từ M6/M9) | `ValidationError` |
| **`activity_url(activity_id)`** | pure | `UUID → str` | URL tuyệt đối theo `PUBLIC_BASE_URL` | — |
| **`field_label(field)`** | pure | `ActivityField → str` | Nhãn tiếng Việt duy nhất (filter Jinja dùng cùng hàm) | — |
| `generate_structured(*, purpose, prompt_version, system_instruction, user_content, schema, temperature, cacheable)` | infra | → `LLMResult[T]` | Output đã validate theo `schema`; log + cache ghi bằng **session riêng, tự commit** | `LLMUnavailableError`, `LLMOutputInvalidError` |
| `embed_texts(texts, *, task)` | infra | `list[str] → list[list[float]]` | Cùng thứ tự với input, 768 chiều, đã chuẩn hóa L2 | `LLMUnavailableError` |
| `load_prompt(purpose, version)` | pure | → `PromptTemplate` | — | `NotFoundError` |

### M2 — Extraction (L2)
| Hàm | Nhãn | Vào → Ra | Cam kết | Lỗi |
|---|---|---|---|---|
| `extract(db, raw)` | write | `RawAnnouncementDTO → ExtractionResult` | **Không raise khi Gemini lỗi** (R8): trả `status=failed/invalid` + `error_message_vi`. Tối đa 5 activity, mỗi activity đã validate. Mọi field đáng ngờ đều có trong `uncertain_fields` kèm lý do tiếng Việt. Chỉ gửi văn bản công khai cho LLM. Ghi 1 dòng `extraction_runs` | `ValidationError` khi `raw.raw_text` rỗng |
| **`current_prompt_version()`** | pure | → `str` | Dạng `extraction/vN`, khớp `ExtractionResult.prompt_version` | — |
| `normalize(output, source_text, reference_date, regulation)` | pure | `ExtractionOutputLLM → list[NormalizedActivity]` | Dùng cho đánh giá của M3 ở chế độ replay | — |

Nội bộ (⚑ thu nhỏ bề mặt so với doc 03): `parse_local_datetime` (trả `ParsedDateTime`), `compute_confidence`, `uncertainty`. Chỉ test của M2 gọi.
**M2 không quyết định** activity có được publish hay không. `NormalizedActivity.needs_user_confirmation` chỉ là **đầu vào** cho M6 (§6).

### M3 — Quality & test infra (L1)
| Hàm | Nhãn | Vào → Ra | Cam kết |
|---|---|---|---|
| `prepare_untrusted_text(text, max_chars=20000)` | pure | `str → str` | NFC, bỏ ký tự điều khiển, cắt độ dài |
| `wrap_untrusted(text)` | pure | `str → str` | Bọc trong `<announcement>`, escape thẻ đóng giả mạo |
| `excerpt_in_source(excerpt, source_text, threshold=90)` | pure | → `bool` | So khớp mờ, chịu được khác biệt khoảng trắng/dấu |
| *Chỉ dùng trong test:* `load_fixture(DTO, name)`, `login_as`, `freeze_now`, `fake_calendar`, `contains_injected_value(output: BaseModel, markers)` | — | — | — |

M3 gọi: `extraction.extract/normalize`, `catalog.dedup_features/similarity/decide`, `drl.evaluate_with_rules`. Golden item dùng tên field của `NormalizedActivity` cho giá trị kỳ vọng và `list[ActivityField]` cho `should_flag_uncertain`; schema `data/golden/item.schema.json` được validate trong CI.

### M4 — Regulation & notifications (L1)
| Hàm | Nhãn | Vào → Ra | Cam kết | Lỗi |
|---|---|---|---|---|
| `get_active_regulation(db)` | read | → `RegulationDTO \| None` | `None` = chưa activate phiên bản nào (hợp lệ, R7). Có cache theo process | — |
| `get_regulation(db, regulation_version_id)` | read | → `RegulationDTO` | Đọc được cả phiên bản đã archive | `NotFoundError` |
| `map_category_alias(regulation, text)` | pure | `str \| None → str \| None` | Trả mã tiêu chí; `None` = không ánh xạ được | — |
| `check_explicit_claims(regulation, claims)` | pure | `list[ExplicitDRLClaim] → list[UncertainField]` | Chỉ trả `CATEGORY_UNMAPPED` / `POINTS_OVER_CATEGORY_MAX` trên field `explicit_drl` | — |
| `notify(db, user_id, type, *, activity_id, title_vi, message_vi, payload, due_at=None)` | write | → `None` | ⚑ **M4 tự tạo `dedupe_key`** từ `type` + id trong `payload` (bảng dưới). Người gọi không cần biết định dạng key. Gọi trùng thì bỏ qua, không lỗi | `ValidationError` khi payload thiếu id cần cho `type` |
| `cancel_pending(db, user_id, activity_id, types)` | write | → `int` | Chỉ hủy thông báo chưa gửi | — |
| `list_notifications(db, user_id, *, unread_only=False, limit=30)` / `unread_count` / `mark_read` / `mark_all_read` | read/write | → `list[NotificationDTO]` / `int` / `None` | Chỉ dữ liệu của user | `NotFoundError` |
| `deliver_due_notifications(now, *, startup=False)` | job | → `int` | Lúc khởi động: hủy nhắc nhở của activity đã kết thúc (`payload.activity_end_at`) rồi gửi phần còn lại một lần | — |
| `load_regulation_file`, `activate_version` | script | — | Chỉ script gọi. `activate_version` phát `RegulationActivated` | — |

```python
class NotificationPayload(BaseModel):
    link: str | None = None; task_id: UUID | None = None; session_id: UUID | None = None
    revision_id: UUID | None = None; field: ActivityField | None = None
    activity_end_at: datetime | None = None; changes: list[FieldChange] = []
```
| `type` | Payload bắt buộc có | `dedupe_key` do M4 tự tạo |
|---|---|---|
| `reminder_deadline` | `activity_end_at` | `reminder_deadline:{user}:{activity}:{due_at:%Y%m%dT%H%M}` |
| `reminder_start` | `activity_end_at`, `session_id` (hoặc None = cả activity) | `reminder_start:{user}:{activity}:{session or 'all'}:{due_at}` |
| `activity_changed` | `revision_id`, `changes` | `activity_changed:{user}:{revision}` |
| `time_unknown` | — | `time_unknown:{user}:{activity}` |
| `verification_needed` | `task_id` | `verification_needed:{task}` |
| `report_received` | `field` | `report_received:{user}:{activity}:{field}` |

### M5 — ĐRL evaluation & scores (L4)
| Hàm | Nhãn | Vào → Ra | Cam kết | Lỗi |
|---|---|---|---|---|
| `evaluate_activity(db, activity_id, *, force=False)` | write | → `EvaluationDTO \| None` | `None` = chưa có quy định active hoặc activity chưa publish. Không có ước tính nào thiếu rule. LLM không bao giờ sinh điểm | `NotFoundError` |
| `get_current_evaluation(db, activity_id)` | read | → `EvaluationDTO \| None` | `None` = chưa đánh giá | — |
| `get_current_evaluations(db, activity_ids)` | read | `list[UUID] → dict[UUID, EvaluationDTO]` | ID chưa có đánh giá thì **không có key**. Gọi 1 lần cho cả danh sách | — |
| `get_evaluation(db, evaluation_id)` | read | → `EvaluationDTO` | Đọc được đánh giá cũ (DRL-05) | `NotFoundError` |
| `evaluate_with_rules(activity, features, organizer_level, regulation)` | pure | → `list[AwardOptionDTO]` | Không bao giờ rỗng (ít nhất 1 option `unknown`) | — |
| `compute_useful_gain(evaluation, summary, role=PARTICIPANT)` | pure | `EvaluationDTO \| None, ScoreSummary → UsefulGain` | Đã áp trần theo tiêu chí và tổng 100. `evaluation=None` → gain 0, `uncertain=True` | — |
| `get_score_summary(db, user_id, term_id)` | read | → `ScoreSummary` | ⚑ **Luôn trả về** (fail soft): chưa có quy định → `categories=[]`, `regulation_code=None`. Đã áp trần | — |
| `list_score_entries` / `add_score_entry` / `update_score_entry` / `delete_score_entry` | read/write | → `ScoreEntryDTO` ... | Chỉ cho phép `self_reported`/`official`. Phát `UserContextChanged(SCORES)` | `ValidationError` (vượt trần), `NotFoundError` |
| `set_target(db, user_id, term_id, target_total, *, per_category=None)` | write | → `None` | Phát `UserContextChanged(TARGET)` | `ValidationError` |
| **`sync_participation_scores(db, snapshot)`** ⚑ | write | `ParticipationSnapshot → None` | Idempotent: sổ điểm khớp **trạng thái hiện tại** của participation (bảng dưới). Thay `on_participation_attended/unattended`, `record_official_result` | `ValidationError` (thiếu điểm khi `confirmed`) |
| **`sweep_unevaluated(now)`** | job | → `int` | Đánh giá các activity đã publish nhưng chưa có đánh giá hiện hành | — |

```python
class ParticipationSnapshot(BaseModel):
    user_id: UUID; participation_id: UUID; term_id: UUID; activity_id: UUID
    status: ParticipationStatus; role: ParticipantRole
    evaluation_id: UUID | None                 # đánh giá lúc lên kế hoạch; None = dùng đánh giá hiện hành
    official_points: list[OfficialPoints] | None = None   # bắt buộc khi status=confirmed
```
| `snapshot.status` | M5 làm cho sổ điểm thành |
|---|---|
| `interested`, `withdrawn` | Không có dòng ước tính nào của participation này |
| `planned`, `registered` | Có ước tính `stage=planned` (tính vào *potential*) |
| `attended` | Có ước tính `stage=attended` (tính vào *expected*), không còn dòng planned |
| `missed` | Như `withdrawn` (xóa ước tính) |
| `confirmed` | Ước tính bị đánh dấu superseded + các dòng `official` từ `official_points` |
| `not_awarded` | Ước tính bị đánh dấu superseded, không có dòng official |

### M6 — Catalog & dedup (L3)
| Hàm | Nhãn | Vào → Ra | Cam kết | Lỗi |
|---|---|---|---|---|
| `upsert_from_extraction(db, activity, *, raw_announcement_id, submitter_user_id, source_url)` | write | `NormalizedActivity → UpsertOutcome` | `UpsertOutcome.needs_user_confirmation` là **quyết định cuối cùng** (đã gộp độ chắc của M2 + trùng lặp + xung đột). Không bao giờ merge chỉ vì trùng tiêu đề. Xung đột từ nguồn khác **không được áp dụng**, chỉ trả trong `conflicts`. Giá trị do user xác nhận không bị AI ghi đè | — |
| `create_manual_activity(db, submitter_user_id, edit, *, raw_announcement_id=None)` | write | `ActivityEdit → UpsertOutcome` | Mọi field có nguồn `user`; vẫn chạy kiểm tra trùng | `ValidationError` (`details` theo `ActivityField`) |
| `get_activity(db, activity_id, *, viewer_user_id)` | read | → `ActivityDTO` | Activity pending chỉ submitter xem được | `NotFoundError` |
| `get_activities(db, activity_ids)` | read | → `list[ActivityDTO]` | Giữ **đúng thứ tự** input; ID không tồn tại/chưa publish thì bị **bỏ qua** (độ dài có thể nhỏ hơn input) | — |
| `search_activities(db, query)` | read | `ActivitySearchQuery → Page[ActivitySummaryDTO]` | Chỉ published/cancelled | — |
| `list_recommendable_activities(db, now)` | read | → `list[ActivityDTO]` | Đã publish, chưa kết thúc, chưa hủy | — |
| **`find_by_canonical_url(db, url, *, viewer_user_id)`** | read | → `UUID \| None` | Tự chuẩn hóa URL bằng `canonicalize_url` | — |
| **`link_source(db, activity_id, *, raw_announcement_id, url)`** | write | → `None` | Idempotent (dùng cho kết quả `reused_previous`) | `NotFoundError` |
| `list_revisions(db, activity_id)` | read | → `list[RevisionDTO]` | Mỗi `FieldChange` có sẵn `old_vi/new_vi` | — |
| `publish_activity(db, actor_user_id, activity_id, *, edit, confirmed_fields)` | write | → `ActivityDTO` | **M6 kiểm tra actor là submitter** (R10). Field được xác nhận/sửa chuyển sang nguồn `user`. Phát `ActivityPublished` | `NotSubmitterError`, `InvalidStateError` |
| `merge_into(db, actor_user_id, from_activity_id, *, into_activity_id, field_choices)` | write | → `RevisionDTO \| None` | `None` = không có giá trị nào đổi. `from` → rejected(merged). Phát `ActivityMerged` (+ `ActivityChanged`) | `NotSubmitterError`, `InvalidStateError` |
| `apply_user_changes(db, actor_user_id, activity_id, edit, *, reason)` | write | → `RevisionDTO \| None` | ⚑ `actor_user_id: UUID \| None` (`None` chỉ khi `reason=REPORT_CORRECTION` tự áp dụng vì submitter đã xóa tài khoản) | `NotSubmitterError`, `ValidationError` |
| `set_cancelled(db, actor_user_id, activity_id, *, source_raw_announcement_id)` / `reject_activity(db, actor_user_id, activity_id, *, reason)` | write | → `RevisionDTO` / `None` | Phát `ActivityCancelled` / không phát event | `InvalidStateError` |
| **`dedup_features(activity, embedding)`** | pure | `NormalizedActivity \| ActivityDTO → DedupFeatures` | M3 dựng feature mà không cần biết cách tính bên trong | — |
| `similarity(a, b)` / `decide(sim, *, same_url, dates_disjoint)` | pure | → `SimilarityBreakdown` / `DuplicateDecision` | Ngưỡng đọc từ `dedup.yaml` | — |

Nội bộ: `merge_plan`, `MergePlan`, việc tạo embedding, URL canonical (dùng hàm của M1).

### M7a — Google Calendar (L2)
| Hàm | Nhãn | Vào → Ra | Cam kết | Lỗi |
|---|---|---|---|---|
| `is_configured()` | pure* | → `bool` | — | — |
| `get_connection(db, user_id)` | read | → `CalendarConnectionDTO \| None` | `None` = chưa kết nối | — |
| `start_oauth(user_id)` | pure* | → `OAuthStart` | Route lưu `state` + `code_verifier` vào session | `CalendarNotConfiguredError` |
| `finish_oauth(db, user_id, *, code, state, expected_state, code_verifier)` | commits | → `CalendarConnectionDTO` | Lưu refresh token **đã mã hóa**, đồng bộ một lần, phát `UserContextChanged(CALENDAR)` | `ValidationError` (sai state), `CalendarUnavailableError` |
| `list_calendars(db, user_id)` / `select_calendars(db, user_id, calendar_ids)` | read / commits | → `list[CalendarInfo]` / `CalendarConnectionDTO` | Tên lịch chỉ để hiển thị, không lưu | `NotFoundError` |
| `sync_busy_intervals(db, user_id)` | commits | → `CalendarSyncResult` | **Không raise khi Google lỗi** (R8): `ok=False`, `error_code: CalendarErrorCode`. Thay toàn bộ khoảng bận cũ | `NotFoundError` (chưa kết nối) |
| `list_busy_intervals(db, user_id, start, end)` | read | → `list[Interval]` | `kind=GOOGLE`, `label=None`. **Chỉ đọc DB, không gọi mạng** | — |
| `disconnect(db, user_id)` | commits | → `None` | Thu hồi token (cố gắng) + xóa hết dữ liệu lịch | — |
| `google_calendar_link(activity, session, activity_url)` / `build_ics(activity, sessions, activity_url)` | pure | → `str \| None` / `str` | `None` = chưa có giờ bắt đầu | — |
| `sync_stale_connections(now)` | job | → `int` | — | — |

### M7b — Recommendation (L6)
| Hàm | Nhãn | Vào → Ra | Cam kết | Lỗi |
|---|---|---|---|---|
| `check_eligibility(profile, constraints)` | pure | → `EligibilityResult` | Điều kiện chỉ có dạng văn bản tự do → `UNKNOWN` | — |
| `get_recommendations(db, user_id, filters=None)` | read | → `RecommendationList` | Xếp hạng tất định; mỗi item 2–4 lý do + mọi cảnh báo bắt buộc; không gửi dữ liệu cá nhân cho LLM | — |
| `explain_for_user(db, user_id, activity_id)` | read | → `RecommendationItem \| None` | `None` = activity không thuộc diện gợi ý (đã kết thúc, đã hủy, pending). Kiểm tra trùng lịch có loại trừ chính activity đó | — |
| `hide_activity(db, user_id, activity_id)` / `mark_not_interested(db, user_id, tag)` | write | → `None` / `ProfileDTO` | Phát `UserContextChanged(HIDDEN)` / M8 phát `PROFILE` | `NotFoundError` |

Nghe: `UserContextChanged`, `ActivityMerged`. `invalidate_user_cache` bị bỏ khỏi contract.

### M8 — Profile, schedule, tracker (L5)
| Hàm | Nhãn | Vào → Ra | Cam kết | Lỗi |
|---|---|---|---|---|
| **`resolve_term(db, user_id)`** | read | → `TermDTO` | **Cách duy nhất** để lấy "học kỳ của user": `profile.current_term_id` nếu có, ngược lại học kỳ `is_current` | — |
| `get_term_for(db, when)` | read | `datetime \| None → TermDTO \| None` | `None` = ngoài mọi học kỳ hoặc `when=None` | — |
| `get_profile(db, user_id)` / `update_profile(db, user_id, update)` | read* / write | → `ProfileDTO` | Tự tạo hồ sơ rỗng nếu chưa có. Update phát `UserContextChanged(PROFILE)` | `ValidationError` |
| `list_busy_slots` / `add_busy_slot` / `delete_busy_slot` | read/write | → `BusySlotDTO` ... | Phát `UserContextChanged(BUSY_SLOTS)` | `ValidationError` (qua đêm), `NotFoundError` |
| `get_busy_intervals(db, user_id, start, end, *, exclude_activity=None)` | read | → `list[Interval]` | Xem ví dụ thẻ ở R3 | `ValidationError` |
| `detect_conflict(busy, activity, *, selected_session_ids=None)` | pure | → `ConflictResult` | **Không bao giờ trả `CONFLICT` khi chưa rõ giờ** | — |
| `check_conflict(db, user_id, activity, *, selected_session_ids=None)` | read | → `ConflictResult` | = `get_busy_intervals(exclude_activity=activity)` + `detect_conflict` | — |
| `track(db, user_id, activity_id)` | write | → `ParticipationDTO` | Idempotent, trạng thái `interested` | `NotFoundError` |
| `transition(db, user_id, participation_id, req)` | write | `TransitionRequest → ParticipationDTO` | Sau khi chuyển trạng thái: gọi `drl.sync_participation_scores`, lên lịch/hủy nhắc nhở qua M4, phát `UserContextChanged(PARTICIPATION)`. Tất cả trong **cùng transaction** | `InvalidTransitionError`, `NotFoundError` |
| `get_participation` / `list_participations` / `get_participation_for_activity` | read | → `ParticipationDTO` / list / `\| None` | `None` = user chưa theo dõi activity này | `NotFoundError` |
| `add_evidence_note(db, user_id, participation_id, kind, text)` | write | `EvidenceKind` → `None` | — | `NotFoundError` |

Nội bộ: `schedule_reminders_for`, `list_tracker_user_ids` (chỉ handler của M8 dùng).

### M9 — Ingestion & verification (L5)
| Hàm | Nhãn | Vào → Ra | Cam kết | Lỗi |
|---|---|---|---|---|
| `submit_text(db, user_id, text, *, source_url=None)` | commits | → `SubmissionDTO` | Lưu raw **trước** mọi lời gọi LLM. Cùng hash + cùng `current_prompt_version()` → `reused_previous` | `TextTooShortError`, `TextTooLongError` |
| `submit_url(db, user_id, url)` | commits | → `SubmissionDTO` | Fetch lỗi nằm trong `fetch_status`/`fetch_error_vi` (R8). URL đã có trong catalog → `existing_activity_id` | `ValidationError` (URL sai cú pháp) |
| `refetch_activity_source(db, user_id, activity_id)` | commits | → `SubmissionDTO` | Áp chính sách "cùng URL, bản mới thắng" | `NotFoundError` |
| `get_submission(db, user_id, raw_announcement_id)` / `get_raw_text(db, raw_announcement_id)` | read | → `SubmissionDTO` / `str \| None` | — | `NotFoundError` |
| `process_raw_announcement(raw_announcement_id)` | job | → `None` | Idempotent. ⚑ **Mỗi activity chạy trong một SAVEPOINT**: lỗi ở activity nào thì chỉ outcome của activity đó là `failed`. `raw.status=done` khi ít nhất 1 activity thành công | — |
| `list_open_tasks(db, user_id)` | read | → `list[VerificationTaskDTO]` | — | — |
| `get_confirmation_view(db, user_id, activity_id)` / `submit_confirmation(db, user_id, activity_id, answer)` | read / write | → `ConfirmationView` / `ConfirmationResult` | **M9 kiểm tra trạng thái task**, M6 kiểm tra quyền submitter (R10) | `TaskClosedError`, `NotFoundError`, `ValidationError` |
| `submit_feedback(db, user_id, activity_id, kind, *, field=None, suggested_value=None)` / `get_feedback_summary(db, activity_id, *, viewer_user_id)` | write / read | → `FeedbackSummary` | Không bao giờ lộ danh tính người báo | `DuplicateFeedbackError`, `NotSubmitterError` |
| **`list_reported_activity_ids(db, activity_ids)`** ⚑ | read | `list[UUID] → list[UUID]` | Những activity đang có banner "có người báo sai". Gọi 1 lần cho cả danh sách (M7 cần cho cảnh báo bắt buộc; doc 03 chưa có hàm này) | — |
| `answer_report(db, user_id, task_id, decision)` | write | → `ConfirmationResult` | — | `TaskClosedError`, `NotFoundError` |
| `expire_tasks(now)` | job | → `int` | — | — |

Nội bộ (⚑ thu nhỏ so với doc 03): `create_task`, `fetch_url`. Chỉ pipeline của M9 dùng.

---

## 6. Ai quyết định cái gì (một quyết định, một chủ)

| Quyết định | Chủ duy nhất | Người khác đọc qua |
|---|---|---|
| Field nào không chắc chắn | M2 (+ M4 kiểm tra điểm tường minh trong lúc trích xuất) | `NormalizedActivity.uncertain_fields` → `ActivityDTO.uncertain_fields` |
| Activity có cần user xác nhận không | **M6** | `UpsertOutcome.needs_user_confirmation` (M9 chỉ đọc cờ này) |
| Trùng lặp: same / possible / different | M6 | `UpsertOutcome.decision` |
| Người này có phải submitter không | **M6** | Lỗi `NotSubmitterError` |
| Task còn mở không | **M9** | Lỗi `TaskClosedError` |
| URL chuẩn hóa | **M1** | `canonicalize_url` |
| Nhãn tiếng Việt của field | **M1** | `field_label` |
| Học kỳ của user | **M8** | `resolve_term` |
| Điểm ĐRL của activity | M5 | `EvaluationDTO`, view `activity_drl_filter` |
| Điểm của user (confirmed/expected/potential) | M5 | `ScoreSummary` |
| Trùng lịch | M8 | `ConflictResult` |
| Khi nào nhắc và nhắc ai | M8 | gọi `notify` |
| Gửi thông báo, chống trùng | M4 | `notify` tự tạo `dedupe_key` |
| Thứ hạng gợi ý | M7 | `RecommendationList` |
| Cache gợi ý hết hạn khi nào | M7 | nghe `UserContextChanged` |

---

## 7. Event và lỗi (bản chốt)

### 7.1 Event (`app/contracts/events.py`)
```python
class DomainEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    occurred_at: datetime

class ActivityPublished(DomainEvent):   activity_id: UUID; actor_user_id: UUID | None
class ActivityChanged(DomainEvent):     activity_id: UUID; revision_id: UUID; changes: list[FieldChange]
                                        significant: bool; drl_relevant: bool; summary_vi: str | None
                                        actor_user_id: UUID | None
class ActivityCancelled(DomainEvent):   activity_id: UUID; revision_id: UUID; actor_user_id: UUID | None
class ActivityMerged(DomainEvent):      from_activity_id: UUID; into_activity_id: UUID; actor_user_id: UUID
class RegulationActivated(DomainEvent): regulation_version_id: UUID
class UserContextChanged(DomainEvent):  user_id: UUID; reason: UserContextReason
```
`ActivityChanged` mang sẵn `changes` (kèm `old_vi/new_vi`), nên M8 dựng thông báo "cũ → mới" mà không phải gọi ngược M6. ⚑ Bỏ `changed_fields` vì nó suy ra được từ `changes` (một thông tin chỉ lưu một chỗ).

| Event | Phát | Nghe |
|---|---|---|
| `ActivityPublished` | M6 | M5 (đánh giá) |
| `ActivityChanged` | M6 | M5 (nếu `drl_relevant`), M8 (nếu `significant`) |
| `ActivityCancelled` | M6 | M8 |
| `ActivityMerged` | M6 | M7b, M8, M9 |
| `RegulationActivated` | M4 | M5 |
| `UserContextChanged` | M5, M7a, M8, M7b (hidden) | M7b |

### 7.2 Lỗi (`app/core/errors.py`)
| Code | Class | HTTP | Raise bởi |
|---|---|---|---|
| `VALIDATION_ERROR` | `ValidationError` | 422 | mọi module (`details` theo `ActivityField` khi liên quan field) |
| `NOT_FOUND` | `NotFoundError` | 404 | mọi module |
| `UNAUTHENTICATED` | `UnauthenticatedError` | 401 | M1 |
| `RATE_LIMITED` | `RateLimitedError` | 429 | M1 |
| `INVALID_STATE` | `InvalidStateError` | 409 | M6 (mới, thay việc M6 raise `TASK_CLOSED`) |
| `INVALID_TRANSITION` | `InvalidTransitionError` | 409 | M8 |
| `TASK_CLOSED` | `TaskClosedError` | 409 | M9 |
| `NOT_SUBMITTER` | `NotSubmitterError` | 403 | M6, M9 |
| `DUPLICATE_FEEDBACK` | `DuplicateFeedbackError` | 409 | M9 |
| `TEXT_TOO_SHORT` / `TEXT_TOO_LONG` | `TextTooShortError` / `TextTooLongError` | 422 | M9 |
| `LLM_UNAVAILABLE` / `LLM_INVALID_OUTPUT` | `LLMUnavailableError` / `LLMOutputInvalidError` | 503 / 502 | M1 (M2 bắt và chuyển thành `status`) |
| `CALENDAR_NOT_CONFIGURED` / `CALENDAR_AUTH_EXPIRED` / `CALENDAR_UNAVAILABLE` | `CalendarNotConfiguredError` / `CalendarAuthExpiredError` / `CalendarUnavailableError` | 503 / 409 / 503 | M7a |
| `INTERNAL` | `AppError` | 500 | — |

`UNSUPPORTED_SOURCE` / `FETCH_FAILED` / `BLOCKED_URL` **không còn là exception** mà là giá trị của `FetchStatus` trong `SubmissionDTO` (R8). Fetch lỗi là kết quả bình thường mà người dùng cần thấy kèm form nhập tay.

---

## 8. Ghép các hộp đen: các luồng chính chỉ dùng thẻ hàm

Các luồng dưới đây chỉ dùng tên hàm và kiểu trong §5, không cần biết bên trong module. Nếu viết được như vậy thì interface đã đủ.

**Luồng 1 — Gửi thông báo dạng text (M9 điều phối)**
```
route POST /submit/text
  sub = ingestion.submit_text(db, user.id, text)                       → SubmissionDTO        [commits]
background process_raw_announcement(raw_id):
  res = extraction.extract(db, raw)                                    → ExtractionResult
  if res.status != OK: outcome NOT_ACTIVITY / FAILED; stop
  for a in res.activities:                                             (mỗi a một SAVEPOINT)
      out = catalog.upsert_from_extraction(db, a, raw_announcement_id=…, submitter_user_id=…, source_url=…)
                                                                       → UpsertOutcome
      if out.needs_user_confirmation: tạo task (nội bộ M9) + notifications.notify(VERIFICATION_NEEDED, payload.task_id)
      outcome = map(out)                                               → PipelineOutcome
```

**Luồng 2 — User xác nhận**
```
view = verification.get_confirmation_view(db, user.id, activity_id)    → ConfirmationView
res  = verification.submit_confirmation(db, user.id, activity_id, answer)
         ├─ catalog.publish_activity(...)  → event ActivityPublished → drl.evaluate_activity
         ├─ catalog.merge_into(...)        → event ActivityMerged    → M7b, M8, M9 handlers
         └─ catalog.reject_activity(...)
```

**Luồng 3 — Gợi ý (M7b), không có dữ liệu cá nhân nào đi tới LLM**
```
profile  = profile.get_profile(db, uid);   term = profile.resolve_term(db, uid)
summary  = drl.get_score_summary(db, uid, term.id)
busy     = profile.get_busy_intervals(db, uid, now, now + 60d)
cands    = catalog.list_recommendable_activities(db, now)  − tracked − hidden
evals    = drl.get_current_evaluations(db, ids)                         → dict[UUID, EvaluationDTO]
reported = verification.list_reported_activity_ids(db, ids)
per a:   check_eligibility(profile, a.eligibility); detect_conflict(busy, a);
         compute_useful_gain(evals.get(a.id), summary) → RankComponents → rank_score → reasons_vi
```

**Luồng 4 — Theo dõi → tham gia → có kết quả (M8 ↔ M5)**
```
p = tracker.transition(db, uid, pid, TransitionRequest(to_status=PLANNED, selected_session_ids=…))
      ├─ ev = drl.get_current_evaluation(db, activity_id)              (lưu ev.id làm evaluation_at_planning)
      ├─ drl.sync_participation_scores(db, ParticipationSnapshot(status=PLANNED, evaluation_id=ev.id, …))
      ├─ notifications.notify(REMINDER_START, payload=NotificationPayload(session_id=…, activity_end_at=…), due_at=…)
      └─ publish(UserContextChanged(user_id=uid, reason=PARTICIPATION))
… → ATTENDED → sync_participation_scores(status=ATTENDED)
… → CONFIRMED → sync_participation_scores(status=CONFIRMED, official_points=[…])
```

**Luồng 5 — Hai người báo sai → submitter chấp nhận → người theo dõi được báo**
```
verification.submit_feedback(…) ×2 → task REPORT_RESOLUTION + notify(REPORT_RECEIVED, payload.field)
verification.answer_report(db, submitter, task_id, ReportDecision(decision="accept", edit=…))
   → catalog.apply_user_changes(…, reason=REPORT_CORRECTION) → event ActivityChanged(changes=[…])
   → handler M8: notify(ACTIVITY_CHANGED, payload=NotificationPayload(revision_id, changes)) cho người planned/registered
```

---

## 9. Đối chiếu với đề xuất cũ (41 mục)

| Nhóm đề xuất cũ | Kết luận |
|---|---|
| D-1…D-7 (kiểu chưa định nghĩa) | **Chấp nhận**, viết ở §3.4 và §7. Thêm `OAuthStart`, `ParsedDateTime` (thay tuple) |
| D-8…D-11 (hàm thiếu cho M9) | **Chấp nhận**: `current_prompt_version`, `link_source`, `find_by_canonical_url`, `canonicalize_url` ở M1. **Bổ sung** `SubmissionDTO.existing_activity_id` |
| D-12, D-14 (hook M5) | **Thay thế** ⚑ bằng một hàm `sync_participation_scores(snapshot)` (§4.2) |
| D-13 (sweep) | **Chấp nhận** |
| D-15 (giá trị cũ → mới) | **Chấp nhận** dạng nhét `changes` vào event; `FieldChange` có thêm `old_vi/new_vi` ⚑ |
| D-16 (học kỳ) | **Chấp nhận**: `resolve_term` là cách duy nhất |
| D-17…D-23 (tên field) | **Chấp nhận**. D-20: key của `report_fields.yaml` ⊆ `ActivityField`, bỏ "Khác" ở P0 |
| D-24 (payload thông báo, dedupe) | **Chấp nhận và mở rộng** ⚑: M4 tự tạo `dedupe_key`, người gọi không truyền |
| D-25…D-28 | **Chấp nhận** |
| D-29…D-31 (commit, savepoint, session của gateway) | **Chấp nhận** (R4, Luồng 1, thẻ M1) |
| D-32…D-36 | **Chấp nhận** (§6, `INVALID_STATE`, `actor_user_id: UUID \| None`, giữ `STATUS` chỉ cho revision) |
| D-37…D-41 | **Chấp nhận** (§3.1, R6, HX-Trigger theo đề xuất cũ D-39, `ActivityCardExtras`, `activity_url`) |
| Phân tầng B.2 | **Sửa** ⚑: M8 nằm chung một tầng L5 |
| **Mới trong bản này** | R5.2 (keyword-only cho UUID), R7 (nghĩa của `None`), R8 (thất bại dự kiến nằm trong kết quả), `list_reported_activity_ids`, `get_score_summary` fail soft, thu nhỏ bề mặt public (M2, M8, M9) |

---

## 10. Cách cả nhóm áp dụng

### 10.1 Trình tự (trước freeze D3)
1. **M1** mở issue "Contract change: I/O standard v1.3". Mỗi chủ module duyệt **thẻ của mình ở §5** và các mục **⚑**; trả lời trong 4 giờ.
2. M1 cập nhật doc 03 (§2–§7 của tài liệu này) và doc 02 (cột `score_entries.stage`, view `activity_drl_filter` + `overall_basis`, các CHECK sinh từ enum).
3. M1 merge `app/contracts/*` + migration + snapshot chữ ký. Mỗi người viết stub bằng `load_fixture` (R12).
4. Bump `CONTRACTS_VERSION = "1.3.0"`, ghi vào `CHANGELOG.md`.

### 10.2 Test tự động giữ cho contract không bị lệch (M3 thêm vào CI, không cần dependency mới)
| Test | Bắt được lỗi gì |
|---|---|
| `test_signatures.py`: `inspect.signature` mọi hàm trong `service.py` so với snapshot | AI tự ý đổi chữ ký |
| `test_layering.py`: quét import bằng `ast`, so với bảng tầng §4.1 | Vòng phụ thuộc, import nội bộ module khác |
| `test_no_open_types.py`: duyệt `model_fields` của mọi DTO, cấm `Any`/`dict` trần/`tuple` | Vi phạm R2 |
| `test_fixtures.py`: mọi `tests/fixtures/contracts/<DTO>/*.json` validate được | Stub sai hình dạng |
| `test_vocab_sync.py`: key YAML (`activity_tags`, `activity_fields`, `report_fields`) so với enum | Lệch tên giữa YAML và enum |
| `test_events.py`: mọi event có ít nhất 1 subscriber; handler không raise | Event phát ra mà không ai nghe |
| `test_enum_checks.py`: CHECK trong migration = giá trị `StrEnum` | DB và code lệch nhau |

### 10.3 Dán vào đầu prompt của AI assistant (thêm vào `AGENTS.md`)
```
Khi gọi module khác: CHỈ dùng hàm có trong "thẻ interface" (doc 03 §4 / proposals §5).
Không mở hay import code bên trong module khác. Không tự đặt tên field: dùng ActivityField.
Không dùng dict/Any/tuple ở chữ ký public. UUID phụ phải là keyword-only.
Mọi hàm public phải có docstring 5 dòng: Đầu vào / Đầu ra / Cam kết / Lỗi / Tác dụng.
Nếu thấy thiếu hàm hoặc kiểu: DỪNG, viết "CONTRACT GAP: <mô tả>" để người dùng mở change request.
```

### 10.4 Checklist cho người review (thêm vào PR template)
- [ ] Mọi hàm public mới/sửa có trong §5 (hoặc có change request đã duyệt).
- [ ] Docstring theo mẫu R3; nhãn giao dịch đúng R4.
- [ ] Không import ngoài `service.py`/`contracts` của module khác; không gọi lên tầng trên (R9).
- [ ] `None`/`[]`/exception đúng nghĩa R7–R8; lỗi thuộc bảng §7.2.
- [ ] Chuỗi hiển thị có hậu tố `_vi` và do module sở hữu dữ liệu tạo.
