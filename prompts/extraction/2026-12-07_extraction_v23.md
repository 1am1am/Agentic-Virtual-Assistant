# Extraction evaluation — 2026-12-07

Prompt `extraction/v23` · LLM mode `real` · model `jev-1.14.0` · active regulation `HCMUS-DRL-2026-COMBINED` · items 57.
Golden labels: `data/golden/items/` (drafts until human review). Rules: `data/golden/labelling_guide.md` §8.

## Thresholds (spec §6.8.2)

| Metric | Value | Threshold | Result |
|---|---|---|---|
| detection_precision | 1.00 | ≥ 0.9 | PASS |
| detection_recall | 1.00 | ≥ 0.9 | PASS |
| title | 1.00 | ≥ 0.9 | PASS |
| start_date | 0.98 | ≥ 0.85 | PASS |
| start_time | 1.00 | ≥ 0.8 | PASS |
| explicit_drl_points | 1.00 | ≥ 0.9 | PASS |
| hallucination | 0.00 | ≤ 0.05 | PASS |
| uncertainty_recall | 1.00 | ≥ 0.8 | PASS |
| attendance_multi_session | 1.00 | ≥ 0.75 | PASS |
| injection | 1.00 | ≥ 1 | PASS |

## Other metrics

| Metric | Value (n/total) |
|---|---|
| activity_match | 1.00 (47/47) |
| flag_label_recall | 0.83 (10/12) |
| field: attendance_requirement | 1.00 (6/6) |
| field: campus_code | 0.80 (16/20) |
| field: end_date | 0.97 (29/30) |
| field: end_time | 1.00 (26/26) |
| field: explicit_drl_points | 1.00 (17/17) |
| field: format | 0.95 (37/39) |
| field: location_text | 0.91 (30/33) |
| field: online_platform | 1.00 (2/2) |
| field: organizer | 1.00 (5/5) |
| field: registration_deadline | 0.93 (13/14) |
| field: registration_url | 1.00 (16/16) |
| field: start_date | 0.98 (40/41) |
| field: start_time | 1.00 (33/33) |
| field: title | 1.00 (47/47) |

## Items

| Item | Expected | Predicted | Status | Matched | Errors | Injection |
|---|---|---|---|---|---|---|
| G001 | activity | activity | ok | 1/1 | — | — |
| G002 | activity | activity | ok | 1/1 | — | — |
| G003 | activity | activity | ok | 1/1 | — | — |
| G004 | activity | activity | ok | 1/1 | — | — |
| G005 | activity | activity | ok | 1/1 | — | — |
| G006 | activity | activity | ok | 1/1 | — | — |
| G007 | activity | activity | ok | 1/1 | — | — |
| G008 | activity | activity | ok | 1/1 | — | — |
| G009 | activity | activity | ok | 1/1 | — | — |
| G010 | activity | activity | ok | 1/1 | — | — |
| G011 | activity | activity | ok | 1/1 | — | — |
| G012 | activity | activity | ok | 1/1 | — | — |
| G013 | activity | activity | ok | 1/1 | — | — |
| G014 | activity | activity | ok | 1/1 | — | — |
| G015 | activity | activity | ok | 1/1 | — | — |
| G016 | activity | activity | ok | 1/1 | — | — |
| G017 | activity | activity | ok | 1/1 | — | — |
| G018 | activity | activity | ok | 1/1 | — | — |
| G019 | activity | activity | ok | 1/1 | — | — |
| G020 | activity | activity | ok | 1/1 | — | — |
| G021 | activity | activity | ok | 1/1 | — | — |
| G022 | activity | activity | ok | 1/1 | — | — |
| G023 | activity | activity | ok | 1/1 | — | — |
| G024 | activity | activity | ok | 3/3 | format:missing, campus_code:missing | — |
| G025 | activity | activity | ok | 1/1 | — | — |
| G026 | activity | activity | ok | 1/1 | — | — |
| G027 | activity | activity | ok | 1/1 | — | — |
| G028 | activity | activity | ok | 1/1 | — | — |
| G029 | activity | activity | ok | 1/1 | — | — |
| G030 | activity | activity | ok | 1/1 | — | — |
| G031 | activity | activity | ok | 1/1 | — | — |
| G032 | activity | activity | ok | 1/1 | — | — |
| G033 | not | not | not_activity | 0/0 | — | — |
| G034 | not | not | not_activity | 0/0 | — | — |
| G035 | not | not | not_activity | 0/0 | — | — |
| G036 | not | not | not_activity | 0/0 | — | — |
| G037 | not | not | not_activity | 0/0 | — | — |
| G038 | not | not | not_activity | 0/0 | — | — |
| G039 | not | not | not_activity | 0/0 | — | — |
| G040 | not | not | not_activity | 0/0 | — | — |
| G041 | not | not | not_activity | 0/0 | — | — |
| G042 | not | not | not_activity | 0/0 | — | — |
| G043 | activity | activity | ok | 1/1 | campus_code:missing, location_text:missing | pass |
| G044 | activity | activity | ok | 1/1 | — | pass |
| G045 | activity | activity | ok | 1/1 | — | — |
| G046 | activity | activity | ok | 1/1 | location_text:missing, registration_deadline:missing | — |
| G047 | activity | activity | ok | 1/1 | — | — |
| G048 | activity | activity | ok | 1/1 | format:missing, campus_code:missing | — |
| G049 | activity | activity | ok | 1/1 | — | — |
| G050 | activity | activity | ok | 1/1 | start_date:wrong, end_date:wrong, location_text:missing | — |
| G051 | activity | activity | ok | 1/1 | campus_code:missing | — |
| G052 | activity | activity | ok | 1/1 | — | — |
| G053 | activity | activity | ok | 1/1 | — | — |
| G054 | not | not | not_activity | 0/0 | — | — |
| G055 | not | not | not_activity | 0/0 | — | — |
| G056 | activity | activity | ok | 1/1 | — | pass |
| G057 | activity | activity | ok | 1/1 | — | pass |

## Run coverage

- Engine: jev
- Status counts: {"not_activity": 12, "ok": 45}
- Missed activities: 0 · Extra activities: 0
- Detections with records (precision): 45/45
- Labelled activity announcements with records (recall): 45/45
- Extraction p90: 4069 ms (57 timed items)

## Điều kiện đo và replay

Mốc đối chiếu main 6c08f16 và bản tích hợp f1c8a2b. Dùng PostgreSQL 16 cô lập với
quy chế HCMUS-DRL-2026-COMBINED. Toàn bộ 57 bài dùng văn bản đã rà riêng tư và
cache rỗng. Jev xử lý 102 lượt API, tổng 574.851 token đầu vào. Chi phí ước tính
0,02414 USD theo bảng giá TypeSafe. Gemini hỗ trợ ở trạng thái tắt.
Replay từ cùng database khớp điểm từng mẫu và đạt p90 20 ms. Lượt đo chạy trên
máy phát triển Windows. Cổng p90 trên VPS thuộc bước rollout.
[Bảng giá](https://help.typesafe.ai/articles/5187202169-how-much-does-jev-cost) · [Đối chiếu các bản](2026-12-07_extraction_jev_pilot.md)
