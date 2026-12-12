# CampusQuest UI Design

## Định hướng

CampusQuest giúp sinh viên HCMUS xem lịch, chọn hoạt động, kiểm tra thông tin và theo dõi ĐRL. Thiết kế theo hướng **modern-minimal**, sáng và nhẹ, với mốc thời gian dễ quét và một hành động chính trong mỗi nhóm tác vụ.

Dùng nền trắng, chữ đen và xám. Màu xanh xám đánh dấu lựa chọn, màu cát dành cho điểm nhấn nhỏ. Lưới ảnh, nhịp chữ và khoảng trắng phân tách nội dung. Hạn chế khung lồng nhau và hiệu ứng chuyển màu.

Đọc [AGENTS.md](AGENTS.md) để biết phạm vi thay đổi, [quy ước frontend](docs/modules/Frontend_and_User_Interface.md) cho nhãn và hành vi, và [style guide T1.7](docs/notes/t1-7-style-guide.md) cho cách tích hợp Jinja và HTMX. Tài liệu này ghi quy tắc thị giác dùng chung cho các màn hình.

## Danh mục và hình ảnh

Danh mục dùng lưới ảnh rộng và hàng điều khiển gồm bộ lọc nâng cao, Cơ sở và Thời gian. Tìm theo tên, chọn loại hoạt động, khoảng ngày, trạng thái và tiêu chí ĐRL trong bộ lọc nâng cao. Ngày và giờ luôn nằm ngay dưới ảnh, tiếp theo là tên hoạt động, cơ sở và hạn đăng ký khi có. Bấm ảnh hoặc tiêu đề để xem chi tiết. Biểu tượng đánh dấu cho phép theo dõi nhanh và mở hoạt động đã lưu. Trang chi tiết tách ngày giờ và địa điểm bằng nhãn riêng.

Header dùng năm mục điều hướng theo thiết kế CampusQuest. Tên CampusQuest mở trang giới thiệu. Mục ĐRL của tôi nằm trong menu tài khoản. Footer có liên kết hỗ trợ và biểu tượng mời vào máy chủ CampusQuest HCMUS. [Biểu tượng Discord](https://github.com/simple-icons/simple-icons/blob/develop/icons/discord.svg)

Ảnh WebP và ba hình minh họa SVG được lưu trong repo. Ảnh bìa minh họa chủ đề, ưu tiên tránh lặp ảnh giữa các mục liền nhau. Ảnh trang chào chụp Tòa I ở cơ sở Nguyễn Văn Cừ và được ghi nhận theo CC0 1.0. [Ảnh HCMUS](https://commons.wikimedia.org/wiki/File:T%C3%B2a_nh%C3%A0_I_Tr%C6%B0%E1%BB%9Dng_%C4%90%E1%BA%A1i_h%E1%BB%8Dc_Khoa_h%E1%BB%8Dc_T%E1%BB%B1_nhi%C3%AAn_(C%C6%A1_s%E1%BB%9F_227_Nguy%E1%BB%85n_V%C4%83n_C%E1%BB%AB).jpg)

### Nguồn ảnh danh mục

Các ảnh dưới đây dùng [Unsplash License](https://unsplash.com/license).

- Sổ tay của Clay Banks và kiến trúc của Sara Ruffoni. [Sổ tay](https://unsplash.com/photos/n9AaeihA9HI) · [Kiến trúc](https://unsplash.com/photos/FrKXwkAoW2g)
- Nhóm sinh viên của Vitaly Gariev và giảng đường của Zsófia Hajnal. [Nhóm sinh viên](https://unsplash.com/photos/8gAbl776pc0) · [Giảng đường](https://unsplash.com/photos/I8PUo5Xk8DU)
- Thư viện của Kris Tian và hội trường của Renaldo Kodra. [Thư viện](https://unsplash.com/photos/KQpe0PJ5S7k) · [Hội trường](https://unsplash.com/photos/9dela-to5c4)
- Hoạt động tình nguyện của Vitaly Gariev và cầu lông của Irish83. [Tình nguyện](https://unsplash.com/photos/WwWPcQkzHPk) · [Cầu lông](https://unsplash.com/photos/07HijgJPKrM)

## Tokens và bố cục

[app.css](app/web/static/css/app.css) là nguồn giá trị của token `--cq-*`. Dùng token theo vai trò để một thay đổi ở hệ thiết kế đi qua mọi trang.

| Thành phần | Cách dùng |
| --- | --- |
| Nền và bề mặt | `--cq-paper` cho nền, `--cq-surface` cho panel và nhãn trắng, `--cq-tray-mint` và `--cq-tray-cream` cho nhóm nội dung. Chỉ dùng viền mảnh cho điều khiển và vạch phân cách cần thiết. Dùng bóng nhẹ cho menu nổi. |
| Chữ | `--cq-font` dùng Be Vietnam Pro lưu trong repo, với các trọng lượng 400, 500, 600 và 700. Thang thiết kế dùng 64, 36, 20 và 16 px cho các cấp chữ chính. Giờ, ngày và điểm dùng số có độ rộng đều. |
| Màu hành động | `--cq-action` cho nút chính, `--cq-action-deep` cho hover và cạnh nút, `--cq-mint` cho lựa chọn. Cảnh báo, lỗi, xác nhận và thông tin dùng các token ngữ nghĩa riêng. |
| Kích thước | Dùng thang `--cq-s*` theo bước 4 px. Container mặc định tối đa `71.75rem` với lề tối thiểu 16 px. Bo góc 6 px cho điều khiển và 8 px cho panel. Dùng dạng viên cho nút đăng nhập và nút chính của trang giới thiệu. Nút và ô nhập dùng `--cq-tap` (`2.75rem`). |

- Trang đầy đủ dùng [base.html](app/web/templates/base.html), tự khai báo một `<main class="container">` và một tiêu đề chính. Form và nội dung hẹp có thể dùng `.cq-page-narrow` hoặc mẫu trang xác thực. Giữ shell chung, nhãn điều hướng và `aria-current`.
- Danh sách thời gian dùng `.cq-tray` và hàng trắng với cột giờ, tiêu đề, thông tin cần quyết định và hành động nếu có. Xem [activity card](app/web/templates/components/activity_card.html). Khi hẹp, xếp các phần theo thứ tự đọc. Bảng rộng cuộn trong `.table-scroll`.
- Dùng nút chính màu mực, nút phụ dạng viền và liên kết cho điều hướng. Ưu tiên dùng lại [component chung](app/web/templates/components/) và CSS theo phạm vi module. Thay đổi token, shell hoặc component chung cần phối hợp với M1 hoặc chủ component.

## Trạng thái và khả năng tiếp cận

- Dùng [icon SVG chung](app/web/templates/components/icon.html) cho biểu tượng chức năng. Trạng thái luôn có chữ, đi kèm icon hoặc viền khi hữu ích. Điều khiển chỉ có icon cần tên truy cập.
- Theo dõi hoạt động phản hồi ngay tại nút. Khóa khi gửi và hiển thị kết quả trong cùng vùng. Cho phép thử lại với lỗi kết nối.
- Giữ focus rõ với `:focus-visible`, nhãn có liên kết với ô nhập và thứ tự tab theo luồng đọc. Tôn trọng `prefers-reduced-motion` và dùng chuyển động ngắn để phản hồi thao tác.
- Viết tiếng Việt ngắn, cụ thể. Dùng nhãn cố định theo quy ước frontend, ví dụ **Từ thông báo**, **Ước tính**, **Chưa rõ** và **Cần kiểm tra**. Hiển thị lý do và bước tiếp theo khi có lỗi, thiếu dữ liệu hoặc cần người dùng xác nhận.
- Dùng bộ lọc ngày giờ và điểm hiện có để giữ múi giờ Việt Nam và thể hiện đúng thời gian chưa rõ. Giữ trạng thái người dùng xác nhận tách biệt với dữ liệu AI trích xuất.
- Khi chỉnh template, giữ route, tên field, CSRF, autoescape và cơ chế HTMX của luồng hiện có. Kiểm tra trạng thái tải, danh sách trống, phản hồi thành công và lỗi `422` với form hoặc partial có liên quan.
- Bỏ badge trang trí, emoji thay icon, gradient lòe loẹt, card lồng nhiều tầng và chỉ số minh họa tự thêm. Dành không gian cho thời gian, nguồn dữ liệu và hành động mà sinh viên thực sự cần.

## Cách dùng skill thiết kế

1. **[Hallmark](https://github.com/Nutlope/hallmark)** đặt nền thị giác. Lấy Dose làm tham chiếu cho chất liệu và nhịp bố cục, rồi bám bộ token và mẫu CampusQuest trong repo.
2. **[Taste Skill](https://github.com/Leonxlnx/taste-skill)** rà thứ tự đọc, độ rõ của hành động, câu chữ và bố cục trên trình duyệt. Dùng dữ liệu đại diện của luồng đang làm.
3. **[Unslop](https://github.com/heydamir/unslop)** rà lượt cuối theo thứ tự khoảng cách, màu, icon, câu chữ, chữ, bố cục, chi tiết, hình ảnh và chuyển động. Giữ những chi tiết phục vụ tác vụ hoặc truyền đạt trạng thái.

4. **UI UX Pro Max** hỗ trợ rà phân cấp chữ, lưới co giãn, tương phản và dấu hiệu focus trên web.

Khi skill gợi ý đổi font, theme, stack hoặc cấu trúc trang, dùng bộ quy tắc CampusQuest và luồng hiện có để quyết định.

## Kiểm tra khi sửa UI

- Xem trên trình duyệt ở **360 px** và trên desktop. Kiểm tra tiêu đề dài, chữ tiếng Việt, focus bàn phím, tương phản WCAG AA và vùng cuộn của bảng. Kiểm tra trạng thái đúng với luồng vừa sửa.
- Chạy các guard về màu, icon, Jinja và CSRF cùng test của trang thay đổi. Đính kèm ảnh trước và sau vào PR khi thay đổi hiển thị.

```sh
uv run --locked pytest tests/unit/core/test_ui_guards.py tests/unit/core/test_page_guards.py
```
