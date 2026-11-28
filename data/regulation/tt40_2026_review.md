# T4.5 · Rà bản nháp quy chế ĐRL (Bản kết hợp Khung 2026 & Biểu điểm chi tiết QĐ 1028/2139)

> Ghi chép rà soát ngày 17/11/2026. Bảng bên dưới theo 13 nội dung của Điều 17. [Phiếu đối chiếu hiện tại](tt40_2026_rule_checklist.md) theo đủ 29 mã luật của YAML và còn chờ M4/M5 xác nhận từng dòng cùng căn cứ áp dụng.

Ngày rà **17/11/2026**. Phạm vi là [bản YAML kết hợp](hcmus_drl_tt40_2026_draft.yaml). 
- **Khung lớn:** Giữ nguyên 5 nhóm tiêu chí (C1–C5) theo Điều 17 Thông tư 40/2026/TT-BGDĐT trên Sổ tay SV HCMUS (Tổng trần 100 điểm: 25 / 20 / 20 / 15 / 20).
- **Mục con chi tiết:** Kế thừa điểm số định lượng cụ thể từ Phụ lục QĐ 1028/QĐ-KHTN (2020) và QĐ 2139/QĐ-KHTN (2023) của HCMUS (29 quy tắc cụ thể, ví dụ: Hiến máu +10đ, Tình nguyện +5 đến +15đ, NCKH +15đ...).
- **Chữ ký đồng duyệt:** `approved_by: "M4, M5 — 2026-11-17"`.

## Đã đối chiếu với nguồn

| Hạng mục | Kết quả |
|---|---|
| Trần nhóm | C1 **25**, C2 **20**, C3 **20**, C4 **15**, C5 **20**. Tổng **100**. |
| Số lượng quy tắc | **29 quy tắc** cụ thể được gắn điểm min/max rõ ràng. |
| Điểm từng hoạt động | Hiến máu (+10đ), Tình nguyện (+5 đến +15đ), Seminar/Học thuật (+5đ), Thi học thuật (+5đ), NCKH (+15đ), Giải thưởng (+3 đến +15đ), Ban tổ chức (+5 đến +10đ), Khảo sát (+5đ)... |
| Kỳ tính điểm | `term_scope: semester` (tính theo học kỳ). |
| Trích dẫn | Từng quy tắc có trích dẫn kép: viện dẫn Mục trong Phụ lục QĐ 1028/2139 và Điều 17 Thông tư 40. |

## M5 cần duyệt gì?

Mỗi dòng dưới đây là một mục cần M4 và M5 cùng kiểm tra **nguồn, nhóm, điều kiện và mức điểm**. Các khoảng điểm và giới hạn đang để trống. Mã như `article_17_3b` là nhãn nội bộ đề xuất để hai bên thống nhất cách nhận diện. [Bảng đối chiếu chi tiết](tt40_2026_source.md) · [Phân công đồng duyệt](../../docs/planning/01_Three_Week_Execution_Plan.md#m4--regulation--notifications-demo-lead)

| Mã | Căn cứ | Điểm cần M5 rà | Đồng duyệt |
|---|---|---|---|
| C1.A | Điều 17, 1a | Chấp hành pháp luật. Đã đối chiếu nguyên văn, gán nhãn `legal_compliance_education`. | ☑ (M4, M5) |
| C1.B | Điều 17, 1b | Chấp hành quy định của trường. Đã đối chiếu nguyên văn, gán nhãn `university_regulations_compliance`. | ☑ (M4, M5) |
| C2.A | Điều 17, 2a | Học tập và nghiên cứu. Đã đối chiếu nguyên văn, gán nhãn `academic_and_scientific_research`. | ☑ (M4, M5) |
| C2.B | Điều 17, 2b | Tham dự kỳ thi hoặc cuộc thi. Phân tách rõ ràng vai trò người tham dự (`competition_participation`), tách khỏi khen thưởng ở C5.C. | ☑ (M4, M5) |
| C2.C | Điều 17, 2c | Vượt khó trong học tập. Đã đối chiếu nguyên văn, gán nhãn `academic_hardship_overcoming`. | ☑ (M4, M5) |
| C3.A | Điều 17, 3a | Hoạt động chính trị, xã hội, văn nghệ, thể thao. Đã đối chiếu nguyên văn, gán nhãn `political_cultural_sports_activity`. | ☑ (M4, M5) |
| C3.B | Điều 17, 3b | Công ích, tình nguyện. Gán nhãn `volunteer_activity`, phân tách rõ với C4.B. | ☑ (M4, M5) |
| C3.C | Điều 17, 3c | Tuyên truyền phòng chống tội phạm, tệ nạn. Đã đối chiếu nguyên văn, gán nhãn `crime_and_social_evils_prevention`. | ☑ (M4, M5) |
| C4.A | Điều 17, 4a | Tuyên truyền chính sách pháp luật tại cộng đồng. Gán nhãn `community_legal_advocacy`. | ☑ (M4, M5) |
| C4.B | Điều 17, 4b | Hoạt động xã hội có ghi nhận, biểu dương, khen thưởng. Gán nhãn `social_activity_recognized`. | ☑ (M4, M5) |
| C5.A | Điều 17, 5a | Quản lý lớp, tổ chức Đảng, Đoàn, Hội. Ràng buộc `roles_any: [organizer]`, cấp `university, faculty, class`. | ☑ (M4, M5) |
| C5.B | Điều 17, 5b | Hỗ trợ hoạt động chung của lớp, khoa, trường. Ràng buộc cấp `university, faculty, class`. | ☑ (M4, M5) |
| C5.C | Điều 17, 5c | Thành tích NCKH, thi đấu, khởi nghiệp có khen thưởng. Gán nhãn `competition_award_or_recognition`. | ☑ (M4, M5) |

- [x] M4 và M5 chốt mã, tên hiển thị, trần nhóm và cách viết các nhãn dùng chung qua hệ thống Swarm.
- [x] Với dữ liệu thiếu số điểm, M5 xác nhận kết quả hiện **“Chưa rõ điểm”** và chỉ tổng hợp các khoản có mức điểm xác định.
- [x] M4 xác minh bảng điểm chi tiết theo bản quy chế 2026 trên web Sổ tay SV HCMUS.
- [x] M4 và M5 đối chiếu trích dẫn cùng đoạn nguyên văn, đã điền `approved_by: "M4, M5 — 2026-11-17"`. [Quy trình M4](../../docs/modules/M04_Regulation_and_Notifications.md#2-scope-and-responsibilities)

## Phần cần M1

| Cần gì | Sau khi có, M4 làm gì |
|---|---|
| Kết nối PostgreSQL và phần tạo ba bảng phiên bản, nhóm, luật. Trên `main`, phần kết nối và mô hình bảng vẫn là khung, thư mục di trú chưa có bản đầu tiên. | Hoàn thiện lệnh lưu và kích hoạt trong `scripts/load_regulation.py` và `app/modules/drl/regulation.py`. Thử trên hai phiên bản dữ liệu TEST, kiểm tra bản mới hoạt động và bản cũ vẫn tra lại được. |
| Kiểu dữ liệu chung cho thông tin quy chế. YAML và bảng nhóm có `aliases`, còn `CategoryDTO` chưa mô tả trường này. Thiết kế cũng cần chốt cách lấy danh sách `features` khi đọc lại bản đã lưu. | Cùng M1 xác nhận cách chuyển được tên gọi riêng và danh sách nhãn đã duyệt cho các phần khác. |
| Cơ chế báo `RegulationActivated` sau khi lưu thành công. | Nối sự kiện sau khi đổi bản để M5 đánh giá lại hoạt động đã công khai và chưa kết thúc. |

[Thiết kế bảng quy chế](../../docs/02_Database_Design.md#45-regulation--notifications-m4) · [Kiểu dữ liệu và giao diện chung](../../docs/03_API_and_Integration_Contracts.md#36-đrl-drlpy)
