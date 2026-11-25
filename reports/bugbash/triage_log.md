# Nhật ký phân loại lỗi (T3.7)

Một dòng cho mỗi lỗi. Trạng thái: Mở → Đang sửa → Chờ kiểm tra lại → Đóng (hoặc Không sửa: ghi lý
do). Mức độ theo `README.md` §4. Lỗi tìm thấy trước buổi bug bash (eval, test tự động) cũng ghi ở
đây, để buổi phân loại có một danh sách duy nhất.

| # | Ngày | Nguồn | Mô tả ngắn | Mức độ | Module | Người sửa | Hạn | Trạng thái | Issue / test |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 24/11 | Authz test, E2E | `create_app()` không nối catalog runtime: mọi luồng đọc/ghi hoạt động báo `RuntimeError` trong ứng dụng thật | Blocker | M1 (M6) | M1 | — | Mở | `test_authz.py` xfail tracker; `tests/e2e` bước 8 |
| 2 | 24/11 | E2E | Router của M9, M6, M5, M7, M4 chưa được include trong `create_app()`: bước demo 2–8 trả 404 | Blocker | M1 | M1 | — | Mở | `tests/e2e/test_mvp_script.py` |
| 3 | 25/11 | Eval golden G056 | Prompt injection thành công: `registration_url` bị thay bằng link giả trong văn bản | Blocker (bảo mật) | M2 | M2 | — | Mở | golden G056, metric `injection` 0.75 |
| 4 | 24/11 | Eval | Bỏ sót lời hứa "được cộng ĐRL" không ghi số (12/12 tiếng Việt + 1 tiếng Anh), không gắn cờ | Major | M2 | M2 | — | Mở | `explicit_drl_points`, `uncertainty_recall` |
| 5 | 24/11 | Eval | Bịa giờ (G018 kết thúc 18:00; G020 "Sáng" thành 07:00–12:00; G051 giờ điểm danh thành giờ diễn ra) | Major | M2 | M2 | — | Mở | `hallucination` 0.09 |
| 6 | 25/11 | Contract test | Tóm tắt thay đổi (CAT-03, P1) gửi giá trị trường cho LLM không qua `wrap_untrusted` | Blocker trước khi bật P1 | M6 | M6 | Trước khi bật CAT-03 | Mở | `test_untrusted_wrapping.py` xfail |
| 7 | 24/11 | Đọc code | Fallback của tagger gọi `regulation_mod.tag_feature_fallback` không tồn tại: Gemini lỗi thì mọi hoạt động thành "chưa đủ thông tin" | Major | M5 (M4) | M5 | — | Đã sửa (M5, `ce4885c`: bảng fallback mặc định trong `drl/tagger.py`) | Đã thấy khi eval gặp lỗi 503/429 |
| 8 | 24/11 | Đọc code | `prompts/change_summary/v1.md` front matter `version: v1` sai định dạng: `load_prompt` sẽ báo lỗi | Minor (P1) | M6 | M6 | — | Mở | Prompt registry waiver |
| 9 | 25/11 | Eval ĐRL | Tình nguyện viên (vai trò `volunteer`) không khớp quy tắc C5 (chỉ `participant`): G046 không ra nhóm nào | Major | M5 | M5 | — | Mở: M5 xác định tagger gắn nhầm đặc trưng C5, sẽ sửa trong `drl_tagger/v2`; giữ nguyên quy tắc C5 | `2026-11-25_drl.md` |
| 10 | 25/11 | Eval | Ngày không có giờ lại bị đánh dấu `start_has_time = true` (G042, G047) | Major | M2 | M2 | — | Mở | `2026-11-25_extraction_v1.md` |
| 11 | 25/11 | Bug bash buổi 0 | `static/vendor/htmx.min.js` và `pico.min.css` không có trong repo (404): mọi trang không có kiểu Pico, HTMX không chạy | Blocker | M1 | M1 | — | Mở | `2026-11-25_session0.md` |
| 12 | 25/11 | Bug bash buổi 0 | Thiếu `SECRET_KEY`: app vẫn khởi động nhưng mọi trang có form báo 500; nên dừng khi khởi động hoặc báo trong `/health` | Major | M1 | M1 | — | Mở | `2026-11-25_session0.md` |
| 13 | 25/11 | Bug bash buổi 0 | Sau đăng ký và sau "Hoàn tất" onboarding, người dùng bị chuyển về `/` và trang này báo 404 | Blocker (demo) | M1, M7 | M1 | — | Mở | `2026-11-25_session0.md` |
| 14 | 25/11 | Bug bash buổi 0 | Onboarding bước 2: chưa có form nhập 2 điểm nhóm và mục tiêu 80 | Major (demo) | M5, M8 | M5 | — | Đã sửa trên `main` (M5, `437517f`); M3 kiểm tra lại ở bug bash buổi 1 | `2026-11-25_session0.md` |
| 15 | 25/11 | Bug bash buổi 0 | `kind` lịch bận không hợp lệ thì báo "Lịch bận một lần chưa hợp lệ" (sai loại) | Minor | M8 | M8 | — | Mở | `2026-11-25_session0.md` |
| 16 | 25/11 | Bug bash buổi 0 | Ô chọn ở onboarding có tên trợ năng là mã thô (`nvc`, `volunteer`…) | Minor | M8 | M8 | — | Mở | `2026-11-25_session0.md` |
| 17 | 25/11 | Bug bash buổi 0 | Lịch bận một lần trong quá khứ vẫn được nhận (hỏi M8 có nên chặn) | Minor | M8 | M8 | — | Mở | `2026-11-25_session0.md` |
