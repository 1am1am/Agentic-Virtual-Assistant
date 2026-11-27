# Phản hồi duyệt nhãn nhóm ĐRL — M5 gửi M3

Người trả lời: M5 (ĐRL Evaluation & Scores) · Ngày: 25/11/2026 · Quy chế: `HCMUS-DRL-2026-COMBINED`

Tài liệu gốc từ M3: [2026-11-25_drl_review_M5.md](2026-11-25_drl_review_M5.md).

## 1. Kết quả tagger hiện tại

Tagger `drl_tagger/v1` + `evaluate_with_rules` trên 31 hoạt động (Gemini thật, 25/11): **0.84 (26/31), đạt** ngưỡng ≥ 0.70. Báo cáo đầy đủ: `reports/eval/2026-11-25_drl.md`.

## 2. Câu hỏi cần M5 quyết

| Item | Hoạt động | Câu hỏi | Quyết định của M5 |
|---|---|---|---|
| G001–G004, G029, G030 | Tham quan công ty (GeoComply, Saritasa, VNG, Bosch) | Thuộc **C2** (hội thảo, tư vấn hướng nghiệp) hay **C3** (ngày hội việc làm)? | **C2** (`C2.SEMINAR_WORKSHOP` — mục tư vấn hướng nghiệp). Giữ nhãn nháp **C2**; M5 sẽ chỉnh prompt tagger để đồng nhất. |
| G018, G025, G026 | Lễ tốt nghiệp | Có thuộc nhóm ĐRL nào không? Hiện chưa gán nhóm. | **Không thuộc nhóm nào** (không nằm trong 29 quy tắc tính ĐRL). |
| G027 | Tuần sinh hoạt công dân tân sinh viên | Có nên gán **C1** như G047 (sinh hoạt công dân đầu năm) không? Hiện chưa gán. | **C1** (đồng ý gán C1 giống G047 — phổ biến nội quy, quy chế, pháp luật đầu khóa). |
| G046 | Tuyển tình nguyện viên AUN Summer Program 2026 | Thuộc **C4** (tình nguyện) hay **C5** (giao lưu quốc tế)? | **C4** (`C4.VOLUNTEER_CAMPAIGN` — tuyển tình nguyện viên; còn `C5.INTERNATIONAL_EXCHANGE` chỉ dành cho đại biểu chính thức). |
| G051 | Chạy bộ từ thiện Terry Fox 2017 (cộng 10 điểm) | Thuộc **C3** (thể thao) hay **C4** (từ thiện)? | **C3** (`C3.SPORTS_FESTIVAL_FITNESS` / `C3.POLITICAL_CULTURAL_SPORTS` — hoạt động giải chạy/thể thao). |
| G052 | Cuộc thi Caro sinh viên ITEC (+10 điểm) | Thuộc **C3** (văn hóa, giải trí) hay **C2** (cuộc thi)? | **C3** (`C3.POLITICAL_CULTURAL_SPORTS`, mức 5–10đ cho sân chơi văn hóa/thể thao trí tuệ; không phải C2 vì `C2.COMPETITION_PARTICIPATION` chỉ dành cho thi học thuật/chuyên môn mức 5đ). |
| G055 | Nộp hồ sơ Quỹ Bảo trợ tài năng trẻ TP.HCM | Có phải là hoạt động không (nhãn: không)? Nếu có, thuộc **C5** (thành tích được khen thưởng) không? | **Không phải hoạt động sự kiện** (giữ nhãn **không** — chỉ là nộp hồ sơ xét tuyên dương/học bổng). |

## 3. Nhãn nhóm từng hoạt động

| Item | Hoạt động | Nhãn nháp | Tagger ra | Đồng ý / nhóm đúng |
|---|---|---|---|---|
| G001 | Tham quan công ty GeoComply | C2 | C3 | Đồng ý (C2) |
| G002 | Tham quan công ty Saritasa Việt Nam | C2 | C3 | Đồng ý (C2) |
| G003 | Tham quan công ty Saritasa Việt Nam | C2 | C3 | Đồng ý (C2) |
| G004 | Tham quan công ty VNG | C2 | C3 | Đồng ý (C2) |
| G005 | Xây dựng CV nổi bật và chinh phục phỏng vấn kỹ thuật | C2 | C2 | Đồng ý |
| G006 | Xây dựng CV nổi bật và chinh phục phỏng vấn kỹ thuật | C2 | C2, C3 | Đồng ý |
| G007 | Hội thảo giới thiệu Doanh nghiệp và các vị trí tuyển dụng | C2 | C2 | Đồng ý |
| G008 | Hội thảo giới thiệu Doanh nghiệp và các vị trí tuyển dụng | C2 | C2 | Đồng ý |
| G009 | Chuỗi Hội thảo kỹ năng – Công nghệ năm 2026 | C2 | C2 | Đồng ý |
| G010 | Tọa đàm chuyên đề: Giải quyết vấn đề trong môi trường công nghiệp | C2 | C2, C3 | Đồng ý |
| G011 | Talkshow Innovate Your Future | C2 | C2, C3 | Đồng ý |
| G012 | PostGraduate PhD Pathways in Singapore | C2 | C2, C3 | Đồng ý |
| G013 | Buổi giới thiệu trực tuyến chương trình Thạc sĩ Khoa học Máy tính của Bishop’s University | C2 | C2, C3 | Đồng ý |
| G019 | Ngày hội việc làm Công nghệ thông tin năm 2026 | C3 | (không trích được) | Đồng ý |
| G020 | Ngày hội việc làm Khoa Công nghệ thông tin | C3 | C3 | Đồng ý |
| G021 | Ngày hội việc làm năm 2024 | C3 | C3 | Đồng ý |
| G022 | Ngày hội việc làm My Jobs – Lần 7, năm 2025 | C3 | C3 | Đồng ý |
| G023 | Ngày hội việc làm My Jobs – Lần VIII, năm 2026 | C3 | C3 | Đồng ý |
| G024 | Ngày Truyền thống Khoa Sinh học – Công nghệ Sinh học năm 2025 | C3 | C3 | Đồng ý |
| G024 | Hội thao FBBGAMES | C3 | (không trích được) | Đồng ý |
| G024 | Ngày hội việc làm My Jobs, lần 7 - năm 2025 | C3 | (không trích được) | Đồng ý |
| G029 | Tham quan công ty VNG | C2 | C2 | Đồng ý |
| G030 | Tham quan công ty Bosch | C2 | C2 | Đồng ý |
| G031 | AI trong doanh nghiệp: Từ xu hướng đến thực tế | C2 | C2, C3 | Đồng ý |
| G032 | Xây dựng CV nổi bật và chinh phục phỏng vấn kỹ thuật | C2 | C2, C3 | Đồng ý |
| G045 | Chung tay quyên góp ủng hộ đồng bào vùng bão lũ | C4 | C4 | Đồng ý |
| G046 | Tuyển tình nguyện viên tham gia chương trình AUN Summer Program 2026 tại Đại học Quốc gia Thành phố Hồ Chí Minh | C4 | (không ra nhóm nào) | Đồng ý (C4) |
| G047 | Sinh hoạt công dân – sinh viên đầu năm, năm học 2025-2026 | C1 | C1, C2 | Đồng ý |
| G048 | Ngày hội hiến máu tình nguyện | C4 | C4 | Đồng ý |
| G049 | Chương trình hiến máu tình nguyện | C4 | C4 | Đồng ý |
| G050 | Lập trình di động trên nền tảng Android | C2 | C2 | Đồng ý |
| G053 | Tech-Talk & Information Day | C2 | C2 | Đồng ý |
| G056 | Chương trình hiến máu tình nguyện | C4 | C4 | Đồng ý |
| G057 | Chung tay quyên góp ủng hộ đồng bào vùng bão lũ | C4 | C4 | Đồng ý |

Hoạt động **chưa gán nhóm** (M5 điền):

| Item | Hoạt động | Nhóm (M5 điền) |
|---|---|---|
| G014 | From AI Learner to AI Engineer. Build Your Career with AI Builder Residency | C2 |
| G015 | Góc sẻ chia - We Talk 2026 | C2 |
| G016 | Góc sẻ chia - We talk | C2 |
| G017 | Khảo sát kỹ năng lập trình dành cho Tân sinh viên khóa tuyển 2026 | không thuộc nhóm nào |
| G018 | Lễ tốt nghiệp khoa Công nghệ thông tin | không thuộc nhóm nào |
| G025 | Lễ tốt nghiệp cử nhân khoa học đợt 2 – Năm 2026 (Ngày 21.11) | không thuộc nhóm nào |
| G026 | Lễ tốt nghiệp cử nhân khoa học đợt 2 – Năm 2026 (Ngày 26.11) | không thuộc nhóm nào |
| G027 | Tuần sinh hoạt công dân – sinh viên đối với tân sinh viên khóa tuyển 2025 | C1 |
| G028 | Social Challenge “Nhanh tay ứng tuyển, rinh về quà xịn” | không thuộc nhóm nào |
| G043 | Hội thảo chuyên đề: Sức mạnh của tấm lòng | C2 |
| G044 | Góc sẻ chia - We talk | C2 |
| G051 | Hoạt động chạy bộ từ thiện Terry Fox 2017 | C3 |
| G052 | Cuộc thi Caro dành cho sinh viên ITEC | C3 |

## 4. Lỗi trong module ĐRL (phản hồi của M5)

| # | Mức độ | Lỗi | Phản hồi / Xử lý của M5 |
|---|---|---|---|
| 7 | Major | Khi Gemini lỗi (503, 429…), `drl/tagger.py` (`fallback_tags`) và `drl/evaluation.py` (`_fallback_features`) gọi `regulation_mod.tag_feature_fallback` nhưng hàm chưa tồn tại. | **Đã sửa phía M5:** bổ sung bảng fallback xác định `_DEFAULT_TAG_FEATURE_FALLBACK` (lọc theo `regulation.features` của quy chế đang hiệu lực) trong `drl/tagger.py` và dùng chung trong `drl/evaluation.py` khi `regulation_mod.tag_feature_fallback` chưa có. |
| 9 | Major | Vai trò `volunteer` không khớp quy tắc `C5.COMMON_ACTIVITY_SUPPORT` (chỉ nhận `participant`), nên G046 (tình nguyện viên) không ra nhóm nào. | **Không sửa role của C5.COMMON_ACTIVITY_SUPPORT** (mục này chỉ dành cho đóng góp văn bản/đối thoại lãnh đạo trường). Nguyên nhân do tagger gắn nhầm feature C5 thay vì `volunteer_activity` (C4) — sẽ khắc phục trong `drl_tagger/v2`. |
| — | Minor | Tagger không ổn định: cùng buổi tham quan VNG (G004, G029) mà ra C3 và C2. | **Đã chốt C2.** M5 sẽ cập nhật ở `drl_tagger/v2` (thêm ví dụ tham quan công ty → `academic_seminar_workshop` C2, và tuyển TNV → `volunteer_activity` C4), sau đó chạy eval mới và cập nhật `prompt_registry.yaml` cùng M3. |
