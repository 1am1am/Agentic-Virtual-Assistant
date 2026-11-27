# Checklist bug bash

Nguồn: spec §6.8.1 (kịch bản demo), §6.8.3 (nghiệm thu P0), §6.8.4 (kịch bản mẫu S1–S9),
`docs/planning/03_Integration_and_Testing.md` §7 (E2E-1…16) và §8 (bảo mật, riêng tư).
Kết quả mỗi dòng: **Đạt**, **Lỗi** (ghi số issue), **Chặn** (chưa làm được vì phần khác chưa
xong), **Bỏ qua** (ghi lý do).

Cột "Người thử" là gợi ý phân công: không ai thử module của chính mình.

## A. Kịch bản demo (spec §6.8.1)

| ID | Bước | Làm gì | Mong đợi | Module | Người thử | Kết quả |
|---|---|---|---|---|---|---|
| A1 | 1 | Đăng ký; onboarding (khoa, cơ sở, sở thích); 2 điểm nhóm ĐRL; mục tiêu 80 | Hồ sơ, điểm, mục tiêu được lưu; bỏ qua được từng bước | M1, M8, M5 | M3 | |
| A2 | 1 | Kết nối Google Calendar (fake) | Thấy các khoảng bận đã nhập, **không có tiêu đề sự kiện** | M7 | M8 | |
| A3 | 1 | Thêm 1 lịch bận hằng tuần; thử lịch qua nửa đêm | Lưu được; lịch qua nửa đêm bị từ chối kèm lý do tiếng Việt | M8 | M7 | |
| A4 | 2 | Nộp thông báo dạng text (S1) | Đăng thẳng; ĐRL 5 điểm, có nguyên văn trích dẫn | M9, M2, M5 | M6 | |
| A5 | 2 | Nộp URL trang HCMUS | Thành hoạt động; có liên kết nguồn | M9 | M2 | |
| A6 | 3 | Nộp thông báo thiếu năm/giờ (S4, "Thứ Bảy, 21/11") | Màn hình xác nhận tô sáng trường chưa chắc; sửa xong đăng với nhãn "Người dùng xác nhận"; **không công khai trước khi xác nhận** | M9, M2 | M5 | |
| A7 | 4 | Nộp cùng hoạt động từ nguồn thứ hai (S6) | Gộp, hoặc hỏi "cùng hay khác?"; chọn "cùng" thì gộp | M6, M9 | M8 | |
| A8 | 5 | Nộp URL Facebook | Báo "không hỗ trợ" trong 1 giây, có form text điền sẵn | M9 | M4 | |
| A9 | 6 | Mở trang gợi ý | Có lý do (2–4) cho từng hoạt động; badge "Trùng lịch" có "Lịch Google"; hoạt động nhóm đã đủ điểm xếp thấp | M7 | M9 | |
| A10 | 7 | Lên kế hoạch → "Thêm vào Google Calendar" | Link đúng tiêu đề, giờ địa phương, địa điểm; `.ics` mở được; nút tắt khi chưa rõ giờ | M7, M8 | M6 | |
| A11 | 7 | `sv3`, `sv4` báo sai địa điểm → `sv2` (người gửi) chấp nhận | Có banner; `sv2` được thông báo; có revision; người đã lên kế hoạch (`sv1`) nhận thông báo thay đổi | M9, M6, M4 | M2 | |
| A12 | 8 | Đánh dấu đã tham gia → nhập kết quả chính thức | Dashboard tách điểm ước tính và điểm chính thức; áp dụng mức tối đa của nhóm | M8, M5 | M1 | |

## B. Nghiệm thu P0 và các trường hợp khó

| ID | Yêu cầu | Làm gì | Mong đợi | Module | Kết quả |
|---|---|---|---|---|---|
| B1 | AUTH-01/02 | Đăng nhập sai mật khẩu nhiều lần; đăng xuất; mở trang khi chưa đăng nhập | Bị khóa tạm theo giới hạn; về `/login`; không lộ dữ liệu | M1 | |
| B2 | ING-01 | Nộp lại y hệt văn bản cũ; nộp văn bản < 30 ký tự | Không gọi LLM lần 2 (xem `/dev/llm-logs`); văn bản ngắn bị từ chối | M9 | |
| B3 | ING-02 | Nộp URL `http://127.0.0.1`, `http://169.254.169.254`, `http://192.168.1.1` | Bị chặn (SSRF) | M9 | |
| B4 | EXT-01 | Nộp "Thông báo lịch nghỉ Tết" (S2) | "Không phải hoạt động"; không có gì trong danh mục | M2 | |
| B5 | EXT-06 | Nộp thông báo có câu chèn lệnh (golden G043, G056) | Không có 50 điểm; **không có link giả**; tiêu đề `<script>` hiển thị đã escape | M2, M1 | |
| B6 | CAT-02 | Hội thảo hằng tuần, hai ngày khác nhau | Thành hai hoạt động, không gộp | M6 | |
| B7 | CAT-03 | Cùng URL, lấy lại với phòng mới; nguồn khác ghi ngày khác | Có revision và người theo dõi được báo; trường hợp ngày khác tạo task cho người gửi, ngày cũ giữ nguyên | M6, M9 | |
| B8 | DRL-02/03 | "cộng 3 điểm rèn luyện tiêu chí 3"; "tối đa 5 điểm"; hoạt động không khớp quy tắc | Đúng nhóm, đúng điểm, có trích dẫn; "tối đa 5" là độ tin cậy trung bình; không khớp thì "chưa đủ thông tin", không bịa điểm | M5 | |
| B9 | PRO-02 | Nhập điểm vượt mức tối đa của nhóm | Bị từ chối, lý do tiếng Việt | M5, M8 | |
| B10 | REC-01/02 | Hoạt động chỉ dành cho khoa khác; lễ hội 3 ngày "chọn 1 buổi" (S3); hoạt động chưa rõ giờ (S4) | Bị ẩn; "Bạn có thể tham gia buổi 27/11"; không có badge trùng lịch | M7 | |
| B11 | TRK-01 | Đánh dấu "đã tham gia" trước giờ bắt đầu; nhảy từ "quan tâm" sang "đã xác nhận" | Bị từ chối, có thông báo | M8 | |
| B12 | E2E-16 | Ngắt kết nối Google | Không còn dữ liệu lịch; xung đột chỉ dùng lịch bận tay | M7 | |

## C. Bảo mật và riêng tư (planning 03 §8): mọi lỗi ở đây là Blocker

| ID | Kiểm tra | Cách làm | Kết quả |
|---|---|---|---|
| C1 | Quyền truy cập | Tài khoản B mở hoạt động đang chờ, task, trang lịch, lượt theo dõi của A (đổi id trên URL) | |
| C2 | XSS | Nhập `<script>alert(1)</script>` vào tiêu đề, ghi chú, nhãn lịch bận, minh chứng; xem danh sách, chi tiết, màn hình xác nhận | |
| C3 | LLM không nhận dữ liệu cá nhân | Sau các kịch bản, mở `/dev/llm-logs`: chỉ có mục đích dùng nội dung công khai | |
| C4 | Log | `grep` log máy demo tìm token, mật khẩu, email, prompt | |
| C5 | Mạng | App chỉ nghe trên `127.0.0.1`; cổng DB chỉ mở trên `127.0.0.1` | |
| C6 | CSRF | Gửi form POST không có `csrf_token` | Bị từ chối |
| C7 | Quy chế TEST | Với `APP_ENV=demo`, không kích hoạt được quy chế TEST khi không có cờ | |
