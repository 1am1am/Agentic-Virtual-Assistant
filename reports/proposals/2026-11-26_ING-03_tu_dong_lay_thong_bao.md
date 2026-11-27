# Đề xuất: tự động lấy thông báo HCMUS mỗi 3 giờ (ING-03)

Người đề xuất: M3 (QA Lead). Ngày: 26/11/2026. Trạng thái: **đã làm phương án C, và tự đăng theo
phương án B của tài liệu `2026-11-26_tu_dong_dang_theo_muc_tu_tin.md` (nhóm chọn 27/11)**. Nhánh
`m3/ing03-source-links`, chờ M9 review.

> **Kết quả phương án C (26/11):** trang `/sources` liệt kê bài mới của FIT, HCMUS, Đoàn trường, FBB
> (ITEC tắt vì không cập nhật). Job đọc mỗi trang danh sách một lần mỗi 3 giờ và khi khởi động; không
> tải bài, không gọi Gemini, không thêm bảng (danh sách giữ trong bộ nhớ). Nút "Gửi thông báo này"
> gửi qua `POST /submit/url` của M9, nên chạy được khi router của M9 được nối. Khi thử với trang thật
> đã tìm ra và sửa lỗi lặp chuyển hướng của bộ tải trang với URL có dấu `/` cuối (WordPress).
Người cần duyệt: Tech Lead (thay đổi phạm vi), **M9** (chủ ING), M1 (scheduler, contract), M6
(catalog).

## 1. Đề xuất

Ứng dụng tự đọc các trang tin công khai của HCMUS **mỗi 3 giờ**, tìm thông báo mới và đưa vào luồng
thu nạp sẵn có, để sinh viên không phải tự dán từng thông báo.

## 2. Vì sao cần nhóm quyết

- Đây là yêu cầu **ING-03 "Scheduled monitoring of public source pages"**, đang là **P2**, theo quyết
  định **D-10** (spec v1.2, duyệt 13/11): "Not useful while the localhost app is often off". Spec ghi
  "P2 is not planned". Làm tính năng này là **đổi phạm vi**, cần Tech Lead đồng ý.
- Tính năng thuộc **M9** (thu nạp), không thuộc M3. M3 chỉ được sửa file trong vùng của mình
  (AGENTS.md §6), nên tài liệu này là đề xuất, không kèm code.
- Trước D13, mọi việc thêm phải cân với các Blocker đang mở (#2 router, #13 trang sau đăng ký).

## 3. Những gì đã có sẵn

| Thành phần | Ở đâu | Dùng lại thế nào |
|---|---|---|
| Tải trang an toàn: kiểm tra robots.txt, chặn SSRF, tối đa 3 chuyển hướng, User-Agent `CampusQuestBot/1.0` | `ingestion.service.fetch_url` (M9) | Tải trang danh sách và từng bài |
| Bóc nội dung chính, phát hiện ngày đăng, chặn trang cần đăng nhập | `ingestion/content.py` (M9) | Giữ nguyên |
| Gửi URL, lưu thông báo gốc, chạy pipeline, dùng lại kết quả khi nội dung trùng | `ingestion.service.submit_url` (M9) | Điểm vào cho bài mới |
| Scheduler trong ứng dụng (APScheduler, `max_instances=1`, `coalesce=True`) | `app/jobs.py` (M1, T1.4) | Thêm một job chạy mỗi 3 giờ |
| Giới hạn gọi LLM (`llm_max_calls_per_minute`) | `app/config.py` (M1, T1.6) | Giữ quota khi có nhiều bài mới |
| Danh sách nền tảng không hỗ trợ (Facebook, Zalo…) | `data/config/ingestion.yaml` (M9) | Nguồn tự động không bao giờ gồm các nền tảng này |
| Khảo sát nguồn HCMUS (robots.txt, cách bóc) | `docs/notes/sources.md` (M9, T9.4) | Danh sách nguồn ban đầu |

Nguồn của 57 thông báo golden: FIT (36), HCMUS (8), ITEC (5), FBB (3), Đoàn trường (2), Toán (1).

## 4. Thiết kế đề xuất

### 4.1. Nguồn và giới hạn

- Danh sách nguồn trong file cấu hình mới `data/config/sources.yaml`: URL trang danh sách, mẫu đường
  dẫn bài viết, bật hoặc tắt. **Chỉ** trang công khai `*.hcmus.edu.vn`.
- Mỗi lần chạy, mỗi nguồn đọc **1 trang danh sách**. Tối đa **10 bài mới** mỗi lần chạy cho cả hệ
  thống. Giữa hai lần tải cùng một host chờ **≥ 5 giây**.
- robots.txt chặn thì bỏ qua nguồn đó và ghi log. Không vượt đăng nhập, CAPTCHA hay giới hạn tốc độ
  (AGENTS.md §6, M09 "Hard rules").

### 4.2. Job mỗi 3 giờ

- Thêm `run_source_monitor` vào `app/jobs.py`: `interval`, `hours=3`, `max_instances=1`,
  `coalesce=True`, bọc bằng `_run_safely` giống `run_drl_sweep`.
- Ứng dụng chạy trên máy cá nhân nên thường bị tắt. Vì vậy khi khởi động, nếu lần chạy cuối đã quá 3
  giờ thì chạy bù **một lần** (dùng `run_startup_jobs`).
- Mỗi lần chạy: đọc trang danh sách → lấy link bài → bỏ link đã gặp (theo URL chuẩn hóa) → tải
  bài bằng `fetch_url` → tạo thông báo gốc → pipeline trích xuất như khi sinh viên dán URL.

### 4.3. Ai xác nhận: điểm khó nhất

Luật hiện tại: "uncertain fields are never published without the submitter's confirmation" (M09) và
"Never publish uncertain AI output silently" (AGENTS.md §4.4). Bài tự lấy **không có người gửi**.

| Phương án | Cách làm | Ưu | Nhược |
|---|---|---|---|
| **A. Hàng chờ "Thông báo mới tìm thấy"** (đề xuất) | Mọi bài tự lấy vào hàng chờ, không công khai. Sinh viên đăng nhập thấy danh sách; người bấm "Xác nhận và đăng" trở thành người gửi, đi qua màn hình xác nhận sẵn có | Giữ nguyên luật "người dùng là người duyệt" | Cần trang mới; bài không ai xác nhận thì không xuất hiện |
| B. Tự đăng bài chắc chắn | Bài không có trường chưa chắc thì đăng thẳng; bài có thì vào hàng chờ | Ít thao tác | Cần sửa luật về người gửi (`created_by` rỗng), khó giải thích khi bài sai |
| C. Chỉ gợi ý link | Trang "Nguồn mới" chỉ liệt kê link bài mới (không gọi Gemini); sinh viên bấm "Gửi" thì đi qua `/submit/url` như bình thường | **Không đổi contract**, không tốn Gemini cho bài không ai quan tâm, ít việc nhất | Sinh viên vẫn phải bấm từng bài |

M3 đề xuất: nếu nhóm muốn làm trước D13 thì làm **C** (ít rủi ro). Làm **A** sau demo.

### 4.4. Thay đổi contract và database (phương án A và B)

- Trường mới cho thông báo gốc: nguồn `crawler` (enum, thêm vào) và `created_by` cho phép rỗng
  với bài tự lấy. Đây là **thay đổi contract** (docs/03 §10): cần issue "Contract change", M1 duyệt,
  tăng phiên bản contract.
- Bảng mới của M9 (migration mới, Tech Lead review): `source_monitor_runs` (nguồn, thời điểm chạy,
  số bài mới, lỗi) và `source_seen_urls` (URL chuẩn hóa, lần đầu thấy).
- Phương án C chỉ cần bảng `source_seen_urls` và một trang mới; không đổi DTO hay sự kiện.

### 4.5. Chi phí Gemini

- Mỗi bài mới tốn 1 lệnh trích xuất, cộng lệnh tagger ĐRL nếu là hoạt động.
- Với trần 10 bài mỗi lần chạy, tối đa **80 bài/ngày** (8 lần). Thực tế ít hơn nhiều, vì các trang
  tin chỉ đăng vài bài mỗi ngày.
- Bài trùng nội dung dùng lại kết quả cũ (`_find_reusable_done_raw`), không gọi lại Gemini.
- Phương án C chỉ gọi Gemini khi sinh viên bấm "Gửi".

### 4.6. Riêng tư và an toàn

- Chỉ nội dung công khai của trường; không mạng xã hội (NG-1).
- Nội dung bài tự lấy là dữ liệu không đáng tin, đi qua `prepare_untrusted_text` và
  `wrap_untrusted` như mọi thông báo (đã có test hợp đồng của M3).
- Bài có thể chứa tên hoặc số điện thoại người liên hệ của đơn vị tổ chức: xử lý như khi sinh viên
  dán URL hiện nay.

## 5. Phân công và ước lượng

| Ai | Việc | Ước lượng |
|---|---|---|
| M9 | `sources.yaml`, bóc link từ trang danh sách, job, bảng `source_seen_urls`, trang hàng chờ hoặc trang "Nguồn mới" | A: 2 ngày · C: 1 ngày |
| M1 | Đăng ký job trong `app/jobs.py`, chạy bù khi khởi động, duyệt contract (A, B) | 0,5 ngày |
| M6 | Đường đăng cho bài có người xác nhận sau (A) | 0,5 ngày |
| M3 | Test: HTML trang danh sách đã lưu trong `tests/fixtures/sources/`, fetch giả, robots.txt chặn, giới hạn tốc độ, chạy lại không tạo trùng, E2E "tìm thấy → xác nhận → đăng"; đo eval trên bài tự lấy | 1 ngày |

## 6. Cần nhóm quyết định

1. Có đưa ING-03 từ P2 lên làm trong đợt này không (đổi D-10)?
2. Nếu có: phương án **A**, **B** hay **C**?
3. Danh sách nguồn ban đầu: đề xuất FIT, HCMUS (mục sinh viên), ITEC, FBB, Đoàn trường.
