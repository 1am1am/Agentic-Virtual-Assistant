# CampusQuest — rủi ro và giới hạn

| Tình huống | Hành vi hiện tại | Rủi ro còn lại |
|---|---|---|
| AI hiểu sai hoặc thiếu trường | Kiểm chứng quote/ngày/số, gắn cờ và duyệt thủ công | Quote nguyên văn vẫn có thể sai ngữ nghĩa; 4B đã bỏ sót địa điểm trong smoke test |
| AI lỗi/timeout/không đủ context | EXTRACTION_FAILED, không giả lập thành công | Người dùng cần thử lại hoặc sửa nguồn; model có thể chậm |
| Hạn đăng ký/check-in/nhiều buổi | Phân vai và gắn cờ, không gộp min/max | Ngôn ngữ lạ vẫn có thể làm sai vai trò; chưa đánh giá đủ 71 ca |
| URL sai/không đủ toàn văn | Bản xem trước cần đối chiếu hoặc FETCH_FAILED kèm đề nghị dán toàn văn | Antigravity có thể không đọc được Facebook, trang đăng nhập hoặc nội dung chỉ trong ảnh |
| URL trỏ mạng riêng/redirect/DNS đổi | Chặn địa chỉ không public, pin IP và kiểm tra lại từng redirect | Cần rà soát độc lập trước triển khai rộng |
| Prompt injection trong bài | Nguồn được xem là dữ liệu. Tuyến Antigravity tắt mạng và yêu cầu trích xuất theo schema | Có thể làm méo đề xuất; cần người duyệt |
| Tin cũ hoặc nguồn thay đổi | Hiện ngày đăng, link gốc, thời điểm cập nhật/cache cũ | Bảng tin không đảm bảo toàn bộ nguồn hoặc còn hạn |
| Bài nhắc ĐRL | Nhãn và câu nguồn, không xác nhận điểm được cấp | Nội dung có thể nói điểm bị trừ hoặc quy định chung |
| Lịch thiếu/không xác nhận | Chưa đủ dữ liệu, không kết luận rảnh | Xác nhận lịch chỉ do sinh viên tự khai |
| So lịch không trùng | Chỉ xét các khoảng nhập đã xác nhận | Không xét di chuyển hay điều kiện tham gia |
| Nội dung HTML độc hại | Render textContent, CSP và static allowlist | Tiện ích trình duyệt ngoài phạm vi bảo vệ |
| Dữ liệu trình duyệt | Hiện thông báo lưu cục bộ, có nút xóa | Không mã hóa, không đồng bộ hay sao lưu |
| Local server bị truy cập ngoài | Loopback + Host/Origin và payload bounds | Không thay thế auth/rate limit cho dịch vụ công khai |

Bộ đọc nguồn chỉ GET, không đăng nhập, đăng ký, gửi biểu mẫu hay thay đổi bài đăng. Bảng tin không lấy mạng xã hội tự động. Lựa chọn xử lý trùng lịch không xóa lịch bận hoặc đăng ký thay sinh viên.

Chế độ Ollama xử lý thông báo trên máy. Chế độ Gemini gửi toàn văn thông báo tới Google và lưu tác vụ khi dùng Antigravity. Google có thể dùng nội dung gói miễn phí để cải thiện dịch vụ. Cache nguồn công khai và audit hash không đưa lên Git. Không hứa xóa an toàn bộ nhớ model/OS cache. Nhóm cần đồng ý và ẩn danh khi đánh giá với sinh viên thật; không đưa dữ liệu riêng tư vào fixture hay công bố phản hồi giả.

Ca cần duy trì: nguồn có chỉ dẫn độc hại, HTML/script, ngày không có năm/ngày vô hiệu, deadline cạnh giờ diễn ra, nhiều buổi và đổi lịch, model bỏ trích dẫn/sai kiểu, URL private/DNS hỗn hợp/redirect, lịch chạm đầu mút/lịch thiếu, nguồn lỗi giữ cache, dữ liệu sửa làm kết quả cũ mất hiệu lực.
