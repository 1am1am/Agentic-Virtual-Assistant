# CampusQuest

**Your Campus · Your Journey** — PoC giúp sinh viên HCMUS tìm hoạt động, theo dõi bài đăng, đọc thông tin bằng AI cục bộ và đối chiếu lịch bận. Giao diện tiếng Việt, màu pastel, chữ viết tay Mali có dấu tiếng Việt; dữ liệu ngày giờ dùng font rõ ràng.

## Phạm vi sản phẩm

- **Khám phá:** bảng tin dạng bài đăng từ website Phòng CTSV, Đoàn – Hội và lịch sự kiện HCMUS. Tìm theo từ khóa, lọc nguồn, seminar/workshop hoặc bài có nhắc ĐRL.
- **Đang theo dõi:** lưu bài bằng nút tim trên trình duyệt hiện tại. Theo dõi không có nghĩa đã đăng ký tham gia.
- **Đọc thông báo:** một ô nhận toàn văn, link một bài đăng hoặc cả hai. Link đăng ký trong nội dung được giữ làm dữ liệu, không tự mở để đăng ký.
- **Duyệt và so lịch:** AI đề xuất bản nháp, máy kiểm chứng căn cứ, sinh viên sửa/xác nhận rồi so với các khoảng bận đã nhập.
- **Nguồn tin:** lối tắt tới website và fanpage chính thống. Phiên bản này chưa đọc caption Facebook tự động; cần dán toàn văn bài đăng.

Phạm vi không bao gồm tìm tài liệu học phần, tự đăng ký, tự cấp điểm hay dự đoán điểm rèn luyện. Nhãn “Nguồn có nhắc ĐRL” chỉ phản ánh câu chữ của bài gốc, không xác nhận quyền được cộng điểm.

## Chạy trên máy

Cần Python 3.10+, Ollama và model đã tải. Không cần thư viện Python bên ngoài.

```bash
cd /home/dblam/Projects/Agentic-Virtual-Assistant
python3 scripts/run_local.py
```

Mở **http://127.0.0.1:8765/**. Launcher tìm Ollama trong PATH hoặc `~/.local/opt/ollama/bin/ollama`, chỉ khởi động tiến trình khi chưa có dịch vụ, và dừng tiến trình do nó tạo khi Ctrl+C. Mặc định `qwen3:4b-instruct`; model chưa có thì tải:

```bash
/home/dblam/.local/opt/ollama/bin/ollama pull qwen3:4b-instruct
python3 scripts/run_local.py --model qwen3:4b-instruct
```

Nếu đã có Ollama, có thể dùng `python3 server.py --port 8765`. Cấu hình tương thích `NHIP_MODEL` và `NHIP_OLLAMA_URL` được giữ trong backend; xem `ai_provider.py` để biết tên biến chính xác. Luồng mới không tạo bản nháp thay thế khi AI lỗi.

Trên máy đã thiết lập phiên dịch vụ người dùng `campusquest.service`:

```bash
systemctl --user status campusquest
systemctl --user restart campusquest
systemctl --user stop campusquest
```

Đây là dịch vụ phiên hiện tại, chưa thiết lập tự khởi động khi đăng nhập. Không chạy thêm launcher khi cổng 8765 đã được dịch vụ chiếm.

## Dữ liệu và giới hạn

Bảng tin làm mới bằng nút “Cập nhật”; chưa có đồng bộ nền hay thông báo đẩy. Lưu cache công khai tại `data/activities.local.json`, không đưa lên Git. Ngày đăng bài khác ngày diễn ra; bài cũ vẫn có thể xuất hiện. Khi một nguồn lỗi, giữ bản cache và hiện trạng thái cũ.

Đọc URL hiện dùng bộ đọc HTTP cho nội dung bài tĩnh và adapter API CTSV. Nó chưa thay thế browser agent có khả năng mở “Xem thêm” theo toàn bộ Frame 5. Trang cần đăng nhập, JavaScript, CAPTCHA, caption Facebook hoặc nội dung chỉ trong ảnh/video sẽ yêu cầu dán toàn văn. Không vượt qua hạn chế truy cập, không tự đi theo link liên quan.

Lịch bận, lựa chọn xử lý trùng lịch và bài theo dõi lưu trong localStorage. Nội dung gửi tới Ollama trên máy; lịch bận không gửi tới nguồn tin. Dùng mục hướng dẫn để xóa dữ liệu đã lưu trên máy dùng chung. So lịch chưa tính di chuyển.

## Hợp đồng PoC

Thiết kế hiện hành: **Frame 5, Agent v2** trên [Miro NhomCT](https://miro.com/app/board/uXjVEUedzig=/). Bảng tin và theo dõi là phần mở rộng người dùng yêu cầu, tách khỏi hợp đồng nhập một bài.

`parse_activity(source_text, source_url=None)` trả Activity đúng 11 trường: `activity_id`, `title`, `location`, `start_time`, `end_time`, `source_text`, `source_url`, `review_status`, `data_flags`, `criterion_id`, `points_value`. Ngày giờ chính xác đến phút, giờ Việt Nam. Thông tin thiếu hoặc căn cứ không kiểm chứng được giữ null và gắn cờ. Nhiều buổi cần sinh viên chọn; không gộp min/max thành một buổi.

`import_activity` trả wrapper `READY | INPUT_ERROR | FETCH_FAILED | EXTRACTION_FAILED`. Agent chỉ đề xuất; bộ kiểm chứng kiểm tra JSON, trích dẫn nguyên văn, thành phần ngày giờ và số điểm được ghi rõ. Tối đa một lần sửa cấu trúc đầu ra; không tự thay bằng quy tắc khi AI lỗi. Kiểm chứng nguyên văn chưa chứng minh hiểu đúng ngữ nghĩa, nên luôn cần duyệt.

## Kiểm tra

```bash
python3 scripts/verify.py
```

Chạy Python unit/integration tests, Node UI tests và 16 ca quy tắc cũ. Node cần có trên PATH; script cũng nhận Node đi kèm Codex tại đường dẫn đã cấu hình. Các bài kiểm tra mock không đo chất lượng model. 14 bài nguồn và 71 tình huống trên Miro là thiết kế mong đợi, chưa phải bộ benchmark đã được chứng minh hoàn tất.

Chi tiết: [kiến trúc](docs/ARCHITECTURE.md), [phạm vi PoC](docs/PROJECT_PLAN.md), [rủi ro](docs/RISKS.md), [kiểm tra thực tế](docs/LOCAL_VERIFICATION.md), [đối chiếu học thuật](docs/ACADEMIC_REQUIREMENTS.md).

## Mã nguồn

- `activities.py`, `web/feed.js`: lấy bảng tin, lọc và theo dõi.
- `source_reader.py`: đọc một bài công khai với chặn truy cập mạng nội bộ.
- `agent_v2.py`: đề xuất AI → kiểm chứng → Activity.
- `campus_schedule.py`: hợp đồng so lịch chính xác đến phút và cổng xác nhận.
- `server.py`, `web/`: HTTP loopback và giao diện.
- `assistant_core.py`, `orchestration.py`, `/api/extract`, `/api/check`: tương thích thử nghiệm quy tắc cũ; giao diện hiện tại dùng `/api/import` và `/api/review-check`.

CampusQuest là PoC sinh viên, chưa phải dịch vụ chính thức của HCMUS hoặc sản phẩm sẵn sàng triển khai công khai.
