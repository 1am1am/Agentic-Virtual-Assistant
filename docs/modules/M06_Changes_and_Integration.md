# M6 — Những gì đã thay đổi và việc cần phối hợp

[Quay lại bản đồ tài liệu M6](M06_Activity_Catalog_and_Dedup.md)

M6 đã triển khai các đầu việc T6.1–T6.8 tại bản local. Mốc đối chiếu main là `638183e`, hợp đồng dữ liệu 1.3.0 và nền cơ sở dữ liệu T1.3. Phần này ghi tác động để nhóm dễ quyết định việc cần phối hợp. Chi tiết code, số liệu và cách chạy lại nằm trong [tài liệu kỹ thuật](M06_Technical_Handoff.md).

## Trong phạm vi M6

| Thay đổi | Tác động |
|---|---|
| Cách tính điểm giống nhau, đọc cấu hình và chia các hàm xử lý | Giúp M6 dễ kiểm và sửa. Giữ chữ ký gọi và cấu trúc dữ liệu chung. |
| Test, dữ liệu mô phỏng và môi trường thử riêng | Giúp nhóm M6 thử độc lập. Khi ráp app, chạy lại với phần thật của từng module để xác nhận. |
| Tìm tiếng Việt không dấu và chỉnh một số trạng thái của trang danh mục trong bản xem thử | Sinh viên có thể gõ “hoi thao” để tìm dễ hơn. Đây là hành vi nhìn thấy trên app. M6 kiểm lại khi đặt vào khung trang chung của M1. |

## Những gì M6 chủ động bổ sung so với mô tả ban đầu

| Phần bổ sung | Trạng thái và tác động |
|---|---|
| Tìm tiếng Việt không dấu | Có trong phần tìm kiếm local. Tìm “hoi thao” vẫn có thể thấy “hội thảo”. Nội dung hiển thị giữ dấu. Đã thử cả tên, tóm tắt và từ khóa không có kết quả. |
| Sửa thao tác trong bản xem thử | Ô ngày trống bị bỏ qua, khoảng ngày ngược có thông báo tiếng Việt. Thêm đường mở lịch sử và dữ liệu mẫu để nhóm kiểm trực tiếp. Các sửa đổi về nhận ô ngày, kết nối trang lịch sử và danh tính xem thử thuộc bản preview. |
| Hiện và lọc hoạt động đã hủy | Bản xem thử có thể tìm mục công khai, đưa mục đã hủy xuống cuối và chọn riêng trạng thái đã hủy. Quyền xem bản chờ duyệt và cách tính “đã diễn ra” được kiểm riêng. |
| Môi trường kiểm riêng | Có bản xem thử với dữ liệu mẫu, bộ kiểm luồng gọi từ M9 mô phỏng, bộ thử PostgreSQL riêng, bài đánh giá tốc độ và dữ liệu cặp hoạt động HCMUS. Những công cụ này giúp phát hiện vấn đề trước khi có đủ module thật. |
| Cấu trúc lưu và lọc ĐRL | M6 nối bản local vào các bảng và view từ T1.3. Đây là phần áp dụng nền do M1 đưa lên main. M6 dùng dữ liệu mục ĐRL của M5 để lọc và hiển thị. |
| Hai cách ứng xử khi bài nhiều hoạt động hoặc thiếu embedding | Có phần thử riêng để đánh giá. Quy tắc đường tắt và điểm dự phòng có thể đổi số lần người dùng được hỏi, nên nằm trong nhóm cần thống nhất bên dưới. |
| Thử nhiều model embedding | Đề xuất thêm bốn ứng viên qua API để sau này so độ chính xác, số lần phải hỏi và chi phí. Model chạy thật chưa được chọn. |

## Các điểm kết nối cần thống nhất

| Điểm cần xử lý | Phối hợp với ai và cần thống nhất gì? |
|---|---|
| Một bài có nhiều hoạt động hoặc chương trình phải xử lý lại bài | M9 biết số hoạt động trong bài. M6 và M9 đề xuất thống nhất cách truyền ngữ cảnh nếu cần. Chỉ dùng đường tắt URL/ngày khi xác định được một hoạt động rõ ràng. M9 kiểm lại luồng chạy lại trên hai worker. M1 tham gia nếu đổi hợp đồng chung. |
| Không lấy được vector hoặc muốn thử model khác | M6/M3 đo cách tính điểm dự phòng và hoạt động bị gộp nhầm. M1 phụ trách gateway và cấu hình nếu chọn model chạy thật. M9 kiểm số lượt phải hỏi người gửi khi nghi trùng. |
| Hủy, hoãn hoặc thông báo chưa rõ hoạt động nào | M1/M2/M6/M9 thống nhất ý nghĩa dữ liệu cũ/mới và cách xác nhận đúng hoạt động. Đề xuất tách hủy và hoãn. M8 kiểm tác động lên nhắc nhở và xác nhận hủy lặp không gửi thông báo hai lần. |
| Đổi cơ sở làm mất phòng hoặc Zoom, hoặc người dùng mở lại lựa chọn cũ | M6/M9 phân biệt trường bỏ qua với yêu cầu chủ động xóa. Test đã tái hiện lỗi ở cách chuyển dữ liệu thô. Cùng kiểm giá trị hiện hành khi áp lựa chọn. M1 tham gia nếu cách biểu diễn cần đổi. |
| Danh sách rỗng hoặc hai nguồn ghi khác nhau về các buổi | M2 xác nhận đầu ra có giữ được khác biệt giữa bài không nhắc và bài nói rõ là không có. M6/M9 thống nhất cách trả và xử lý xung đột về buổi. |
| Phát sự kiện khi chỉ một phần bài nộp được lưu | M1/M6/M9 kiểm rằng chỉ các mục lưu thành công tạo hiệu ứng sau khi giao dịch hoàn tất. Bằng chứng hiện có dùng cơ chế phát sự kiện mô phỏng. M1/M9/M6 kiểm cả trường hợp lưu toàn bài và trường hợp chỉ một mục trong bài bị hoàn tác. |
| Lọc mục ĐRL có nhiều phương án, hoặc hoạt động thiếu giờ kết thúc | M5/M6 chốt nghĩa của hai bộ lọc ĐRL khi kết hợp. M7/M6 chốt hoạt động thiếu giờ kết thúc được tính là còn diễn ra thế nào. |
| Giao diện khi ghép chung | M1 lo khung và kiểu dùng chung. M6 lo danh mục và khung chi tiết. M5/M7/M8/M9 kiểm các ô của mình trong trang chi tiết. |

Các hướng trên là nội dung bàn giao để owner trao đổi. Bảng kỹ thuật ghi các mục B01–B08, hành vi hiện tại và ca nghiệm thu cần chạy lại. Lượt harness PostgreSQL có 10 ca qua với M1/M9 mô phỏng. Một số ca qua vì tái hiện đúng vấn đề đã biết. Chất lượng nhận diện trùng trên bộ nhãn chính thức và nghiệm thu xuyên module cần kết quả riêng.

Muốn xem đủ tám đầu việc bằng lời thường, mở [luồng sử dụng và kết quả đã kiểm](M06_User_Flows.md#m6-đã-làm-đến-đâu).
