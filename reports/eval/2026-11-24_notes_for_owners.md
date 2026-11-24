# Ghi chú từ M3 sau lần eval trích xuất đầu tiên (24/11/2026)

Nguồn số liệu: [2026-11-23_extraction_v1.md](2026-11-23_extraction_v1.md). Gemini
`models/gemini-3.5-flash-lite`, prompt `extraction/v1`, 44 item, một lần chạy, chấm lại sau khi
M3 sửa 2 lỗi metric (giờ kết thúc 23:59 theo IO-33; dấu câu trong tiêu đề). Nhãn golden vẫn là
bản nháp, chưa có người duyệt. Mỗi mục dưới đây do đúng chủ module quyết định; M3 không sửa code
hay prompt của module khác.

## M2 — Trích xuất

### 1. ĐRL không ghi số bị bỏ hoàn toàn (0/12)

- 12 thông báo có câu "Sinh viên tham gia sẽ được cộng ĐRL" (không có số điểm). Kết quả không có
  mục `explicit_drl` nào và không có cảnh báo `excerpt_not_found`, nên Gemini không trả ra mục nào,
  không phải Python loại bỏ.
- Không bị gắn cờ, nên người gửi không được hỏi lại. `uncertainty_recall` = 0.19 chủ yếu vì lỗi
  này.
- Nguyên nhân có khả năng nhất (`prompts/extraction/v1.md`): dòng 66 yêu cầu thêm mục khi văn bản
  hứa ĐRL, nhưng dòng 68–72 chỉ mô tả số điểm (`points_text` là "cụm từ nêu điểm", `excerpt` là
  "đoạn chứa điểm"), và quy tắc 4 (dòng 20) nói "chỉ chép điểm văn bản ghi rõ".
- Contract không cần đổi: `LLMExplicitDRL` cho phép `points_min/points_max = null`; `_claims`
  trong `normalize.py` giữ mục đó; M5 (`normalize_explicit_claims`) xử lý được mục không có điểm.

Đề xuất:

1. `prompts/extraction/v2.md`: nói rõ "hứa ĐRL mà không có số thì vẫn thêm mục, điểm null,
   `points_text` và `excerpt` là câu nhắc ĐRL", kèm một ví dụ; sửa quy tắc 4 cho khớp; ghi rõ
   "bị trừ điểm rèn luyện", "ngày CTXH", "kết quả ĐRL" không phải lời hứa (G027 có câu "bị trừ").
2. Lưới an toàn bằng Python: hoạt động + văn bản có lời hứa ĐRL (cộng / được / tích lũy đi với
   ĐRL, DRL, điểm rèn luyện; không tính "trừ") + `explicit_drl` rỗng → gắn cờ `explicit_drl` với
   `UncertaintyCode.MISSING` và lý do tiếng Việt. Danh sách từ khóa đặt trong `data/`. Chỉ gắn
   cờ, không để Python tự tạo mục ĐRL. Trên lần chạy này, riêng bước này đưa
   `uncertainty_recall` từ 4/21 lên khoảng 16/21.
3. Sau `v2`: thử rẻ bằng `--limit 9` (G001–G009 có 8 item ĐRL), rồi chạy đủ 44 item một lần và
   commit báo cáo (AGENTS.md §4.9).

### 2. Giờ bị bịa hoặc lệch, không bị gắn cờ

| Item | Văn bản | Kết quả | Gắn cờ |
|---|---|---|---|
| G018 | không ghi giờ kết thúc | kết thúc 18:00 | không |
| G032 | kết thúc 11g00 | kết thúc 11:30 | không |
| G020 | "Sáng ngày 19/04" | 07:00–12:00 (trái dòng 48 của prompt) | có |

Giờ kết thúc không có `field_evidence` (chỉ có title, overall_start, location_text), nên Python
không kiểm tra được. Thêm bằng chứng cho `overall_end` là thay đổi contract (frozen): cần change
request qua M1.

`hallucination` = 0.09 (4/47), ngưỡng ≤ 0.05.

## M5 — ĐRL

1. **Cần `tag_activity` trong `drl.service`.** M05 §9 yêu cầu đo độ chính xác thật của tagger
   trên 20 item golden cùng M3 (≥ 70% chứa đúng nhóm). Nhưng Module_IO_Rules §10.3 chỉ cho script
   eval gọi `drl.service.evaluate_with_rules`, và `tag_activity` chưa có trong `service.py`. Hai
   tài liệu đang mâu thuẫn; cần M5 (và M1 cho contract) quyết định. Phía M3 đã sẵn sàng: nhãn
   `expected_category_codes` cho 25 hoạt động và phần chấm điểm
   `app/modules/quality/drl_eval.py`.
2. **Duyệt nhãn nhóm ĐRL (bản nháp của M3).**
   - C2 (hội thảo, workshop, tư vấn hướng nghiệp): G005–G013, G031, G032.
   - C3 (ngày hội việc làm, ngày truyền thống, hội thao): G019–G023, cả 3 hoạt động của G024.
   - Chưa chắc: tham quan công ty (G001–G004, G029, G030) đang gán C2; có thể là C3.
   - Chưa gắn nhãn vì không rõ: lễ tốt nghiệp (G018, G025, G026), G014–G017, G027, G028, G043,
     G044.
3. Bộ golden thiếu hoạt động thuộc C1, C4, C5 (hiến máu, tình nguyện, quyên góp…) và chưa có
   thông báo nào ghi số điểm. M3 sẽ bổ sung khi có thông báo thật.

## M1 — Khung ứng dụng

- `app/main.py` mới gọi `tracker_handlers.register()`. Chưa có `drl.handlers.register()` và chưa
  lên lịch job `drl.jobs.sweep_unevaluated`, nên hoạt động được đăng nhưng chưa được ước tính ĐRL
  tự động. Theo đầu file `main.py`, đây là phần còn lại của T1.4.
- Khi xong, M3 thêm integration test: văn bản → chờ xác nhận → xác nhận → đăng → có đánh giá ĐRL
  (M03 §9).

## M9 — Xác nhận

- Nếu M2 thêm lưới an toàn ở mục 1, người gửi sẽ thấy `explicit_drl` bị gắn cờ. Trong
  `app/modules/verification/` chưa thấy chỗ nào xử lý `explicit_drl`: người dùng có thêm hoặc sửa
  được mục ĐRL không?
