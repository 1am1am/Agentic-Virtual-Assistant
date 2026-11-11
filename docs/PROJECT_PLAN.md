# CampusQuest — phạm vi PoC

## Vấn đề và mục tiêu

Sinh viên phải tìm hoạt động từ nhiều kênh, đọc các mốc giờ dễ nhầm với hạn đăng ký và tự so lịch bận. CampusQuest gom bài để khám phá và theo dõi, sau đó hỗ trợ đọc một thông báo có căn cứ trước khi sinh viên quyết định tham gia seminar, workshop hay hoạt động rèn luyện.

Nguồn thiết kế ưu tiên là **Frame 5 Agent v2** trên [Miro NhomCT](https://miro.com/app/board/uXjVEUedzig=/). PDF NhomCT có hình tổng quan nhưng bản raster nhỏ; không dùng việc đọc được hình tổng quan để khẳng định đã kiểm chứng toàn bộ chi tiết. Các mô tả cũ gọi sản phẩm là Nhịp học hoặc đưa tra cứu tài liệu vào sản phẩm đã được thay thế theo chỉ dẫn người dùng.

## Luồng chính

1. Xem bài đăng từ website CTSV, Đoàn – Hội, HCMUS; lọc và bấm tim để theo dõi.
2. Chọn “Đọc & so lịch” hoặc dán toàn văn/link vào cùng một ô nhập.
3. URL được bộ đọc lấy một bài công khai; TEXT giữ nguyên nội dung đã dán.
4. AI đề xuất các trường và trích dẫn. Máy kiểm chứng rồi trả bản nháp có cờ thiếu/mâu thuẫn.
5. Sinh viên sửa thông tin, chọn buổi cụ thể nếu cần, xác nhận đối chiếu nguồn.
6. Nhập và xác nhận các khoảng bận liên quan, sau đó xem trùng giờ hoặc trạng thái chưa đủ dữ liệu.

## Phân định phạm vi

| Thành phần | Trong PoC | Giới hạn hiện tại |
|---|---|---|
| Nhập một bài, bản nháp 11 trường | Có | Cần đánh giá trên dữ liệu thật có nhãn |
| So hai khoảng nửa mở | Có | Chưa tính di chuyển, không giải quyết thay sinh viên |
| Đọc URL bằng browser đầy đủ theo S2 | Chưa đầy đủ | Hiện là HTTP bài tĩnh/API CTSV; Facebook cần dán caption |
| Bảng tin, tìm/lọc, theo dõi | Có, phần mở rộng được yêu cầu | Không đảm bảo mọi nguồn hay mọi sự kiện; cập nhật thủ công |
| ĐRL | Chỉ nhắc lại số/tiêu chí ghi rõ có căn cứ | Chưa tính điểm dự kiến, thừa/thiếu hoặc điểm chính thức |
| Đăng ký, minh chứng tham gia, nhắc lịch nền | Chưa | Không bấm link đăng ký tự động |

Không có tìm kiếm tài liệu học phần trong sản phẩm.

## Kiểm chứng và phần còn lại

Unit tests kiểm tra hợp đồng, lỗi mô hình, nguồn bằng chứng, thời gian, bảo vệ URL, các adapter và cổng xác nhận. Kiểm tra trình duyệt bao gồm bảng tin, lọc, theo dõi sau tải lại và luồng nhập → duyệt → so lịch. Bộ 16 ca cũ chỉ là hồi quy tất định.

71 tình huống và 14 bài nguồn trên Miro là yêu cầu đánh giá, chưa được tuyên bố đã chạy đủ. Để kết luận chất lượng thực tế, nhóm cần gán nhãn ít nhất 30 bài đại diện, công bố độ đúng từng trường, tỷ lệ từ chối/thiếu, lỗi không có căn cứ và độ trễ. Cần thử nghiệm tác vụ với sinh viên có đồng ý, không tạo phản hồi hay số liệu giả.

Hướng thương mại hóa tiếp theo: browser reader/nguồn được phép, cập nhật nền, quản lý trạng thái tham gia và minh chứng, đánh giá khả dụng, tài khoản/đồng bộ và kiểm tra bảo mật trước khi triển khai nhiều người dùng. Đây là kế hoạch, không phải tính năng đã hoàn thành.
