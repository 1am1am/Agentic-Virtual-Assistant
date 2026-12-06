# Tổng hợp lỗi, bất cập luồng & hạn chế kỹ thuật (Audit 05–06/12/2026)

> **Mốc đối chiếu:** `main` @ `0f1091b` (sau khi đã merge Plan 4A `#85`, bộ fix M6 `#86`, backup/hardening `#87–#89`).
> Tài liệu này gom ngắn gọn các lỗi và bất cập đã xác minh trên toàn hệ thống theo **từng owner** để cả nhóm nắm rõ, đối chiếu trực tiếp với mã lỗi `#28–#35` trong [`reports/bugbash/triage_log.md`](../../reports/bugbash/triage_log.md).

---

## 1. Đã khắc phục & đồng bộ ngay trong PR này

- **Bug `#28` (bảo mật fail-open khi gửi lại nguyên văn — `app/modules/ingestion/service.py`):** đổi `_create_reused_previous_submission` sang *fail-closed* — nếu gặp lỗi lúc đọc trạng thái hoạt động (`get_activity_for_admin`), hệ thống ẩn `activity_id = None` thay vì rơi vào nhánh `else` trả nút *"Xem hoạt động đã có"*.
- **Đồng bộ [`docs/02_Database_Design.md`](../02_Database_Design.md) với migration `0004_moderation.py`:** bổ sung đầy đủ `pending_review` (`activities.status`), `admin_rejected` (`activities.reject_reason`), `admin_moderation` (`activity_revisions.reason`), `moderation_decision` (`notifications.type`) và cập nhật quy tắc `INV-10`.

---

## 2. Việc cần phối hợp theo từng owner (sau mốc thứ Ba 08/12)

### M9 (Ingestion, Verification & Moderation UI)
- **`#30` Thông báo nhắc xác nhận & trạng thái trang kết quả gửi bài:**
  - Thông báo nhắc xác nhận của task đã đóng vẫn còn trên chuông và mở lại link cũ trả `409` *(đã có code trên nhánh `m9/confirmation-flow-diff-notif-cleanup` `dbe5f39e3`, chưa rebase lên `main`)*.
  - Trang kết quả `/submissions/{raw_id}` vẫn hiện *"Cần kiểm tra thông tin"* sau khi bài đã công bố hoặc đã gộp (mở link bản nháp đã gộp trả `404`).
- **`#31` Màn nghi trùng Cùng/Khác, tô chữ khác nhau & trang đích sau xác nhận:**
  - Trên `main` hiện vẫn gộp câu hỏi *Cùng/Khác* chung với form sửa bản nháp, chọn *Cùng* gộp thẳng chưa hỏi từng trường khác biệt, và chưa có diff highlight *(nhánh `dbe5f39e3` đã triển khai tách 2 bước + diff highlight + `compare_for_merge`)*.
  - Cần rebase `m9/confirmation-flow-diff-notif-cleanup` lên `main` mới, đồng bộ `compare_for_merge` với helper chuẩn hóa định dạng/thứ tự buổi trong `catalog/upsert.py`, và thống nhất trang đích sau xác nhận tay về `/submissions/{raw_id}` (chốt hướng dừng ở trang kết quả để user tự chọn xem bài nào).
  - Nhánh cũ `m9/plan4a-moderation` không cần merge nữa vì Plan 4A đã tích hợp và merge ở PR `#85`.

### M1 + M4 + M3 (Platform, Notifications, Regulation & Tests)
- **`#29` Job nền APScheduler chen log vào `doctest`:** khi chạy full pytest trên máy local có DB mặc định chưa migrate, job `notifications-deliver-due` có thể kích hoạt và in `ERROR app.jobs: ProgrammingError` đúng lúc `doctest` hứng `stdout` (`tests/unit/quality/test_dedup_eval.py::test_doctests_pass`). Cần tắt hoặc cô lập scheduler nền trong fixture test.
- **`#35` Prompt front matter `prompts/regulation_draft/v1` (M4):** khai báo `version: v1` bị `app.llm.prompts.load_prompt` từ chối (tương tự Bug `#8` của M6 trước đây).

### Moderation / Plan 4A nâng cấp & Đề xuất mở rộng (M6 + M9 + M1)
- **`#32` Chống spam nút Báo sai ẩn bài:** ngưỡng `escalate_after_reports = 2` hiện chưa kiểm tuổi tài khoản ≥ 24 giờ và chưa giới hạn lượt báo sai/ngày → 2 tài khoản mới tạo có thể báo sai hàng loạt để kéo bài công khai về hàng đợi Admin.
- **`#33` Trải nghiệm Admin với bài nhiều nguồn:** màn `/admin/moderation` mới hiển thị bản thông báo gốc đầu tiên; đề xuất bổ sung danh sách bản gốc phụ dạng thu gọn, nút *"Sửa nhanh"* bài chờ duyệt, và (về sau) nút *"Tách nguồn"* phòng trường hợp dedup gộp nhầm 2 sự kiện khác nhau.
- **`#34` Đề xuất mở rộng — bảo vệ bài đã công khai trước chỉnh sửa từ người ngoài:** hiện khi gửi trùng bài đã `PUBLISHED` có trường mâu thuẫn, luồng P0 vẫn hỏi chính người vừa gửi chọn giữ cũ/lấy mới. Đề xuất giữ nguyên bản công khai hiện ngoài trang chủ và đưa đề xuất sửa sang hàng đợi Admin duyệt *(cần chốt chính sách + schema giữa M1, M6, M9)*.

### Plan 4B — Tích hợp Crawler Facebook (M9 + M6 + người làm crawler)
- Worker ngoài đã có trên `main` (`#81`) và PR `#84` đang mở; phần nhận trong app chưa làm (`POST /internal/ingest/facebook` ký HMAC ≤ 4 MB, CLI `import_facebook`, bảng ảnh tạm `raw_media` + CR ngoại lệ IO-57, job `process-ingest-queue` dùng `FOR UPDATE SKIP LOCKED`, và truyền `page_id` vào đếm nguồn độc lập / `trusted_sources`).

---

## 3. Hạn chế kỹ thuật đã biết của M6 (ghi nhận cho Workshop & lộ trình sau)

- **Hoạt động nhiều buổi (`sessions`):** hiện trả xung đột theo nguyên bộ lịch (giữ nguyên toàn bộ lịch cũ hoặc thay bằng lịch mới) để đảm bảo an toàn ID buổi và dữ liệu tracker; `SessionEdit` chưa có `campus_code`.
- **Điều kiện tham dự chuỗi chuyên đề:** `AttendanceRequirement` chưa hỗ trợ đếm ngưỡng dạng *"tham gia tối thiểu $k/n$ buổi"* (ví dụ 2/3 buổi).
- **So sánh trường văn bản khi gộp trùng:** chủ đích không hardcode bảng từ viết tắt và không gọi thêm Gemini API cho từng cặp trường (tránh tốn quota key free và tránh hiểu nhầm cặp đổi nghĩa như `và`/`hoặc`); chỉ chuẩn hóa định dạng thuần túy (Unicode, khoảng trắng, dấu `—`/`:`/`-`, thứ tự buổi), còn khác biệt câu chữ thật đẩy sang xác nhận người dùng.
- **Trọng số `dedup.yaml` & model embedding:** hiện tinh chỉnh trên tập đánh giá nhỏ (57 thông báo); cần benchmark thêm khi có tập dữ liệu thật lớn hơn.
- **4 test PostgreSQL Unix-socket của Catalog (`tests/integration/catalog/test_catalog_postgres.py`):** opt-in qua biến `CAMPUSQUEST_TEST_PG_SOCKET_DIR` nên bị skip ở lượt pytest mặc định.
