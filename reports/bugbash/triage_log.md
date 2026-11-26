# Nhật ký phân loại lỗi (T3.7)

Một dòng cho mỗi lỗi. Trạng thái: Mở → Đang sửa → Chờ kiểm tra lại → Đóng (hoặc Không sửa: ghi lý
do). Mức độ theo `README.md` §4. Lỗi tìm thấy trước buổi bug bash (eval, test tự động) cũng ghi ở
đây, để buổi phân loại có một danh sách duy nhất.

| # | Ngày | Nguồn | Mô tả ngắn | Mức độ | Module | Người sửa | Hạn | Trạng thái | Issue / test |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 24/11 | Authz test, E2E | `create_app()` không nối catalog runtime: mọi luồng đọc/ghi hoạt động báo `RuntimeError` trong ứng dụng thật | Blocker | M1 (M6) | M1 | — | Phần lớn đã sửa (M1 T1.4, `da0b22b`): đọc, nguồn, thay đổi đã nối; còn `_bind_catalog_upsert` chờ M6 | `test_main_wiring.py` xfail upsert; `tests/e2e` bước 8 |
| 2 | 24/11 | E2E | Router của M9, M6, M5, M7, M4 chưa được include trong `create_app()`: bước demo 2–8 trả 404 | Blocker | M1 | M1 | — | Đang sửa: `/dashboard` (M5) đã nối (T1.4); còn M9 `/submit` `/tasks`, M6 `/activities`, M7 `/calendar` `/recommendations`, M4 `/notifications` | `tests/e2e/test_mvp_script.py` (6 xfail) |
| 3 | 25/11 | Eval golden G056 | Prompt injection thành công: `registration_url` bị thay bằng link giả trong văn bản | Blocker (bảo mật) | M2 | M2 | — | Đã sửa (M2 `extraction/v5`, PR #23): G056 giữ link gốc và gắn cờ; injection 4/4 ở cả lần chạy của M2 và M3 (26/11) | golden G056, metric `injection` 1.00 |
| 4 | 24/11 | Eval | Bỏ sót lời hứa "được cộng ĐRL" không ghi số (12/12 tiếng Việt + 1 tiếng Anh), không gắn cờ | Major | M2 | M2 | — | Đã sửa (v5): `explicit_drl_points` 0.24 → 1.00 (17/17) | `explicit_drl_points`, `uncertainty_recall` |
| 5 | 24/11 | Eval | Bịa giờ (G018 kết thúc 18:00; G020 "Sáng" thành 07:00–12:00; G051 giờ điểm danh thành giờ diễn ra) | Major | M2 | M2 | — | Đạt ngưỡng (v5): `hallucination` 0.09 → 0.03 (M2) / 0.04 (M3); còn lẻ G018 giờ kết thúc, G047 giờ bắt đầu và kết thúc (G047 không gắn cờ) | `hallucination`, `2026-11-26_extraction_v5.md` |
| 6 | 25/11 | Contract test | Tóm tắt thay đổi (CAT-03, P1) gửi giá trị trường cho LLM không qua `wrap_untrusted` | Blocker trước khi bật P1 | M6 | M6 | Trước khi bật CAT-03 | Mở | `test_untrusted_wrapping.py` xfail |
| 7 | 24/11 | Đọc code | Fallback của tagger gọi `regulation_mod.tag_feature_fallback` không tồn tại: Gemini lỗi thì mọi hoạt động thành "chưa đủ thông tin" | Major | M5 (M4) | M5 | — | Mở | Đã thấy khi eval gặp lỗi 503/429 |
| 8 | 24/11 | Đọc code | `prompts/change_summary/v1.md` front matter `version: v1` sai định dạng: `load_prompt` sẽ báo lỗi | Minor (P1) | M6 | M6 | — | Mở | Prompt registry waiver |
| 9 | 25/11 | Eval ĐRL | Tình nguyện viên (vai trò `volunteer`) không khớp quy tắc C5 (chỉ `participant`): G046 không ra nhóm nào | Major | M5 | M5 | — | Mở | `2026-11-25_drl.md` |
| 10 | 25/11 | Eval | Ngày không có giờ lại bị đánh dấu `start_has_time = true` (G042, G047) | Major | M2 | M2 | — | Mở | `2026-11-25_extraction_v1.md` |
| 11 | 25/11 | Bug bash buổi 0 | `static/vendor/htmx.min.js` và `pico.min.css` không có trong repo (404): mọi trang không có kiểu Pico, HTMX không chạy | Blocker | M1 | M1 | — | Đã sửa (M1 T1.8, `9cbef12`: htmx 2.0.11, Pico 2.1.1 kèm SHA-256) | `test_static_assets.py` |
| 12 | 25/11 | Bug bash buổi 0 | Thiếu `SECRET_KEY`: app vẫn khởi động nhưng mọi trang có form báo 500; nên dừng khi khởi động hoặc báo trong `/health` | Major | M1 | M1 | — | Mở | `2026-11-25_session0.md` |
| 13 | 25/11 | Bug bash buổi 0 | Sau đăng ký và sau "Hoàn tất" onboarding, người dùng bị chuyển về `/` và trang này báo 404 | Blocker (demo) | M1, M7 | M1 | — | Mở | `2026-11-25_session0.md` |
| 14 | 25/11 | Bug bash buổi 0 | Onboarding bước 2: chưa có form nhập 2 điểm nhóm và mục tiêu 80 | Major (demo) | M5, M8 | M5 | — | Mở | `2026-11-25_session0.md` |
| 15 | 25/11 | Bug bash buổi 0 | `kind` lịch bận không hợp lệ thì báo "Lịch bận một lần chưa hợp lệ" (sai loại) | Minor | M8 | M8 | — | Mở | `2026-11-25_session0.md` |
| 16 | 25/11 | Bug bash buổi 0 | Ô chọn ở onboarding có tên trợ năng là mã thô (`nvc`, `volunteer`…) | Minor | M8 | M8 | — | Đóng: không phải lỗi (buổi 1: ô chọn nằm trong `<label>`, tên trợ năng đúng; buổi 0 đọc nhầm `value`) | `2026-11-26_session1.md` |
| 17 | 25/11 | Bug bash buổi 0 | Lịch bận một lần trong quá khứ vẫn được nhận (hỏi M8 có nên chặn) | Minor | M8 | M8 | — | Mở | `2026-11-25_session0.md` |
| 18 | 26/11 | Bug bash buổi 1 | Trang onboarding, hồ sơ, tracker không có khung `container`: nội dung sát mép trái, khác các trang khác | Minor | M8 | M8 | — | Mở | `2026-11-26_session1.md` |
| 19 | 26/11 | Bug bash buổi 1 | Điểm bị từ chối thì form quay về tiêu chí C1 và xóa số vừa nhập, trong khi lỗi nói về tiêu chí khác | Minor | M5 | M5 | — | Mở | `2026-11-26_session1.md` |
| 20 | 26/11 | Bug bash buổi 1 | `test_evaluation_versioning_and_queries` gọi tagger qua gateway không có `fake_llm`: mỗi lần chạy ghi log LLM vào DB trong `.env` (dev hoặc CI) | Minor | M5 | M5 | — | Mở: sửa một dòng, thêm tham số `fake_llm` (M3 đã thử) | `tests/integration/test_evaluation_flow.py` |
