# Nhịp học · Trợ lý hoạt động HCMUS–VNUHCM

> **Dự án:** CSC10014 — Tư duy Tính toán (Computational Thinking 2026)  
> **Khoa Công nghệ Thông tin — Trường Đại học Khoa học Tự nhiên, ĐHQG-HCM**  
> **Tác giả:** Sinh viên HCMUS–VNUHCM

---

## Giới thiệu (Overview)

**Nhịp học** là hệ thống trợ lý ảo cá nhân (Student PoC) giúp sinh viên HCMUS–VNUHCM trích xuất thông tin từ các bài đăng hoạt động, sự kiện ngoại khóa (thời gian, địa điểm, tiêu đề), đối chiếu với lịch bận cá nhân để phát hiện trùng lịch, và tra cứu tài liệu bài giảng môn học có dẫn xuất số trang cụ thể.

Hệ thống tuân thủ nghiêm ngặt 8 yêu cầu học thuật (**R1–R8**) của đề tài: kết hợp xử lý AI cục bộ (Ollama), phân tích quy tắc tất định bảo vệ thời gian, minh bạch căn cứ trích xuất, và giao diện web thân thiện chuẩn nhận diện xanh HCMUS.

---

## Điểm nổi bật & Kiến trúc (Key Features)

1. **Giao diện Web thân thiện (HCMUS Blue Theme):**
   - Thiết kế bằng HTML/CSS/JS thuần, chuẩn màu xanh truyền thống của trường (`#005aab`, `#003b73`).
   - Quy trình rõ ràng 3 bước: Nhập thông báo $\to$ Đối chiếu & Duyệt $\to$ Kiểm tra trùng lịch.
   - Tương thích tốt trên máy tính và điện thoại di động, hỗ trợ tiếp cận (ARIA, phím tắt).

2. **Pipeline xử lý kép (Hybrid AI + Deterministic Rules):**
   - **Thời gian & lịch:** Xử lý bằng thuật toán khoảng tất định (half-open interval), chuyển đổi múi giờ chuẩn Việt Nam (UTC+07:00), không để AI đoán bừa thời gian.
   - **Tiêu đề & địa điểm:** Trích xuất ngữ nghĩa bằng mô hình ngôn ngữ cục bộ (Ollama Qwen2.5) với cơ chế kiểm tra chứng cứ nghiêm ngặt (chuỗi trích xuất bắt buộc phải xuất hiện nguyên văn trong văn bản gốc).
   - **Dự phòng thông minh:** Tự động chuyển sang bộ quy tắc nếu Ollama không hoạt động hoặc quá tải.

3. **Tra cứu kiến thức môn học (Knowledge Retrieval with Provenance):**
   - Tìm kiếm từ vựng trên các đoạn trích từ slide môn Tư duy Tính toán.
   - Trả về chính xác tên file và số trang nguồn làm chứng cứ, không tự sinh câu trả lời giả.

4. **Bảo mật & Quyền riêng tư:**
   - Hoạt động 100% trên loopback (`127.0.0.1`), không gửi dữ liệu sinh viên ra đám mây.
   - Lịch bận lưu cục bộ trên trình duyệt (`localStorage`), có nút xoá dữ liệu nhanh chóng.

---

## Cài đặt & Chạy hệ thống (Quick Start)

### 1. Yêu cầu môi trường
- Python 3.10+ (chỉ sử dụng thư viện chuẩn `stdlib`, không cần `pip install`).
- Node.js (để chạy bộ kiểm thử giao diện).
- *(Tùy chọn)* Ollama với mô hình `qwen2.5:1.5b` nếu muốn trải nghiệm trích xuất AI cục bộ.

### 2. Khởi động máy chủ
```bash
python3 server.py --port 8765
```
Truy cập giao diện tại: **http://127.0.0.1:8765**

### 3. (Tùy chọn) Chạy AI với Ollama
```bash
ollama run qwen2.5:1.5b
```
Máy chủ sẽ tự động nhận diện và sử dụng Ollama tại cổng `11434`. Nếu không có Ollama, hệ thống hoạt động hoàn hảo bằng bộ quy tắc tất định.

---

## Kiểm thử & Đánh giá (Testing & Verification)

Hệ thống có đầy đủ các bộ kiểm thử tự động đạt 100% tỷ lệ pass:

1. **Bộ kiểm thử đơn vị Python (40 tests):**
   ```bash
   python3 -m unittest discover -s tests -v
   ```
   Kiểm tra trích xuất quy tắc, thuật toán kiểm tra lịch, suy luận AI cục bộ, xác minh chứng cứ, và bảo mật máy chủ HTTP.

2. **Bộ kiểm thử giao diện Client (24 tests):**
   ```bash
   node --test tests/ui.test.mjs
   ```
   Kiểm tra logic giao diện, chuyển đổi thời gian UTC+07, phòng vệ lưu trữ, và tương tác người dùng.

3. **Benchmark đánh giá hồi quy (16 cases):**
   ```bash
   python3 scripts/evaluate.py
   ```

---

## Cấu trúc thư mục (Project Structure)

```
Agentic-Virtual-Assistant/
├── web/
│   ├── index.html       # Giao diện chính màu xanh HCMUS, chuẩn ngữ nghĩa & trợ năng
│   ├── styles.css       # Định kiểu responsive, tone xanh #005aab
│   └── app.js           # Xử lý giao diện, lưu trữ cục bộ, gọi API
├── assistant_core.py    # Lõi trích xuất quy tắc và giải thuật kiểm tra trùng lịch
├── ai_provider.py       # Tích hợp Ollama cục bộ với xác minh bằng chứng nguyên văn
├── orchestration.py     # Điều phối luồng Validate -> Rules -> AI -> Evidence -> Review
├── knowledge.py         # Tra cứu bài giảng lưu trữ cục bộ kèm số trang
├── server.py            # Máy chủ HTTP chuẩn stdlib bảo mật cho localhost
├── docs/
│   ├── PROJECT_PLAN.md          # Kế hoạch và phạm vi dự án
│   ├── ACADEMIC_REQUIREMENTS.md # Bản đối chiếu 8 tiêu chí R1-R8
│   ├── ARCHITECTURE.md          # Sơ đồ và thuyết minh kiến trúc kỹ thuật
│   └── RISKS.md                 # Danh mục quản trị rủi ro & Red-team cases
├── scripts/
│   ├── build_knowledge.py       # Trích xuất chỉ mục bài giảng
│   └── evaluate.py              # Đánh giá hồi quy 16 kịch bản thực tế
└── tests/
    ├── test_core.py
    ├── test_ai.py
    ├── test_server.py
    ├── test_knowledge.py
    ├── test_benchmark.py
    └── ui.test.mjs
```

---

## Bản quyền & Tuyên bố miễn trừ

Đây là đồ án nghiên cứu thử nghiệm phục vụ học tập tại HCMUS-VNUHCM. Dự án không phải là ứng dụng chính thức của nhà trường và không thay thế cho các kênh thông báo chính thức.
