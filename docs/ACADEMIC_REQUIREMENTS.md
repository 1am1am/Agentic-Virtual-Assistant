# Đối chiếu yêu cầu học thuật

Phạm vi sản phẩm hiện hành theo CampusQuest Frame 5 Agent v2 và các yêu cầu bảng tin/theo dõi của người dùng. Mã R1–R8 dưới đây là bản đồ bằng chứng triển khai cho học phần CSC10014; không tự khẳng định hội đồng đã xác nhận đạt yêu cầu.

| ID | Bằng chứng hiện có | Cần đánh giá tiếp |
|---|---|---|
| R1 Phạm vi bài toán | PROJECT_PLAN: tìm hoạt động, duyệt thông báo, so lịch | Kiểm chứng nhu cầu và tác vụ với sinh viên |
| R2 Tính toán tất định | Kiểm tra ngày giờ và giao khoảng nửa mở | Mở rộng tình huống thực tế |
| R3 Dữ liệu/truy xuất | Bảng tin có nguồn, ngày đăng, đoạn nội dung và link gốc | Độ phủ/độ mới; không phải tìm tài liệu học phần |
| R4 AI | Ollama local, Proposal và kiểm chứng căn cứ | Corpus có nhãn, độ đúng từng trường, tỷ lệ từ chối |
| R5 Điều phối | TEXT/URL → lấy nguồn → AI → kiểm chứng → người duyệt → so lịch | S2 browser chưa đầy đủ; kiểm thử các kiểu bài mới |
| R6 End-to-end | UI tiếng Việt nối API thật, bảng tin và localStorage | Khả dụng mobile và thử nghiệm sinh viên |
| R7 Bảo vệ | Loopback, bounds, URL guard, trích dẫn, không tự đăng ký | Rà soát bảo mật trước đa người dùng |
| R8 Đánh giá | Unit/integration, UI tests, hồi quy quy tắc, smoke model | Chưa hoàn tất 14 bài/71 tình huống trên Miro hoặc nghiên cứu người dùng |

Không có module tra cứu tài liệu học phần trong sản phẩm. R3 được phục vụ bởi dữ liệu hoạt động có nguồn. Không lấy test mock hoặc 16 ca quy tắc làm bằng chứng độ chính xác thực tế của model.

Nhóm vẫn cần báo cáo do nhóm biên soạn, demo, dữ liệu đánh giá có nhãn, phân tích lỗi, log đóng góp thật và công bố phần hỗ trợ AI. Không tạo lịch sử làm việc hay đánh giá người dùng giả. Phần tính điểm dự kiến thuộc thành phần khác trong thiết kế, chưa tích hợp vào PoC này.
