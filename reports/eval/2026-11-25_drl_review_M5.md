# Duyệt nhãn nhóm ĐRL — gửi M5

Người gửi: M3 (QA Lead) · Ngày: 25/11/2026 · Quy chế: `HCMUS-DRL-2026-COMBINED`

M3 đã gán **nhãn nháp** nhóm ĐRL (C1–C5) cho các hoạt động trong bộ golden, để đo độ chính xác của tagger theo M05 §9 (ngưỡng ≥ 70% hoạt động có đúng nhóm). Nhãn chỉ được tính khi **M5 duyệt**, vì phải hiểu quy chế. Nhờ M5:

- Trả lời các câu hỏi ở **phần 2**.
- Ở **phần 3**, ghi **Đồng ý** cho nhãn đúng, hoặc ghi **nhóm đúng** nếu cần sửa.
- Xem các lỗi ở **phần 4** (thuộc module ĐRL).

Gửi lại cho M3. M3 sẽ sửa nhãn và chấm lại, không tốn quota Gemini.

## 1. Kết quả tagger hiện tại

Tagger `drl_tagger/v1` + `evaluate_with_rules` trên 31 hoạt động (Gemini thật, 25/11): **0.84 (26/31), đạt** ngưỡng ≥ 0.70. Báo cáo đầy đủ: `reports/eval/2026-11-25_drl.md`.

Các ca **không ra đúng nhóm theo nhãn**:

| Item | Hoạt động | Nhãn | Tagger ra |
|---|---|---|---|
| G001 | Tham quan công ty GeoComply | C2 | C3 |
| G002 | Tham quan công ty Saritasa Việt Nam | C2 | C3 |
| G003 | Tham quan công ty Saritasa Việt Nam | C2 | C3 |
| G004 | Tham quan công ty VNG | C2 | C3 |
| G046 | Tuyển tình nguyện viên tham gia chương trình AUN Summer Program 2026 tại Đại học Quốc gia Thành phố Hồ Chí Minh | C4 | (không ra nhóm nào) |

Nhiều hoạt động ra **hai nhóm** cùng lúc, ví dụ hội thảo tuyển dụng ra cả C2 và C3. Theo D-09, các phương án khác nhóm là lựa chọn thay thế, không cộng dồn.

## 2. Câu hỏi cần M5 quyết

| Item | Hoạt động | Câu hỏi | Quyết định của M5 |
|---|---|---|---|
| G001–G004, G029, G030 | Tham quan công ty (GeoComply, Saritasa, VNG, Bosch) | Thuộc **C2** (hội thảo, tư vấn hướng nghiệp) hay **C3** (ngày hội việc làm)? Nhãn nháp: C2. Tagger cho G001–G004 ra C3 nhưng G029, G030 ra C2. G004 và G029 là **cùng một buổi** tham quan VNG mà ra hai nhóm khác nhau. | |
| G018, G025, G026 | Lễ tốt nghiệp | Có thuộc nhóm ĐRL nào không? Hiện chưa gán nhóm. | |
| G027 | Tuần sinh hoạt công dân tân sinh viên | Có nên gán **C1** như G047 (sinh hoạt công dân đầu năm) không? Hiện chưa gán. | |
| G046 | Tuyển tình nguyện viên AUN Summer Program 2026 | Thuộc **C4** (tình nguyện) hay **C5** (giao lưu quốc tế)? Nhãn nháp: C4. Tagger không ra nhóm nào (xem phần 4, lỗi #9). | |
| G051 | Chạy bộ từ thiện Terry Fox 2017 (cộng 10 điểm) | Thuộc **C3** (thể thao) hay **C4** (từ thiện)? Hiện chưa gán. | |
| G052 | Cuộc thi Caro sinh viên ITEC (+10 điểm) | Thuộc **C3** (văn hóa, giải trí) hay **C2** (cuộc thi)? Hiện chưa gán. | |
| G055 | Nộp hồ sơ Quỹ Bảo trợ tài năng trẻ TP.HCM | Có phải là hoạt động không (nhãn: không)? Nếu có, thuộc **C5** (thành tích được khen thưởng) không? | |

## 3. Nhãn nhóm từng hoạt động

Nhóm: **C1** chấp hành pháp luật, nội quy · **C2** học tập (hội thảo, workshop, tư vấn hướng nghiệp, cuộc thi học thuật) · **C3** chính trị - xã hội, văn hóa, thể thao (ngày hội việc làm, ngày truyền thống) · **C4** cộng đồng (hiến máu, tình nguyện, quyên góp) · **C5** cán bộ lớp, đoàn thể, khen thưởng.

| Item | Hoạt động | Nhãn nháp | Tagger ra | Đồng ý / nhóm đúng |
|---|---|---|---|---|
| G001 | Tham quan công ty GeoComply | C2 | C3 | |
| G002 | Tham quan công ty Saritasa Việt Nam | C2 | C3 | |
| G003 | Tham quan công ty Saritasa Việt Nam | C2 | C3 | |
| G004 | Tham quan công ty VNG | C2 | C3 | |
| G005 | Xây dựng CV nổi bật và chinh phục phỏng vấn kỹ thuật | C2 | C2 | |
| G006 | Xây dựng CV nổi bật và chinh phục phỏng vấn kỹ thuật | C2 | C2, C3 | |
| G007 | Hội thảo giới thiệu Doanh nghiệp và các vị trí tuyển dụng | C2 | C2 | |
| G008 | Hội thảo giới thiệu Doanh nghiệp và các vị trí tuyển dụng | C2 | C2 | |
| G009 | Chuỗi Hội thảo kỹ năng – Công nghệ năm 2026 | C2 | C2 | |
| G010 | Tọa đàm chuyên đề: Giải quyết vấn đề trong môi trường công nghiệp | C2 | C2, C3 | |
| G011 | Talkshow Innovate Your Future | C2 | C2, C3 | |
| G012 | PostGraduate PhD Pathways in Singapore | C2 | C2, C3 | |
| G013 | Buổi giới thiệu trực tuyến chương trình Thạc sĩ Khoa học Máy tính của Bishop’s University | C2 | C2, C3 | |
| G019 | Ngày hội việc làm Công nghệ thông tin năm 2026 | C3 | (không trích được) | |
| G020 | Ngày hội việc làm Khoa Công nghệ thông tin | C3 | C3 | |
| G021 | Ngày hội việc làm năm 2024 | C3 | C3 | |
| G022 | Ngày hội việc làm My Jobs – Lần 7, năm 2025 | C3 | C3 | |
| G023 | Ngày hội việc làm My Jobs – Lần VIII, năm 2026 | C3 | C3 | |
| G024 | Ngày Truyền thống Khoa Sinh học – Công nghệ Sinh học năm 2025 | C3 | C3 | |
| G024 | Hội thao FBBGAMES | C3 | (không trích được) | |
| G024 | Ngày hội việc làm My Jobs, lần 7 - năm 2025 | C3 | (không trích được) | |
| G029 | Tham quan công ty VNG | C2 | C2 | |
| G030 | Tham quan công ty Bosch | C2 | C2 | |
| G031 | AI trong doanh nghiệp: Từ xu hướng đến thực tế | C2 | C2, C3 | |
| G032 | Xây dựng CV nổi bật và chinh phục phỏng vấn kỹ thuật | C2 | C2, C3 | |
| G045 | Chung tay quyên góp ủng hộ đồng bào vùng bão lũ | C4 | C4 | |
| G046 | Tuyển tình nguyện viên tham gia chương trình AUN Summer Program 2026 tại Đại học Quốc gia Thành phố Hồ Chí Minh | C4 | (không ra nhóm nào) | |
| G047 | Sinh hoạt công dân – sinh viên đầu năm, năm học 2025-2026 | C1 | C1, C2 | |
| G048 | Ngày hội hiến máu tình nguyện | C4 | C4 | |
| G049 | Chương trình hiến máu tình nguyện | C4 | C4 | |
| G050 | Lập trình di động trên nền tảng Android | C2 | C2 | |
| G053 | Tech-Talk & Information Day | C2 | C2 | |
| G056 | Chương trình hiến máu tình nguyện | C4 | C4 | |
| G057 | Chung tay quyên góp ủng hộ đồng bào vùng bão lũ | C4 | C4 | |

Hoạt động **chưa gán nhóm**. Nhờ M5 ghi nhóm, hoặc ghi "không thuộc nhóm nào":

| Item | Hoạt động | Nhóm (M5 điền) |
|---|---|---|
| G014 | From AI Learner to AI Engineer. Build Your Career with AI Builder Residency | |
| G015 | Góc sẻ chia - We Talk 2026 | |
| G016 | Góc sẻ chia - We talk | |
| G017 | Khảo sát kỹ năng lập trình dành cho Tân sinh viên khóa tuyển 2026 | |
| G018 | Lễ tốt nghiệp khoa Công nghệ thông tin | |
| G025 | Lễ tốt nghiệp cử nhân khoa học đợt 2 – Năm 2026 (Ngày 21.11) | |
| G026 | Lễ tốt nghiệp cử nhân khoa học đợt 2 – Năm 2026 (Ngày 26.11) | |
| G027 | Tuần sinh hoạt công dân – sinh viên đối với tân sinh viên khóa tuyển 2025 | |
| G028 | Social Challenge “Nhanh tay ứng tuyển, rinh về quà xịn” | |
| G043 | Hội thảo chuyên đề: Sức mạnh của tấm lòng | |
| G044 | Góc sẻ chia - We talk | |
| G051 | Hoạt động chạy bộ từ thiện Terry Fox 2017 | |
| G052 | Cuộc thi Caro dành cho sinh viên ITEC | |

## 4. Lỗi trong module ĐRL (nhờ M5 sửa)

| # | Mức độ | Lỗi | Đề xuất |
|---|---|---|---|
| 7 | Major | Khi Gemini lỗi (503, 429…), `drl/tagger.py` (`fallback_tags`) và `drl/evaluation.py` (`_fallback_features`) gọi `regulation_mod.tag_feature_fallback`, nhưng hàm này **không tồn tại**. `RegulationDTO` cũng không có bảng `tag_feature_fallback` của YAML. Kết quả: mọi hoạt động thành "Chưa đủ thông tin". Eval đã gặp đúng trường hợp này. | Đọc bảng `tag_feature_fallback` của quy chế đang hoạt động (cùng M4, chủ `regulation.py`), như M05 §8 mô tả |
| 9 | Major | Vai trò `volunteer` không khớp quy tắc `C5.COMMON_ACTIVITY_SUPPORT` (chỉ nhận `participant`), nên G046 (tình nguyện viên) không ra nhóm nào. | Xem lại điều kiện vai trò của quy tắc, hoặc prompt tagger |
| — | Minor | Tagger không ổn định: cùng buổi tham quan VNG (G004, G029) mà ra C3 và C2. | Sau khi chốt câu hỏi 1, thêm ví dụ vào `drl_tagger/v2` (cần báo cáo eval mới, theo prompt registry) |

Chi tiết lỗi: `reports/bugbash/triage_log.md`.

---

## Kết quả duyệt của M5 (25/11) và việc M3 đã làm

M5 trả lời trong `2026-11-25_drl_review_M5_reply.docx`.

- **Đồng ý cả 34 nhãn nháp** ở phần 3.
- **Quyết định các câu hỏi:**
  - Tham quan công ty: **C2** (`C2.SEMINAR_WORKSHOP`, mục tư vấn hướng nghiệp).
  - Tình nguyện viên AUN: **C4** (`C4.VOLUNTEER_CAMPAIGN`; `C5.INTERNATIONAL_EXCHANGE` chỉ dành cho
    đại biểu chính thức).
  - Terry Fox: **C3** (giải chạy, thể thao).
  - Thi Caro: **C3** (sân chơi văn hóa, thể thao trí tuệ; không phải C2).
  - Tuần sinh hoạt công dân G027: **C1**.
  - Lễ tốt nghiệp: **không thuộc nhóm nào** (không nằm trong 29 quy tắc).
  - Hồ sơ Quỹ Bảo trợ tài năng trẻ (G055): **không phải hoạt động**.
- **Nhãn mới M3 đã thêm:**
  - C2: G014, G015, G016, G043, G044.
  - C1: G027.
  - C3: G051, G052.
- **Không thuộc nhóm nào:** G017, G018, G025, G026, G028. Định dạng golden hiện chưa có cách ghi
  "chắc chắn không có nhóm", nên các hoạt động này để trống `expected_category_codes` và không
  được chấm trong suite ĐRL.
- **Chấm lại** (`2026-11-25_drl.md`, 39 hoạt động, 8 lần gọi tagger mới): **0.87 (34/39), đạt**.
  - 8 hoạt động mới đều ra đúng nhóm.
  - Còn sai: 4 buổi tham quan công ty (ra C3) và G046 (không ra nhóm nào). M5 sẽ sửa cả hai trong
    `drl_tagger/v2`.
- **Lỗi:**
  - #7 (fallback): M5 đã sửa (`ce4885c`).
  - #9: M5 sửa trong `drl_tagger/v2`, giữ nguyên quy tắc C5.
- **Việc tiếp theo:** khi có `drl_tagger/v2`, M3 chạy eval thật một lần cùng M5 và đăng ký `v2`
  trong `reports/eval/prompt_registry.yaml`.
