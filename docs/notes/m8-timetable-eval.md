# M8 — đánh giá đọc thời khóa biểu bằng AI (prompt `timetable/v1`)

Chưa bật `FEATURE_TIMETABLE_PARSE` ở production cho tới khi mục "Kiểm tra thật" được điền.

## 3 fixture (LLM giả, `tests/unit/profile/test_timetable_llm.py`)

| Fixture | Đầu vào | Số buổi mong đợi | Số buổi LLM trả | Dòng bị loại | Rơi về quy tắc |
|---|---|---|---|---|---|
| `portal_copy.txt` | bảng copy từ cổng đào tạo (tab) | 2 | 5 | 3 (trùng, thứ sai, giờ ngược/hỏng) | không |
| `tiet_table.txt` | "Thứ 3: tiết 1-3 …" | 1 | 1 | 0 | không |
| `free_text.txt` | viết tự do | 2 | 2 | 0 | không |

Ngoài ra: LLM trả rỗng hoặc sai schema → rơi về bộ đọc theo quy tắc; vượt 5 lần/10 phút/người dùng → không gọi LLM.

## Kiểm tra thật (thủ công) — chủ repo điền

- Ngày:
- Model:
- `prompt_version`: `timetable/v1`
- Kết quả với 1 TKB thật đã xóa MSSV/họ tên:
- Onboarding < 3 phút (T8.3):
