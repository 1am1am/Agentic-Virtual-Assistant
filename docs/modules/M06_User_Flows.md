# M6 — Danh mục hoạt động nhìn từ người dùng

[Quay lại bản đồ tài liệu M6](M06_Activity_Catalog_and_Dedup.md)

M6 giúp sinh viên tìm hoạt động đã được đưa vào danh mục, xem thông tin rõ ràng và biết hoạt động thay đổi ra sao. Mục này mô tả trải nghiệm dự kiến của app. Bản local đã có trang danh mục và chi tiết để xem thử. Một số bước dưới đây cần kết nối với module phụ trách trước khi kiểm được trên app chung.

| Tôi muốn | Tôi làm gì? | App làm gì? |
|---|---|---|
| Tìm hoạt động | Mở **Hoạt động**, gõ tên hoặc chọn bộ lọc rồi mở một kết quả. | Danh mục thu hẹp kết quả và chia trang. Bản local đã hỗ trợ tìm tiếng Việt không dấu. |
| Xem hoạt động có phù hợp | Mở trang chi tiết để xem lịch và địa điểm, rồi xem các ô ĐRL, gợi ý và theo dõi khi có dữ liệu. | M6 hiển thị thông tin hoạt động và chỗ dành cho từng ô. M5 đánh giá ĐRL, M7 gợi ý, M8 phụ trách theo dõi và trùng lịch. |
| Đưa một hoạt động mới lên danh mục | Gửi thông báo qua màn của M9. Nếu app chưa chắc thông tin hoặc nghi bài đã có, tôi kiểm lại khi được hỏi. | M2 đọc thông báo. M6 lưu, tìm bản có thể trùng và trả kết quả để M9 xử lý bước xác nhận. Hoạt động chờ xác nhận chỉ hiện cho người đã gửi. |
| Xem điều gì đã đổi | Mở một hoạt động và xem lịch sử chỉnh sửa. | M6 ghi các lần thay đổi và cho biết thông tin đến từ AI hay đã được người dùng xác nhận, tùy từng trường. |

Ví dụ, một workshop có hai bài đăng. App so sánh thông tin để biết có thể là cùng một workshop. Nếu chưa chắc, M9 đưa ra bước xác nhận thay vì để sinh viên thấy hai bản đã đăng rồi tự đoán bản nào đúng. Trường hợp chỉ đổi cơ sở là một điểm nhóm cần kiểm lại khi ráp. Sau xác nhận, phòng và Zoom đang có phải được giữ nếu người dùng không chọn sửa chúng.

Hướng tích hợp đang đề xuất là tách thông báo **hủy** khỏi thông báo **hoãn**. Khi hoãn mà chưa có lịch mới, hướng đề xuất là giữ lịch hiện có và giải thích rằng app chưa thể cập nhật. Xem [sổ thay đổi](M06_Changes_and_Integration.md) để biết phần nào đã có và phần nào cần nhóm thống nhất.

## M6 đã làm đến đâu?

Bảng này bao quát tám đầu việc. “Đã kiểm local” nghĩa là nhóm đã thấy kết quả trong test hoặc bản xem thử. Cột cuối nói rõ phần còn cần kiểm khi các module chạy cùng nhau.

| Việc | Người dùng nhận được gì? | Đã thấy kết quả gì và còn thiếu gì? |
|---|---|---|
| T6.1 · Lưu và xem hoạt động | Một hoạt động có thể có nhiều buổi và nhiều nguồn. Bản chờ duyệt dành riêng cho người đã gửi. | Đã thử tạo, mở lại, cập nhật và kiểm quyền xem trên cơ sở dữ liệu thử. Cần chạy lại từ màn gửi bài và đăng nhập thật. |
| T6.2 · Danh mục và chi tiết | Tìm bằng chữ có dấu hoặc không dấu, lọc và chuyển trang. Kết quả hiện thông tin, nguồn và trạng thái hoạt động. | Đã xem thử trên web với dữ liệu PostgreSQL. Ô ngày bỏ trống dùng được, khoảng ngày ngược được báo rõ, tìm sai hiện danh sách rỗng, mục đã hủy có thể lọc riêng. Cần xem lại trên khung trang chung, màn hình nhỏ và các ô do module khác cung cấp. |
| T6.3 · Nhận diện trùng | App so thông tin bài mới với danh mục để quyết định gộp, hỏi người gửi hoặc tạo bản mới. | Đã thử các nhánh bằng dữ liệu kiểm thử. Kết nối AI và độ chính xác trên bộ bài thật của nhóm vẫn cần đánh giá. Các phương án mới về bài nhiều hoạt động và thiếu embedding còn chờ thống nhất. |
| T6.4 · Gộp và ghi lịch sử | Khi thông tin thay đổi, người dùng có thể xem điều gì đổi và nguồn nào cung cấp. | Đã thử cập nhật lại từ cùng nguồn, giữ thông tin cần giữ, ghi lịch sử và hoàn tác trên cơ sở dữ liệu thử. Việc gửi thông báo sau khi lưu đã thử với phần phát sự kiện mô phỏng. Hủy/hoãn và xung đột lịch giữa hai nguồn còn trường hợp cần phối hợp. |
| T6.5 · Áp lựa chọn của người gửi | Có phần xử lý tạo tay, đăng, gộp, chỉnh sửa, hủy hoặc từ chối theo lựa chọn. | Đã thử qua M9 mô phỏng. Đổi cơ sở mà chuyển nguyên dữ liệu thô làm mất phòng và Zoom. Ca thử bỏ qua hai mục không được gửi giữ được chúng. Cần kiểm cách M9 thật truyền lựa chọn và xử lý khi dữ liệu đã đổi sau lúc mở màn xác nhận. |
| T6.6 · Lọc theo ĐRL và xem lịch sử | Có thể xem và lọc theo kết quả M5 cung cấp, mở lịch sử của hoạt động xem được. | Đã đọc được dữ liệu ĐRL trên cơ sở dữ liệu thử và kiểm danh sách không lặp khi một hoạt động có nhiều phương án điểm. Cần chốt nghĩa hai bộ lọc ĐRL khi dùng chung. Trang lịch sử đã mở được ở bản xem thử, còn kiểm quyền với đăng nhập thật. |
| T6.7 · Kiểm chất lượng và tốc độ | Người dùng cần thấy danh mục phản hồi nhanh và ít trường hợp gộp sai. | Đã đo thử trên 2.000 dòng và bổ sung 12 hoạt động cùng 7 cặp gắn nhãn thử. Các phép đo là của môi trường local. Chưa đủ mẫu đại diện để kết luận đạt 0 gộp nhầm và tìm được ít nhất 80% cặp trùng. |
| T6.8 · Tóm tắt thay đổi | Có câu mẫu mô tả điều đã đổi. Có thể dùng AI viết câu tóm tắt khi nhóm bật tính năng này. | Đã thử câu mẫu và cách dự phòng khi phần AI được mô phỏng. Tính năng AI mặc định tắt. Cần kiểm kết nối và cấu hình thật khi tích hợp. |

## Đọc kết quả kiểm thử thế nào?

- **Giao diện:** lượt kiểm giao diện tự động ghi 18 ca qua. Sau khi sửa bản xem thử, nhóm kiểm lại 127 ca về trang danh mục, chi tiết và lịch sử. Lượt bổ sung tìm tiếng Việt ghi 99 ca tìm/đọc/chọn kết quả qua. Đây là ba lượt khác nhau.
- **Lưu và xử lý:** 10 ca qua trên PostgreSQL thử, gồm xử lý lại một bài, lưu hoặc hoàn tác, địa điểm, danh sách rỗng, thiếu giờ kết thúc và tốc độ danh mục. Phần điều phối bài, gửi sự kiện và AI có mô phỏng. Trong số đó, có ca qua vì đã tái hiện việc mất phòng/Zoom, ghi đè danh sách rỗng hoặc dừng ở trường hợp thiếu giờ kết thúc.
- **Các lượt kiểm rộng:** báo cáo có các lượt 1.970, 1.974 và 1.978 test qua, ở các mốc và phạm vi khác nhau. Lượt 1.974 có 4 ca PostgreSQL bỏ qua, lượt 1.978 có 2 ca bỏ qua. Các số này được đọc riêng theo từng lượt.

Nếu cả nhóm chỉ xem thử vài phút, đi ba luồng: **tìm → mở chi tiết**, **gửi bài → xác nhận khi nghi trùng**, **cập nhật → xem lịch sử**. Phân công khung trang và các ô chi tiết nằm trong [tài liệu giao diện chung](Frontend_and_User_Interface.md). Các việc tự bổ sung và đầu mối phối hợp nằm trong [sổ thay đổi](M06_Changes_and_Integration.md).
