# CampusQuest — kiến trúc

## Các luồng độc lập

- **Khám phá:** ba endpoint cố định → `activities.py` → chuẩn hóa bài gốc/cache → `/api/activities` → `feed.js`. Không chạy model khi cập nhật bảng tin. Ngày đăng và ngày sự kiện được giữ riêng. Nhãn ĐRL chỉ xuất hiện khi bài chứa cụm từ tương ứng.
- **Nhập:** composer nhận TEXT/URL → `/api/import` → `source_reader.py` khi cần → `agent_v2.py` → Gemini hoặc Ollama → kiểm chứng → wrapper kết quả.
- **So lịch:** bản nháp được người dùng sửa/xác nhận + khoảng bận + xác nhận phạm vi → `/api/review-check` → `campus_schedule.py` → kết quả và khoảng giao.
- **Tham gia:** nút Tham gia & thêm vào lịch → sự kiện `campusquest:participate` → `tracker.js` lưu bản ghi (localStorage `campusquest.participations.v1`) → `campusquest:busy-sync` → `app.js` thêm/sửa/gỡ khoảng bận có `participation_id` → tự gọi `/api/review-check` với các khoảng bận còn lại (không so hoạt động với chính nó). Trạng thái tính lại mỗi phút theo `[start, end)`.
- **ĐRL dự kiến:** hồ sơ 5 mục (localStorage `campusquest.drl.v1`) + hoạt động đang tham gia/đã tham gia → `/api/drl/plan` → `drl_algo.py` tính lần lượt theo ngày, mỗi hoạt động thấy hồ sơ sau hoạt động trước. `planning=true` bỏ qua minh chứng nhưng liệt kê thông tin minh chứng cần nộp.
- **Đọc dự phòng:** `structured_reader.py` tạo Proposal từ dòng có nhãn (Bắt đầu/Kết thúc, Thời gian một ngày hai mốc giờ, Địa điểm, điểm ĐRL ghi rõ). Proposal đi qua `activity_from_proposal` như đầu ra AI. Dùng trước AI cho khối dữ liệu lịch do nguồn công bố; dùng sau AI khi `ExtractionError`. Wrapper `/api/import` có thêm `reader`: `ai | structured | structured_fallback | empty`.

`workspace.js` điều hướng hash, trạng thái bước và định dạng ngày Việt Nam. `app.js` quản lý yêu cầu, bản nháp và xác nhận; `feed.js` quản lý bài/theo dõi. Bản nháp không tự trở thành lịch tham gia. Sửa dữ liệu làm kết quả và xác nhận cũ mất hiệu lực.

## Hợp đồng Activity và Agent

Activity gồm đúng 11 trường theo Frame 5: id băm `DRAFT-` + SHA256(source_text + NUL + source_url hoặc chuỗi rỗng); title/location/start_time/end_time nullable; source_text nguyên vẹn; source_url nullable; review_status DRAFT; data_flags; criterion_id nullable 1..5; points_value nullable số nguyên không âm. Timestamp dạng `yyyy-MM-ddTHH:mm`, giờ Việt Nam. Metadata lấy nguồn/audit nằm ngoài Activity.

Proposal gồm năm danh sách: title_candidates, sessions, explicit_numbers, revisions, issues. Schema giới hạn kiểu/trường/enum; máy tìm vị trí quote và occurrence trong nguồn, xác minh thành phần thời gian/số, không tin offset do model đề xuất. Tối đa 200 candidates, JSON 64 KiB. Nhiều buổi, thời gian cửa sổ và sửa/hủy lịch yêu cầu xét lại, không tự lấy ngày đầu/cuối. Thời lượng rõ ràng có thể suy ra giờ kết thúc nhưng mâu thuẫn với giờ kết thúc phải gắn cờ.

Chế độ Gemini dùng Flash-Lite và JSON Schema. Khi model trả 429 hoặc 503, cấu hình Antigravity cho phép một lần thử trong thời gian còn lại của lượt gọi. Mỗi tuyến có thời gian nghỉ sau lỗi hạn mức. Antigravity dùng môi trường tắt truy cập mạng và giới hạn token. Đầu ra cả hai tuyến qua cùng bộ kiểm chứng. Đối chiếu NFC giữ nguyên `source_text` và ánh xạ vị trí trích dẫn về bài gốc.

Chế độ Ollama dùng qwen3:4b-instruct, think=false, context 16.384. Mỗi lần gọi model có tối đa 45 giây. Model chính có thể sửa lỗi cấu trúc một lần. `import_cache.py` lưu bản nháp TEXT có khoảng giờ đã kiểm tra trong RAM, giới hạn một giờ, 32 mục và 4 MiB.


## Đọc nguồn

Bộ đọc HTTP dùng adapter bài CTSV, dữ liệu Event công khai trên trang lịch HCMUS và nội dung article tĩnh. Với bài Facebook, bộ đọc so khớp permalink và ID bài rồi lấy caption đầy đủ từ dữ liệu có cấu trúc trên trang công khai. Chuyển hướng của Facebook giới hạn trong các host Facebook được hỗ trợ. Bộ đọc giới hạn 12 thao tác mạng, 60 giây và 2 MiB. Mỗi redirect được kiểm tra URL và DNS. Kết nối dùng IP công khai đã kiểm tra và giữ hostname TLS. Khi không xác minh được đúng bài và toàn văn, bộ đọc trả FETCH_FAILED.

Nếu HTTP chưa đọc được bài, `antigravity_reader.py` có thể gọi URL Context cho một link công khai trong tối đa 50 giây, nằm trong ngân sách đọc nguồn 60 giây. Bộ đọc kiểm tra tool call và kết quả truy xuất cùng trỏ đúng URL. Google trả bản chép qua model, nên `/api/import` đính `source_preview` vào `FETCH_FAILED` và giữ `activity=null`. Giao diện đặt văn bản vào ô nhập, giữ link gốc và chờ người dùng đối chiếu rồi gửi TEXT. Hai tuyến Antigravity chia sẻ thời gian nghỉ sau lỗi quota. Preview theo URL lưu trong RAM tối đa 5 phút. Bài bị chặn hoặc thiếu nội dung yêu cầu dán toàn văn.

`participation.py` nhận diện trắc nghiệm, khảo sát và bài thu hoạch từ câu chữ của nguồn. `/api/activities` và `/api/import` có metadata `participation` riêng với loại bài, tự chọn giờ làm, hạn nguồn ghi, số câu và thời lượng. `Activity` giữ đúng 11 trường. Bài tự chọn giờ làm có `start_time` và `end_time` bằng null. Bài có giờ thi cố định vẫn theo luồng so lịch.

## So lịch

So khoảng `[start,end)`: `max(start1,start2) < min(end1,end2)` là trùng. Chạm đầu mút là không giao. Một cặp trả ConflictResult theo Frame 5 với CONFLICT/NO_CONFLICT/UNCERTAIN, khoảng giao chính xác đến phút, user_decision DECIDE_LATER và checked_at giờ Việt Nam. Giao diện yêu cầu người dùng đối chiếu giờ hoạt động. Bấm so lịch áp dụng cho các khoảng bận đã nhập. Danh sách trống, lịch không hợp lệ hoặc thời gian còn cờ trả `insufficient` trên giao diện.

## Lưu trữ và API

| API | Chức năng |
|---|---|
| GET /api/activities | Đọc cache bảng tin |
| POST /api/activities/refresh | Làm mới ba nguồn; cooldown 60 giây, giữ cache khi lỗi |
| POST /api/import | Nhập TEXT/URL, trả wrapper READY/INPUT_ERROR/FETCH_FAILED/EXTRACTION_FAILED |
| POST /api/review-check | So lịch sau duyệt |
| GET /api/health | Tình trạng kết nối và dịch vụ đọc thông báo |
| GET /api/drl/rules?rule_set= | Bảng tiêu chí, trần mục, thuộc tính cần tra |
| POST /api/drl/estimate | Một Activity + StudentProfile → awarded, new_total, label, reason, suggestion, xếp loại |
| POST /api/drl/plan | Nhiều hoạt động tính lũy kế → tổng và xếp loại dự kiến |

API quy tắc `/api/extract`, `/api/check` được giữ cho tương thích kiểm thử cũ, giao diện không dùng. `/api/knowledge` đã bỏ.

Cache bài công khai trong `data/activities.local.json`; audit trong `artifacts/agent-v2-audit.jsonl` chỉ lưu metadata/băm, không toàn văn. Dữ liệu cá nhân và theo dõi trong localStorage. Tên biến môi trường/internal event có tiền tố cũ được giữ để tương thích, không là tên sản phẩm.

HTTP server chỉ bind loopback, kiểm tra Host/Origin, giới hạn body và timeout, chặn đường dẫn static ngoài allowlist. Văn bản nguồn hiển thị bằng textContent. Đây chưa là hạ tầng đa người dùng.

`hosted_app.py` là điểm vào riêng cho demo Render. Cổng WSGI kiểm tra hostname, Origin và mã demo trước khi chuyển yêu cầu vào HTTP server loopback. Bộ đếm lượt nhập nằm trong tiến trình và có thể đặt lại khi Render khởi động lại.
