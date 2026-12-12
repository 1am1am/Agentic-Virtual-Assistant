# Bàn giao giao diện CampusQuest và Google Calendar

**Ngày 13/12/2026** · Nhánh `ui/campusquest-feedback-calendar-20261213` · Nền `main` tại `a1b9b67`

**Trạng thái** — Đã sửa code. Nhóm cần kiểm tra thủ công bản cuối, ưu tiên đường quay về từ Google Calendar và thao tác đặt lại điểm. Chưa xác nhận bằng tài khoản Google thật.

## Những thay đổi người dùng sẽ thấy

| Màn hình | Thay đổi |
| --- | --- |
| Toàn ứng dụng | Header xanh sage, footer xanh bạc hà. Các khối nội dung dùng nền trắng hoặc xanh xám nhạt thay cho nền kem. Giữ màu riêng cho cảnh báo và các loại sự kiện. |
| Trang chủ và Hỏi nhanh | Thu gọn “CampusQuest hôm nay”, gom giờ và hạn đăng ký, làm nổi nút “Xem và lên kế hoạch”. Các lựa chọn theo tuần và cuối tuần tự xuống hàng trên màn hình hẹp. Trang gợi ý theo lịch ghi rõ khi dùng lịch Google giả lập. |
| Khám phá và Gợi ý | Thẻ có viền, hiệu ứng khi rê chuột và chỉ báo khi điều hướng bằng bàn phím. Bấm vào vùng thẻ để mở hoạt động. Nút lưu, phần giải thích và thao tác ẩn gợi ý vẫn dùng riêng. Rút gọn câu báo thiếu giờ và điều kiện tham gia. |
| Các trang có bộ lọc | Ghim bộ lọc dưới header ở Khám phá, Gợi ý, Nguồn, Theo dõi, bài đã gửi, thông báo, ĐRL, quy chế và quản trị. Màn hình thấp từ 30rem trở xuống dành chỗ cho nội dung. Bộ đếm lọc nâng cao bỏ qua trạng thái mặc định “Đã công bố”. |
| Lịch | Tách phần kết nối và bộ lọc khỏi danh sách hoạt động trong ngày. Trên điện thoại, bộ lọc thu gọn và chỉ còn một nút “Hôm nay”. |
| ĐRL và quy chế | Hiển thị “Học kỳ 3” cùng cách viết với hai kỳ trước. Hộp “Đặt lại điểm” nằm giữa màn hình, nêu rõ học kỳ và loại điểm sẽ xóa, mặc định đặt tiêu điểm vào “Hủy”. Trang quy chế ẩn mã phiên bản và mã quy tắc, lọc theo tên nhóm, vẫn giữ trích dẫn và nguyên văn. |
| Quản trị hoạt động và duyệt bài | Thu gọn bộ lọc. Trên desktop, thanh duyệt hàng loạt thay chỗ thanh lọc khi chọn bài. Chế độ Tóm tắt giới hạn tiêu đề và địa điểm ở hai dòng. Cột “Nguồn & Tin cậy” mở liên kết HTTP(S), nội dung gốc hoặc ảnh. Nếu thiếu dữ liệu, hiển thị “Chưa có nguồn”. |

## Luồng kết nối Google Calendar

Người dùng mở cài đặt từ một trang trong app. Trang cài đặt dùng cùng một địa chỉ quay về cho liên kết “Quay lại”, form kết nối và form kết nối lại. Server kiểm tra địa chỉ nội bộ rồi lưu vào cookie OAuth đã ký.

| Tình huống | Kết quả mong đợi |
| --- | --- |
| Vào từ Lịch, đổi tháng, đổi lớp hiển thị và chọn ngày | Link cài đặt lấy tháng và lớp từ lưới lịch hiện tại, kể cả sau khi HTMX tải lại lưới. Kết nối thành công quay về đúng tháng, lớp và ngày đã chọn. |
| Vào từ Gợi ý, Theo dõi, Hồ sơ hoặc Trang chủ | Trở về trang xuất phát với tham số lọc và vị trí neo nếu có. Trang “Dành cho bạn” là trang chủ `/`. |
| Từ chối quyền, kết nối hết hạn hoặc đồng bộ lần đầu thất bại | Hiện thông báo tại Cài đặt lịch, giữ đường về để người dùng thử lại. Phiên OAuth không hợp lệ trả về lỗi 422. |
| Đổi lịch, chỉnh nhắc hạn hoặc ngắt kết nối | Giữ đường về sau khi lưu. Đã sửa lỗi hàm chuyển hướng tự gọi lại chính nó. |
| Mở trực tiếp cài đặt hoặc địa chỉ quay về không hợp lệ | Khi thiếu nguồn hợp lệ, giữ người dùng ở Cài đặt lịch sau kết nối và cho phép quay về Lịch tháng. |

## Kiểm tra thủ công trước khi gộp

- [ ] **Ưu tiên 1** — Từ `/calendar`, chọn tháng khác, tắt một lớp, chọn ngày rồi kết nối. Xác nhận đường về không nhảy về `/`. Thử lại từ `/recommendations` với bộ lọc đang bật.
- [ ] **Ưu tiên 2** — Trong cài đặt lịch, lưu mốc nhắc, đổi lịch và ngắt kết nối bằng tài khoản thử. Kiểm tra thông báo, đường về và khả năng kết nối lại.
- [ ] **Ưu tiên 3** — Tại `/dashboard`, đổi học kỳ, mở hộp đặt lại rồi dùng Hủy hoặc Escape. Xác nhận điểm giữ nguyên. Chỉ thử xác nhận xóa trên dữ liệu dùng để thử.
- [ ] Kiểm tra thẻ hoạt động bằng chuột, bàn phím và cảm ứng. Thử lưu, bỏ lưu và mở “Lý do và tùy chọn” mà không bị chuyển trang.
- [ ] Kiểm tra `/regulation` bằng cách chọn tên nhóm, tìm nội dung và mở “Xem nguyên văn”. Kiểm tra bố cục trang chủ và các nút gợi ý trên màn hình hẹp.
- [ ] Tại `/admin/moderation?view=compact`, thử bài có link, văn bản, ảnh và bài thiếu nguồn. Chuyển sang Chi tiết, chọn nhiều bài rồi cuộn để kiểm tra hai thanh công cụ.

## Môi trường và phạm vi xác minh

- Dựng môi trường theo [README](../../README.md). Bản demo trên máy người phát triển dùng cổng `8766`, PostgreSQL riêng, tắt tác vụ nền và dùng lịch giả lập. Cổng này không phải cấu hình mặc định của repo.
- Chế độ giả lập cần `FEATURE_GOOGLE_CALENDAR=true`, `GOOGLE_CALENDAR_MODE=fake` và `CALENDAR_TOKEN_KEY` là khóa Fernet hợp lệ. Google thật cần thêm thông tin OAuth và URI callback đúng môi trường. Không đưa khóa hoặc mật khẩu vào Git.
- Nhánh này không thêm migration, dependency hay thay đổi công thức tính điểm. Code nền đã có migration `0010` cho nhắc lịch. Nếu môi trường còn ở `0009`, kiểm tra phiên bản trước khi thử chức năng này. Database chung chưa được nâng cấp trong đợt sửa UI.
- **Đã kiểm tra ở các bản trung gian** — 337 test giao diện và chức năng liên quan, 47 test học kỳ và 6 test giải thích gợi ý đã qua ở những thời điểm khác nhau. Các con số này không phải kết quả của commit cuối.
- **Còn chờ** — Chưa chạy lại bộ test sau các sửa đổi cuối về điều hướng, hộp thoại, thẻ và bố cục. Đã bổ sung trường hợp hồi quy trong `tests/unit/calendar/test_web.py` cho đường về sau OAuth và ngắt kết nối. CI hiện chạy khi mở PR hoặc push vào `main`.

## Vị trí bàn giao code

| Phần cần xem | File chính |
| --- | --- |
| Điều hướng lịch | [Route và OAuth](../../app/modules/calendar/web.py), [trang lịch](../../app/web/templates/calendar/month.html), [cài đặt](../../app/web/templates/calendar/settings.html), [calendar.js](../../app/web/static/js/calendar.js), [app.js](../../app/web/static/js/app.js) |
| Giao diện chung và thẻ | [app.css](../../app/web/static/css/app.css), [catalog.css](../../app/web/static/css/catalog.css), [discovery.css](../../app/web/static/css/discovery.css), [personal.css](../../app/web/static/css/personal.css) |
| Gợi ý và ĐRL | [Nội dung gợi ý](../../app/modules/recommendation/), [mẫu giao diện gợi ý](../../app/web/templates/recommendation/), [bảng điểm và quy chế](../../app/web/templates/drl/) |
| Quản trị | [Hàng đợi duyệt](../../app/web/templates/admin/moderation.html), [quản lý hoạt động](../../app/web/templates/admin/activities.html), [admin.css](../../app/web/static/css/admin.css) |

Codex hỗ trợ chỉnh code, cập nhật các trường hợp kiểm thử và tổng hợp bàn giao.
