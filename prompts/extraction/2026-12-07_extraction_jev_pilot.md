# Kiểm chứng chuyển M2 sang TypeSafe Jev — 07/12/2026

Nhánh thử **codex/m2-jev-migration**, trên main **427b870**. Jev chạy qua System One với model cố định **jev-1.14.0**. Gemini đối chiếu dùng **gemini-3.5-flash-lite**. Các phép đo chạy trên máy Windows với PostgreSQL 16 và pgvector cô lập khi có quy chế. [Kế hoạch](JEV_MIGRATION_PLAN.md)

## Dữ liệu và cách đo

- 57 mẫu golden trên cùng phiên bản repo, cùng ngày tham chiếu từng mẫu. Tệp văn bản đã che thông tin cá nhân có SHA-256 ab46e86a291429c80667e0b97717059d762a651c3ac599d42a62f97c574730fc. Nhãn, ID mẫu, dữ liệu người dùng và lịch cá nhân ở ngoài request. Khi đo với DB, kích hoạt quy chế HCMUS-DRL-2026-COMBINED từ YAML đã duyệt trong repo. [Quy chế](../../data/regulation/hcmus_drl_tt40_2026.yaml) · [IO-57](../../docs/handoff/Module_IO_Rules.md#11-llm-input-allowlist-privacy)
- p90 tính toàn bộ extract() trên 57 bài. Cache lạnh dùng DB trống hoặc bộ nhớ trống. Replay dùng DB cache của đúng phiên bản câu hỏi. Các số lượt gọi và token là metadata gateway. Một lượt gateway có thể gồm nhiều lần HTTP khi retry.
- Bộ kiểm tra cũ 9 ca từng là tập giữ riêng. Hai ca lỗi được đưa vào hồi quy sau khi mở nguồn để chẩn đoán. Tập xác nhận mới 10 ca tổng hợp được soạn và đóng băng trước khi sửa v17, SHA-256 95dbac18be2f695403803180caab04f327b0cf2cfd9aafe718b83d87d7e8075a. Các ca kiểm tra lịch gốc và mới, số mục, URL, lịch đính kèm và chuyên cần.

## Kết quả các vòng thử

| Phiên bản | Quy chế | Mẫu | Ngưỡng | Hoạt động khớp | Bỏ sót / dư | p90 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| extraction/v7, Gemini | none | 57 | 9/10 | 46/47 | 1 / 4 | 7.215 ms |
| extraction/v8, Jev | none | 57 | 6/10 | 12/47 | 35 / 1 | 2.046 ms |
| extraction/v10, Jev | none | 57 | 7/10 | 45/47 | 2 / 11 | 4.069 ms |
| extraction/v12, Jev | none | 57 | 9/10 | 44/47 | 3 / 2 | 4.059 ms |
| extraction/v13, Jev + đề xuất | none | 57 | 9/10 | 44/47 | 3 / 2 | 4.031 ms |
| extraction/v15, Jev | none | 57 | 10/10 | 47/47 | 0 / 0 | 4.061 ms |
| extraction/v16, Jev + đề xuất | none | 57 | 10/10 | 47/47 | 0 / 0 | 4.060 ms |
| extraction/v17, Jev | HCMUS-DRL-2026-COMBINED | 57 | 10/10 | 47/47 | 0 / 0 | 4.066 ms |
| extraction/v18, Jev + đề xuất | HCMUS-DRL-2026-COMBINED | 57 | 10/10 | 47/47 | 0 / 0 | 4.054 ms |

v8 có 46 đầu ra invalid. v12 còn một đầu ra invalid và uncertainty recall 13/20. v15 sửa gán đơn vị tổ chức, nền tảng trực tuyến và khoản ĐRL được nhắc lại. Uncertainty recall tăng lên 11/12. Hai ca hủy/hoãn vẫn sai trong tập giữ riêng, kết quả 7/9.

v17 gộp tiêu đề “Tạm hoãn” với thân bài khi cùng mô tả một hoạt động, tách hạn đăng ký khỏi lịch gốc và bỏ cách hiểu “đã gửi trước đó” như một hạn. Bộ hồi quy đạt 9/9 và tập xác nhận tổng hợp mới đạt 10/10. Trên golden với quy chế, uncertainty recall 11/11, chuyên cần 6/6, injection 4/4, hallucination 0/75. Replay khớp điểm của lượt lạnh và có p90 24 ms.

Lượt nhỏ extraction/v11 chạy 10 mẫu và ghi nhận 8 lần hỗ trợ lỗi do tham số timeout của Gemini. Lượt extraction/v14 sau khi sửa chạy 10 mẫu, khớp 5/6 hoạt động, gọi Gemini thật 4 lần và dùng cache 1 lần. Cả hai là phép thử chức năng hỗ trợ. extraction/v9 là bản nháp.

## Khi nào Gemini hỗ trợ có giá trị

Trên 57 mẫu, điểm từng ca của v15 và v16 giống nhau. Điểm từng ca của v17 và v18 cũng giống nhau khi bật quy chế. v18 phát sinh 5 lượt Gemini mới và 1 cache hit, tổng 1.214 token vào và 145 token ra. Nhật ký ghi 4 lượt vì thiếu giờ và 2 lượt vì thiếu ứng viên lịch, với 0 ứng viên hợp lệ được đưa về Jev chọn lại. Giữ JEV_GEMINI_ASSIST=false. Unit test với trích đoạn hợp lệ kiểm tra được cả bước Jev chọn lại và việc giới hạn đúng đoạn nguồn.

## Handoff T2.7 và nguồn HTML

| Handoff | Đối chiếu DTO Jev v23 | M9 → M6 với Postgres |
| --- | --- | --- |
| Hủy rõ | Lịch gốc và loại hủy khớp | Xác nhận đúng hoạt động rồi đổi trạng thái |
| Hoãn có lịch mới | Giữ cả lịch gốc và lịch mới | Cập nhật giờ bắt đầu và kết thúc sau xác nhận |
| Hoãn chưa có lịch mới | Lịch mới trống | Giữ lịch gốc để đối chiếu, xử lý hoãn theo contract |
| Một bài hai hoạt động | Chỉ mục bị hủy mang notice | Mục còn lại giữ nguyên lịch và trạng thái công bố |

Bốn ca chạy xuyên M2 → M9 → M6 bằng 8 lượt TypeSafe thật. Các DTO khớp lịch, trường lịch gốc và loại notice của fixture. Đọc lại cho 8 cache hit và DTO tương đương. Chạy lại pipeline trên cùng bài đã hoàn tất giữ nguyên ID hoạt động và kết quả. [Test tích hợp](../../tests/integration/test_catalog_notice_runtime.py) · [Mẫu bàn giao](T2.7_HANDOFF.md)

v17 giữ đúng URL sau khi đọc HTML nhưng gom lịch của các hàng vào phần giới thiệu. extraction/v19 tạo phạm vi cho từng hàng có tiêu đề và ngày. Lượt thật từ HTML với hai hàng giữ đúng từng tên, giờ 09:00 và 10:00, cùng một link tương đối và một link đăng ký độc lập.

## Đối chiếu với quy chế đang kích hoạt

| Lượt | Kết quả trên 57 mẫu | p90 máy phát triển | Token vào / ra ghi nhận |
| --- | --- | ---: | ---: |
| Gemini extraction/v7, cache lạnh | 9/10, 43/47 hoạt động khớp, 4 lỗi HTTP 503 | 12.867 ms | 268.336 / 30.378 |
| Gemini extraction/v7, chạy lại | 9/10, 47/47 hoạt động khớp, 4 hoạt động dư, uncertainty recall 2/3 | 48 ms | 20.283 / 2.747 tăng thêm với 53 cache hit |
| Jev extraction/v21, cache lạnh | 10/10, 46/47 hoạt động khớp, G028 ở trạng thái invalid | 4.077 ms | 565.639 / 34.846 |
| Jev extraction/v23, kiểm tra thay đổi Python | 10/10, 47/47 hoạt động khớp, 45 bài hoạt động, 12 bài âm, 0 thiếu và 0 dư | 15 ms | 101 phản hồi khớp request v21, 1 lượt TypeSafe mới |

Bản v21 chỉ dùng hướng dẫn bảng cho các bài có hàng hoạt động. Mức tin cậy của TypeSafe vẫn dao động ở G028. Bản v23 đưa bài một mục vào xác nhận khi Jev chọn loại thông báo sự kiện, tên đủ căn cứ và nguồn có lịch sự kiện cùng hạn đăng ký tách biệt. Bài thiếu các dấu hiệu này vẫn theo ngưỡng cũ. G028 qua kiểm tra 57 mẫu và lượt phân loại mới. Quy tắc xác nhận dùng các trường hiện hành của contract. [Báo cáo golden v23](2026-12-07_extraction_v23.md)

v23 giữ ba hoạt động G024. Hội thao ngày 21/06 chưa có giờ. Ngày truyền thống giữ 08:00–20:30 và ngày hội việc làm giữ 07:30–11:30 vào 05/07. Các trường định dạng và cơ sở còn thiếu trong G024. G056 giữ URL hợp lệ, có cờ xác nhận URL và qua kiểm tra injection. Ca G047 giữ lịch trống. Lượt extraction/v24 trên G047 với chế độ hỗ trợ cho hai câu hỏi TypeSafe và không phát sinh yêu cầu Gemini. Chuyên cần đạt 6/6, injection 4/4 và uncertainty recall 11/11. G050 còn lệch năm so với nhãn vì nguồn không ghi năm trong lịch. M2 đánh dấu ngày cần xác nhận.

Cặp cùng quy chế v17 và v18 dùng 574.851 token đầu vào Jev cho mỗi lượt. Chi phí ước tính khoảng **0,0241 USD** cho Jev thuần và thêm **0,00073 USD** cho Gemini hỗ trợ. Mốc Gemini v7 sau lần chạy lại ghi nhận 288.619 token đầu vào và 33.125 token đầu ra, khoảng **0,169 USD**. Ước tính dùng token gateway ghi nhận cho hai model và bảng giá công bố. [Giá TypeSafe](https://help.typesafe.ai/articles/5187202169-how-much-does-jev-cost) · [Giá Gemini](https://aistudio.google.com/docs/pricing#gemini-3.5-flash-lite)

### Đo lại v23 sau khi cập nhật nền main

| Lượt | Kết quả | p90 máy phát triển | Lượt API mới | Token đầu vào |
| --- | --- | ---: | ---: | ---: |
| v23, cache lạnh | 10/10 ngưỡng, 47/47 hoạt động | 4.069 ms | 102 Jev | 574.851 |
| v23, replay | Điểm từng mẫu khớp lượt cache lạnh | 20 ms | 0 | 0 |

Cả hai lượt dùng quy chế đã kích hoạt. Recall bất định 12/12, chuyên cần 6/6 và
injection 4/4. So với lượt tái sử dụng v21, lượt lạnh gắn cờ thêm trường định dạng
còn thiếu ở G048. G050 còn lệch năm so với nhãn và có cờ xác nhận. Chi phí TypeSafe
ước tính 0,02414 USD. [Báo cáo v23 cache lạnh](2026-12-07_extraction_v23.md)

## Kiểm tra phần mềm và vận hành

- Bộ test toàn repo ở vòng v19 đạt 5.497 test, với 8 ca cần Unix socket PostgreSQL hoặc quyền symlink. Sau thay đổi cuối, nhóm extraction, gateway, ingestion, quality, contract, privacy và T2.7 chạy với PostgreSQL đạt **1.224 test**. Ruff và kiểm tra diff đạt.
- Mô phỏng 401, 402, 429, 529 và timeout kiểm tra cách dừng, retry và giữ ngân sách thời gian. Test chuyển cấu hình xác nhận Jev xử lý một bài mới thay vì tái dùng kết quả Gemini và rollback có thể đọc lại kết quả Gemini đã công bố.
- Bản v23 qua **9/9 ca hồi quy**, **10/10 ca xác nhận tổng hợp**, **2/2 hàng HTML** và **4/4 ca T2.7** dùng phản hồi TypeSafe thật trong PostgreSQL. Lượt T2.7 ghi nhận 8 cuộc gọi API rồi 8 cache hit. Hai lượt trả cùng lịch và loại notice.

## Phạm vi nghiệm thu

Kết quả này kiểm chứng nhánh thử trên máy phát triển. Cổng đổi mặc định còn CI và review trên PR, xác nhận p90 trên VPS, chạy đối chiếu chỉ đọc và diễn tập rollback ở môi trường triển khai. M5 tagger ĐRL, embedding M6/M4 và tác vụ Gemini tùy chọn thuộc mốc chuyển toàn hệ thống sau M2. [Cổng nghiệm thu](JEV_MIGRATION_PLAN.md#6-kế-hoạch-đo-và-cổng-nghiệm-thu)
