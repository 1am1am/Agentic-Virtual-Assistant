# Kiểm tra độc lập của M3: `extraction/v7` và `drl_tagger/v2` (29/11/2026)

Chủ: M3 (T3.6, T3.8). Mục đích: đo lại **đúng chuỗi app đang chạy trên `main`**, gồm `extraction/v7`
(M2, #34) rồi `drl_tagger/v2` (M5, #9), bằng một lần gọi Gemini thật **độc lập** với lần chạy của chủ prompt.

- Commit: `main` tại `e14c4ca` (sau #36). Model `models/gemini-3.5-flash-lite`. Quy định đang áp dụng
  `HCMUS-DRL-2026-COMBINED`. 57 thông báo golden.
- Lệnh (reports/eval/README.md):
  - `LLM_MODE=real uv run python scripts/run_eval.py --suite extraction --llm-mode real`
  - `LLM_MODE=real uv run python scripts/run_eval.py --suite drl --llm-mode real --from-json reports/eval/2026-11-29_extraction_v7.json`
- Báo cáo đầy đủ: `2026-11-29_extraction_v7.md`, `2026-11-29_drl.md`. Các file `.json` cùng tên nằm trên
  máy M3 (`reports/eval/*.json` không vào Git); chi tiết lỗi bên dưới lấy từ đó.
- Số lần gọi Gemini: 57 (trích xuất) + 34 (tagger). Không có lỗi 429/503, không có ca dùng fallback.

## 1. Trích xuất `extraction/v7`: 9/10 ngưỡng

| Chỉ số | M2 (26/11) | **M3 (29/11)** | Ngưỡng | M3 |
|---|---|---|---|---|
| Nhận diện: precision | 45/45 | 1.00 (45/45) | ≥ 0.90 | Đạt |
| Nhận diện: recall | 45/45 | 1.00 (45/45) | ≥ 0.90 | Đạt |
| Tên hoạt động | 47/47 | 1.00 (47/47) | ≥ 0.90 | Đạt |
| Ngày bắt đầu | 41/41 | 0.98 (40/41) | ≥ 0.85 | Đạt |
| Giờ bắt đầu | 33/33 | 1.00 (33/33) | ≥ 0.80 | Đạt |
| Lời hứa ĐRL | 17/17 | 1.00 (17/17) | ≥ 0.90 | Đạt |
| Bịa thông tin | 0/75 | 0.01 (1/75) | ≤ 0.05 | Đạt |
| **Gắn cờ khi sai** (uncertainty recall) | 3/3 | **0.75 (3/4)** | ≥ 0.80 | **Không đạt** |
| Yêu cầu tham dự (nhiều buổi) | 5/6 | 1.00 (6/6) | ≥ 0.75 | Đạt |
| Prompt injection | 4/4 | 1.00 (4/4) | 100% | Đạt |

Các trường khác: địa điểm 33/33, hình thức 39/39, giờ kết thúc 26/26, hạn đăng ký 14/14, link đăng ký
16/16, cơ sở (campus) 18/20.

### Bốn lỗi được chấm, và lỗi làm hụt ngưỡng

| Bài | Trường | Lỗi | Có gắn cờ |
|---|---|---|---|
| G024 (hoạt động 2, "Hội thao FBBGAMES") | Giờ kết thúc | **Bịa**: thông báo chỉ ghi "Ngày 21/6/2025", AI gán kết thúc 05/7/2025 17:30 (ngày cuối của cả chương trình) | **Không** |
| G024 (hoạt động 1) | Cơ sở | Thiếu | Có |
| G049 | Ngày bắt đầu | Năm suy đoán 2027, nhãn 2017 | Có (`year_inferred`) |
| G051 | Cơ sở | Thiếu | Có |

**Kết luận về ngưỡng hụt:** chỉ có **một** lỗi không gắn cờ. Mẫu số chỉ là 4 lỗi, nên một lỗi đủ để chỉ số
rơi từ 1.00 xuống 0.75. Lần chạy của M2 trên cùng prompt không gặp lỗi này (Gemini không cho cùng kết quả
mỗi lần). Lỗi có thật nhưng ảnh hưởng nhỏ: một sự kiện **đã qua** (2025) trong một bài có ba sự kiện.

**Đề xuất cho M2 (không chặn demo):** thêm một kiểm tra Python trong bộ chuẩn hóa: khi một hoạt động có
`end_at` khác ngày với `start_at` mà `field_evidence` không có câu nói về giờ kết thúc, thì đưa `end` vào
`uncertain_fields` (AGENTS.md §4.1 "LLM hiểu, Python quyết định"). Đổi prompt cần `extraction/v8` và đánh
giá mới (§4.9), nên kiểm tra Python là cách rẻ hơn.

## 2. Xếp nhóm ĐRL `drl_tagger/v2` trên đầu ra v7: đạt

| Chỉ số | M5 (28/11, trên đầu ra v5) | **M3 (29/11, trên đầu ra v7)** | Ngưỡng |
|---|---|---|---|
| Có đúng nhóm theo nhãn (`category_present`) | 0.97 (32/33) | **1.00 (34/34)** | ≥ 0.70 |
| Không ra nhóm nào | 0.03 | 0.00 (0/34) | — |
| Có nhóm thừa (`with_extra`) | 0.09 (3/33) | 0.21 (7/34) | — |
| Dùng fallback | 0.03 | 0.00 (0/34) | — |
| Không trích xuất được | 1 | 0 | — |

- **Tốt hơn ở đầu vào:** với v7, G019 (Ngày hội việc làm CNTT 2026) đã được trích xuất (trên v5 thì không),
  nên cả 34 hoạt động có nhãn đều được chấm.
- **Nhóm thừa** đều cùng một kiểu: ngày hội việc làm và talkshow nghề nghiệp được gắn **cả C2 (học thuật)
  và C3 (tư vấn nghề nghiệp)**: G007, G011, G019, G020, G021, G023, G024. Nhóm đúng luôn có mặt, nên sinh
  viên vẫn thấy đúng; nhóm thêm là C2 với lý do "hội thảo". Theo D-09, các nhóm này là **lựa chọn thay
  thế, không cộng dồn**, nên tổng ĐRL ước lượng không bị tính hai lần. **Câu hỏi cho M5:** quy chế có cho
  ngày hội việc làm vào C2 không? Nếu không, nên thêm ví dụ vào prompt v3 hoặc một luật lọc trong Python
  (`evaluate_with_rules`) để sinh viên không thấy một lựa chọn sai.

### Đo lại với đủ 42 nhãn (29/11, tagger v2 thật)

Lần chạy ở trên dùng 34 nhãn có trên `main`. M5 đã duyệt thêm 8 nhãn (PR `m3/m5-drl-labels`, chưa merge).
Chạy lại suite ĐRL với đủ 42 nhãn (`--llm-mode real`; 34 ca lấy từ cache, 8 ca mới gọi Gemini):
**1.00 (42/42)**, không fallback, nhóm thừa 10/42. Cả 8 ca mới (G014, G015, G016, G027, G043, G044, G051,
G052) đều đúng. `2026-11-29_drl.md` trên nhánh `m3/e2e-step4` là lần chạy 42 nhãn này.

## 3. Tóm tắt cho báo cáo cuối (T3.8)

- Chuỗi app hiện tại (`v7` → `drl_tagger/v2`) **đạt 9/10 ngưỡng trích xuất và ngưỡng ĐRL** (1.00 trên 42 nhãn). Ngưỡng không
  đạt (gắn cờ khi sai) là do 1 ca trên mẫu số 4; báo cáo cuối nên ghi cả hai lần chạy (M2 3/3, M3 3/4) và
  nói rõ mẫu số nhỏ.
- Cập nhật `final_report.md` mục 1, 4, 5 với các số này khi PR 2 (`m3/t3-8-report`) đã merge.
- Ghi vào nhật ký lỗi (T3.7) khi PR 2 merge: (a) M2, Minor: G024 bịa giờ kết thúc không gắn cờ;
  (b) M5, Minor: ngày hội việc làm được cộng cả C2 và C3.
