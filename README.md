# CampusQuest

**Your Campus · Your Journey** — PoC giúp sinh viên HCMUS tìm hoạt động, theo dõi bài đăng, đọc thông tin bằng AI và đối chiếu lịch bận. Giao diện tiếng Việt, màu pastel, chữ viết tay Mali có dấu tiếng Việt; dữ liệu ngày giờ dùng font rõ ràng.

## Phạm vi sản phẩm

- **Khám phá:** bảng tin từ Phòng CTSV, Đoàn – Hội, lịch sự kiện HCMUS và bài cộng đồng. Tìm theo từ khóa, lọc nguồn, seminar/workshop, trắc nghiệm và khảo sát, hoặc bài có nhắc ĐRL.
- **Thêm thông báo:** nhập tiêu đề, nội dung và tùy chọn thời gian hoặc link bài gốc. Bấm **Đăng thông báo** để mọi người dùng cùng máy chủ thấy bài ở nguồn **Cộng đồng**. Bạn có thể mở bài để đọc và so lịch sau khi đăng.
- **Đang theo dõi:** lưu bài bằng nút tim trên trình duyệt hiện tại. Theo dõi không có nghĩa đã đăng ký tham gia.
- **Đọc thông báo:** một ô nhận toàn văn, link một bài đăng hoặc cả hai. Link đăng ký trong nội dung được giữ làm dữ liệu, không tự mở để đăng ký.
- **Duyệt và so lịch:** AI đề xuất bản nháp, máy kiểm chứng căn cứ, sinh viên sửa/xác nhận rồi so với các khoảng bận đã nhập.
- **Tham gia & đồng bộ lịch:** sau khi duyệt, bấm **Tham gia & thêm vào lịch**. Hoạt động tự vào Lịch bận (khoảng bận có nhãn “tự đồng bộ”), được so với các lịch bận khác, xuất hiện ở mục **Đang theo dõi** với trạng thái tự cập nhật theo giờ (Sắp diễn ra → Đang diễn ra → Chờ bạn xác nhận → Đã tham gia/Không tham gia). Đổi giờ rồi bấm lại sẽ cập nhật đúng khoảng bận đó; bỏ tham gia sẽ gỡ khoảng bận. Nút **Xuất lịch tham gia (.ics)** tạo tệp iCalendar có nhắc trước 1 giờ để nhập vào Google Calendar, Apple Calendar hoặc Outlook.
- **Điểm rèn luyện dự kiến:** nhập điểm hiện tại của 5 mục, chọn tiêu chí cho từng hoạt động; CampusQuest tính điểm thực nhận theo trần mục, trần tổng 100, tiêu chí một lần/học kỳ, thành tích chỉ tính mức cao nhất, điểm trừ và hạ bậc xếp loại khi bị kỷ luật. Mỗi hoạt động có nhãn **Cộng đủ / Tràn trần / Chưa đủ căn cứ** (mở rộng: **Trừ điểm**), lý do và gợi ý mục còn trống.
- **Nguồn tin:** lối tắt tới website và fanpage chính thống. Nếu link bị giới hạn, bạn có thể dán toàn văn bài đăng.

Phạm vi không bao gồm tìm tài liệu học phần, tự đăng ký hay tự cấp điểm. ĐRL dự kiến là ước tính để lên kế hoạch, không thay kết quả xét chính thức của Khoa/Trường. Nhãn “Nguồn có nhắc ĐRL” chỉ phản ánh câu chữ của bài gốc, không xác nhận quyền được cộng điểm.

### Khi AI chưa đọc được thông báo

- Bài từ lịch sự kiện HCMUS có khối **“Dữ liệu lịch sự kiện do nguồn công bố”** được đọc trực tiếp (không gọi AI) vì giờ bắt đầu/kết thúc là dữ liệu máy do nguồn công bố.
- Khi AI lỗi tạm thời (hết lượt, quá thời gian, sai cấu trúc), bài có dòng ghi nhãn rõ như `Bắt đầu: … / Kết thúc: …` hoặc `Thời gian: 08:30–11:00 ngày 20/11/2026` vẫn tạo được bản nháp. Bản nháp này đi qua cùng bộ kiểm chứng trích dẫn như đầu ra AI và không được lưu cache.
- Nếu vẫn chưa đọc được, giao diện nêu lý do cụ thể và cho **Tự nhập thông tin hoạt động**, rồi duyệt, so lịch, tham gia như bình thường.
- Hai lượt đọc cùng lúc không còn báo lỗi ngay: lượt sau chờ tối đa 30 giây.

## Chạy trên máy

Cần Python 3.10+. Nếu chưa có mã nguồn, tải về rồi mở terminal tại thư mục dự án.

```bash
git clone https://github.com/1am1am/Agentic-Virtual-Assistant.git
cd Agentic-Virtual-Assistant
```

### Đặt API key Gemini

1. Tạo API key trong [Google AI Studio](https://aistudio.google.com/apikey).
2. Nếu dự án chưa có `.env`, tạo từ file mẫu. Chạy một lần:

```bash
cp -n .env.example .env
chmod 600 .env
```

3. Mở `.env` và điền giá trị sau dấu `=` ở dòng `GEMINI_API_KEY=`. Git bỏ qua `.env`; file `.env.example` được commit với key để trống.

### Khởi động và dừng

```bash
python3 scripts/run_local.py
```

Mở [CampusQuest](http://127.0.0.1:8765/). Giữ terminal đang chạy. Để dừng, nhấn **Ctrl+C** trong terminal đó. Sau khi đổi API key, dừng rồi chạy lại lệnh trên.

Gemini mặc định dùng `gemini-3.5-flash-lite`. Để dùng Ollama, đặt `CAMPUSQUEST_AI_PROVIDER=ollama` trong `.env`. Launcher có thể khởi động Ollama nếu đã cài và mặc định dùng model `qwen3:4b-instruct`.

Khi Gemini trả 429 hoặc 503, `GEMINI_FALLBACK=antigravity` cho phép một lần thử dự phòng trong thời gian chờ. Mỗi tuyến có thời gian nghỉ sau lỗi hạn mức. Nếu cả hai tuyến không khả dụng, bảng tin và lịch bận vẫn dùng được. Bản nháp TEXT có tên và khoảng giờ đã kiểm tra được tái sử dụng trong bộ nhớ tối đa một giờ khi nội dung và link nguồn giống hệt. Đặt `GEMINI_FALLBACK=off` để tắt Antigravity.

### Máy đã cài dịch vụ systemd

Dùng các lệnh này trên Linux nếu máy đã có `campusquest.service`:

```bash
systemctl --user start campusquest
systemctl --user status campusquest
systemctl --user restart campusquest
systemctl --user stop campusquest
```

Sau khi đổi `.env`, dùng lệnh `restart`. Chạy một trong hai cách trên cổng 8765 để tránh trùng cổng.

## Chạy demo online trên Render

1. Tạo Blueprint từ repo GitHub và chọn gói Free trong `render.yaml`.
2. Nhập `GEMINI_API_KEY` vào mục Environment của Render. Giữ key ngoài Git và giao diện.
3. Mở địa chỉ Render cấp, dùng tên `campusquest` và `CAMPUSQUEST_DEMO_CODE` do Render sinh. Chia sẻ mã với nhóm dùng thử.
4. Bấm **Cập nhật tin** để lấy bài khi cache chưa có.

Backend chạy với một worker. `CAMPUSQUEST_DAILY_LIMIT` giới hạn yêu cầu nhập trong từng phiên tiến trình. Khi dịch vụ khởi động lại, bộ đếm và cache có thể mất. Quota phía Google vẫn áp dụng. Gói Free ngủ sau 15 phút không hoạt động và lần mở tiếp theo có thể mất khoảng một phút. [Giới hạn Render Free](https://render.com/docs/free)

## Dữ liệu và giới hạn

Bấm **Cập nhật tin** để làm mới nguồn trường. Cache nguồn nằm ở `data/activities.local.json`. Bài cộng đồng lưu trong `data/community.local.sqlite3` và bảng tin lấy 100 bài cộng đồng mới nhất. Có thể đặt `CAMPUSQUEST_COMMUNITY_DB` tới file SQLite trên ổ lưu bền vững khi triển khai. Hệ thống giữ bài qua lần dừng và chạy lại khi file SQLite còn trên đĩa. Cả cache và SQLite cục bộ đều được Git bỏ qua.

Render Free xóa dữ liệu trên đĩa cục bộ khi khởi động lại, ngủ hoặc triển khai lại. [Lưu trữ trên Render Free](https://render.com/docs/free#local-files-lost-on-redeploy)

Bộ đọc HTTP xử lý bài tĩnh, API CTSV, dữ liệu lịch sự kiện chính thức trên trang HCMUS và bài Facebook công khai có toàn văn trong trang. Nếu chưa lấy được toàn văn trực tiếp, Antigravity URL Context có thể thử đọc một bài công khai. CampusQuest kiểm tra đúng URL và trạng thái đọc của Google, sau đó đặt bản chép phần nhìn thấy được vào ô nhập để người dùng đối chiếu và bổ sung từ bài gốc. Khi người dùng tiếp tục, phần đã duyệt được xử lý theo luồng TEXT. Nếu bài cần đăng nhập hoặc chỉ có ảnh/video, app đưa người dùng về bài gốc để sao chép nội dung và giữ link nguồn. URL được gửi tới Google khi dùng tuyến Antigravity. Đặt `GEMINI_URL_READER=off` để tắt.

Trắc nghiệm, khảo sát và bài thu hoạch có thể hiển thị hạn làm, số câu và thời lượng nếu bài công bố. Bài tự chọn giờ làm dùng thời hạn riêng. Nút so lịch dành cho hoạt động có giờ cố định, so với các khoảng bận đã nhập. Danh sách lịch trống cho kết quả chưa đủ dữ liệu.

Lịch bận, lựa chọn xử lý trùng lịch và bài theo dõi lưu trong localStorage. Nội dung thông báo gửi tới Google khi dùng Gemini. Antigravity yêu cầu Google lưu tác vụ. Google có thể dùng nội dung gói miễn phí để cải thiện dịch vụ. Lịch bận chỉ dùng để so lịch tại backend và không gửi tới nhà cung cấp AI. [Điều khoản Gemini API](https://ai.google.dev/gemini-api/terms) Dùng mục hướng dẫn để xóa dữ liệu đã lưu trên máy dùng chung. So lịch chưa tính di chuyển.

## Hợp đồng PoC

Thiết kế hiện hành: **Frame 5, Agent v2** trên [Miro NhomCT](https://miro.com/app/board/uXjVEUedzig=/). Bảng tin và theo dõi là phần mở rộng người dùng yêu cầu, tách khỏi hợp đồng nhập một bài.

`parse_activity(source_text, source_url=None)` trả Activity đúng 11 trường: `activity_id`, `title`, `location`, `start_time`, `end_time`, `source_text`, `source_url`, `review_status`, `data_flags`, `criterion_id`, `points_value`. Ngày giờ chính xác đến phút, giờ Việt Nam. Thông tin thiếu hoặc căn cứ không kiểm chứng được giữ null và gắn cờ. Nhiều buổi cần sinh viên chọn; không gộp min/max thành một buổi.

`import_activity` trả wrapper `READY | INPUT_ERROR | FETCH_FAILED | EXTRACTION_FAILED`. Agent chỉ đề xuất; bộ kiểm chứng kiểm tra JSON, trích dẫn nguyên văn, thành phần ngày giờ và số điểm được ghi rõ. Tối đa một lần sửa cấu trúc đầu ra; không tự thay bằng quy tắc khi AI lỗi. Kiểm chứng nguyên văn chưa chứng minh hiểu đúng ngữ nghĩa, nên luôn cần duyệt.

## Kiểm tra

```bash
python3 scripts/verify.py
```

Chạy Python unit/integration tests (gồm 16 ca T01–T16 của tài liệu thuật toán ĐRL trong `tests/test_drl_algo.py` và các ca đọc lịch có nhãn trong `tests/test_structured_reader.py`), Node UI tests (gồm `tests/tracker.test.mjs`) và 16 ca quy tắc cũ. Node cần có trên PATH; script cũng nhận Node đi kèm Codex tại đường dẫn đã cấu hình. Các bài kiểm tra mock không đo chất lượng model. 14 bài nguồn và 71 tình huống trên Miro là thiết kế mong đợi, chưa phải bộ benchmark đã được chứng minh hoàn tất.

Chi tiết: [kiến trúc](docs/ARCHITECTURE.md), [phạm vi PoC](docs/PROJECT_PLAN.md), [rủi ro](docs/RISKS.md), [kiểm tra thực tế](docs/LOCAL_VERIFICATION.md), [đối chiếu học thuật](docs/ACADEMIC_REQUIREMENTS.md).

## Mã nguồn

- `activities.py`, `web/feed.js`: lấy bảng tin, lọc và theo dõi.
- `source_reader.py`: đọc một bài công khai với chặn truy cập mạng nội bộ.
- `agent_v2.py`: đề xuất AI → kiểm chứng → Activity.
- `campus_schedule.py`: hợp đồng so lịch chính xác đến phút và cổng xác nhận.
- `structured_reader.py`: đọc dòng lịch có nhãn thành Proposal có trích dẫn, dùng khi bài có dữ liệu lịch do nguồn công bố hoặc khi AI lỗi.
- `drl_algo.py`: thuật toán ĐRL thực nhận (bộ quy chế 24–25 theo QĐ 1028 và bộ điểm mới dự kiến), `apply_result`, `plan` tính lũy kế; API `GET /api/drl/rules`, `POST /api/drl/estimate`, `POST /api/drl/plan`.
- `web/tracker.js`: hoạt động tham gia, đồng bộ Lịch bận, theo dõi trạng thái, xuất `.ics` và màn ĐRL dự kiến.
- `server.py`, `web/`: HTTP loopback và giao diện.
- `assistant_core.py`, `orchestration.py`, `/api/extract`, `/api/check`: tương thích thử nghiệm quy tắc cũ; giao diện hiện tại dùng `/api/import` và `/api/review-check`.

CampusQuest là PoC sinh viên, chưa phải dịch vụ chính thức của HCMUS hoặc sản phẩm sẵn sàng triển khai công khai.
