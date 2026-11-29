# Bug bash, buổi 2 (phần M3 chạy trước) — 29/11/2026

Người thử: M3. Thời lượng khoảng 60 phút. Ứng dụng chạy trên máy của M3 tại `http://127.0.0.1:8003`,
code **`main` mới nhất (`e9f4550`)**: có T1.4 nối `/notifications` (#35), ING-03 phương án B (#36),
`extraction/v7` (#34), `drl_tagger/v2` (#9), quy chế chính thức của M4 (#39). Không gộp nhánh nào của M3.

Buổi 2 đầy đủ (D12–D13, cả nhóm, trên máy demo) vẫn theo `README.md`. Buổi này thử trước các phần đã nối
từ sau buổi 1 và kiểm tra lại các lỗi còn mở, để buổi của cả nhóm có danh sách sẵn.

Môi trường:

- `LLM_MODE=replay` (như máy demo), `GOOGLE_CALENDAR_MODE=fake`, `SHOW_LLM_LOG_PAGE=true`.
- `SECRET_KEY` tạm, sinh ngẫu nhiên khi khởi động, không lưu ở đâu.
- Quy chế đang kích hoạt trong DB local: `HCMUS-DRL-2026-COMBINED` (không có banner TEST).
- DB local đã có 12 hoạt động demo (`seed_demo.py --activities`, chạy 28/11 với `LLM_MODE=fake`).
- Tài khoản thử, chỉ có trong DB local: A `bb2.a@example.com`, mật khẩu `BugBash2-A-local-2026`.

Kết quả tự động (cùng ngày, nhánh `m3/e2e-step4` = `main` + PR 2): E2E bước 1–8 chạy qua app thật với
Gemini giả; 4515 test đạt, 3 xfail (đều chờ M7). Buổi này vì vậy tập trung vào trình duyệt và các đường
mà E2E không đi qua.

## Kết quả checklist

| ID | Kết quả | Ghi chú |
|---|---|---|
| A1 | **Đạt** (phần đăng ký) | Đăng ký xong vào thẳng `/onboarding` (#13 vẫn tốt) |
| A2, A9, A10 | Chặn | M7: menu có "Gợi ý" (`/recommendations`) và "Lịch" (`/calendar`) nhưng cả hai trả **404** (#2) |
| A4 | **Lỗi** (#27, #26) | Văn bản mới với `replay`: "Hệ thống AI đang bận, vui lòng thử lại sau." (không có trong cache, đúng thiết kế). Nút "Đây là hoạt động (Nhập thủ công)" mở form có cả nội dung gốc, nhưng **gửi form luôn lỗi 422** "Phiên làm việc không hợp lệ" (#26) |
| A8 | **Đạt** | Link Facebook: "Trang này (Facebook/Zalo/…) không hỗ trợ đọc tự động. Hãy dán nội dung thông báo." |
| A12 (khung ĐRL) | **Đạt** | Hoạt động hiến máu: "5 điểm · Từ thông báo" kèm câu trích nguyên văn, tách riêng "C4 5–15 điểm · Ước tính" kèm căn cứ quy chế (Khoản 4.3 Mục 4 Phụ lục QĐ 1028). Phần ước tính dùng bảng dự phòng vì seed chạy với `LLM_MODE=fake` (xem "Việc cho ngày demo") |
| B2 | **Đạt** | "Hội thảo AI": "Nội dung thông báo quá ngắn (tối thiểu 30 ký tự)." |
| B3 | **Đạt** | `127.0.0.1:8003`, `localhost:5432`: "Cổng kết nối không được phép"; `169.254.169.254`, `192.168.1.1`: "Địa chỉ IP nội bộ hoặc đặc biệt bị chặn để bảo mật (SSRF)."; `file:///etc/passwd`: "Chỉ hỗ trợ đường dẫn http:// hoặc https:// công khai." |
| C3 | **Đạt** | `/dev/llm-logs`: 50 dòng gần nhất chỉ có `drl_tagger` (49) và `extraction` (1); không có email hay tên của tài khoản thử |
| C6 | **Đạt** | POST không có `csrf_token` tới `/submit/text`, `/submit/url`, `/activities/{id}/feedback`, `/tracker/track/{id}`, `/notifications/read-all`, `/reports/{id}`, `/confirm/{id}`, `/activities/new`, `/activities/{id}/refetch`: đều 422 "Phiên làm việc không hợp lệ" |
| `/regulation` | **Đạt** | Quy chế chính thức `HCMUS-DRL-2026-COMBINED`, 5 nhóm, tổng trần 100, mỗi quy tắc có căn cứ |
| `/activities` | **Đạt** | 12 hoạt động demo, sắp theo ngày, có nhãn "Từ thông báo" / "Ước tính" |
| `/notifications` | **Đạt** | Trang trống có hướng dẫn; luồng có thông báo đã chạy ở E2E bước 7 |
| `/sources` (ING-03) | **Đạt**, có ghi chú | Đọc được trang Trường và Đoàn trường. Trang khoa CNTT báo "Không thể tải trang web này": **chính trang `fit.hcmus.edu.vn` đang lỗi** ("HTTP Error 500.30", kể cả `robots.txt`), app xử lý đúng. Danh sách Đoàn trường có cả bài từ năm 2022 (thứ tự của trang nguồn; ghi chú cho M9, không phải lỗi) |

## Kiểm tra lại lỗi còn mở

| # | Kết quả |
|---|---|
| 2 | **Phần M4 đã sửa** (`/notifications` 200). Còn M7: `/recommendations`, `/calendar` 404, nhưng **đã có trên menu** |
| 13 | **Vẫn tốt** |
| 15 | **Vẫn lỗi**: `kind=monthly` vẫn báo "Lịch bận một lần chưa hợp lệ." (M8) |
| 17 | **Vẫn còn**: lịch bận một lần 01/01/2020 vẫn được lưu (M8 chưa quyết) |
| 18 | **Vẫn còn**: `/onboarding`, `/profile`, `/tracker` không có `<main class="container">`; các trang khác đều có |

## Lỗi mới (đã thêm vào `triage_log.md`)

| # | Mức độ | Lỗi |
|---|---|---|
| 26 | **Blocker (demo)** | Form "Nhập hoạt động thủ công" (`/activities/new`, M9) luôn bị từ chối CSRF (422). Ô `csrf_token` có trong form nhưng **giá trị rỗng**: `ingestion/manual_form.html` import macro `components/activity_form.html` bằng `{% from ... import render_activity_form %}` **không có `with context`**, nên macro không thấy biến `csrf_token`. Đây là đường dự phòng duy nhất khi AI lỗi hoặc không có trong cache. Sửa một dòng: `{% from "components/activity_form.html" import render_activity_form with context %}`, kèm một test POST form có token |
| 27 | **Major (rủi ro demo)** | Khóa cache `replay` của trích xuất có **ngày tham chiếu** (prompt v7: "Reference date (publication or submission date)", ngày gửi theo giờ Việt Nam). Cache làm nóng ngày D14 sẽ **không trúng** khi demo ngày D15: thông báo gửi lại hiện "Hệ thống AI đang bận". Cần M1 và M4 (demo lead) chọn: làm nóng cache **sáng D15** trên máy demo, hoặc demo với `LLM_MODE=real` và giữ `replay` làm dự phòng; ghi vào kịch bản demo |

## Việc cho ngày demo (M4, M1)

1. **Seed lại với Gemini thật hoặc `replay` đã làm nóng**: 12 hoạt động demo hiện có ước tính ĐRL từ bảng
   dự phòng vì seed chạy với `LLM_MODE=fake` (ví dụ hiến máu được ước tính như tình nguyện C4 5–15).
2. Làm nóng cache theo #27, đúng ngày demo.
3. Ẩn hoặc chú thích "Gợi ý" và "Lịch" trên menu nếu M7 chưa xong trước D13, để không bấm vào trang 404
   lúc demo.
4. Kiểm tra lại `fit.hcmus.edu.vn` trước buổi demo; nếu trang khoa còn lỗi, demo ING-03 bằng nguồn khác.

## Việc tiếp theo

- M9 sửa #26 trong ngày (Blocker), M3 kiểm tra lại.
- M1 và M4 quyết #27 trước D13.
- Buổi 2 đầy đủ (D12–D13): chạy lại checklist A, B, C trên máy demo với `sv1`–`sv4`, tập trung vào A7,
  A11, A12 (bằng tay, cả nhóm) và B5, B7, B8, B10, B11, B12, C1, C2, C4, C5, C7.
