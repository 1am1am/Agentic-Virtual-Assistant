# Planning 05 — Production Roadmap (VPS, RBAC, duyệt bài, Facebook, Lịch)

| Mục | Giá trị |
|---|---|
| Trạng thái | **v1.1 — chuyển sang VPS** (04/12/2026), sửa từ v1.0 (03/12/2026) theo quyết định của team ngày 03/12. Còn các câu hỏi mở ở §5 |
| Người soạn | Tech Lead (M1), soạn cùng AI |
| Căn cứ | Code `main` @ `334ef78` (UI v2 #66), `00_Product_Specification.md` v1.2, `planning/01_Three_Week_Execution_Plan.md` v1.2, `reports/bugbash/triage_log.md` |
| Mốc cứng | **Thứ Ba 08/12/2026: app chạy công khai trên một VPS qua HTTPS, tên miền riêng** |
| Hướng dài hạn | Một VPS là môi trường production. **Bỏ Vercel và serverless** (quyết định 03/12). Localhost vẫn là môi trường phát triển và demo |
| Phạm vi | Chỉ phân tích và lập kế hoạch, chưa sửa code ứng dụng |

> **Tóm tắt.** Các module P0 đã nối đủ FE, BE và DB, nhưng app được viết cho localhost: config mặc định localhost, job chạy nền trong process, một phần trạng thái chỉ nằm trong RAM, chỉ có một vai trò, không có người kiểm duyệt. Năm plan: (1) chạy production trên **một VPS** (Docker Compose và Caddy) trước thứ Ba, chi tiết ở kế hoạch triển khai T1.12; (2) Google Calendar cho mọi người dùng; (3) RBAC; (4) luồng duyệt bài và nhận bài từ **crawler Facebook mà một thành viên đang làm**; (5) tab Lịch dạng tháng kiểu Moodle. Cần **một CR gộp** để sửa spec (doc 00, 02, 03). Việc hạ tầng (VPS, domain, HTTPS) **bắt đầu ngay thứ Năm**, không chờ CR. **v1.1:** CR gộp T1.12.2 đã sửa `AGENTS.md`, M01, doc 00, planning 01 và 04.

## 0. Lịch sử thay đổi

### 0.1 v0.1 → v0.2

| # | Thay đổi | Ảnh hưởng |
|---|---|---|
| 1 | Phần thu thập Facebook đã có người làm, chưa push | Plan 4 chỉ định nghĩa hợp đồng tích hợp và checklist review PR crawler |
| 2 | Nhóm hướng tới server host riêng | Plan 1 theo nguyên tắc một codebase, hai runtime; có chặng 2 "chuyển sang server" |

### 0.2 v0.2 → v1.0

| # | Thay đổi | Ở đâu |
|---|---|---|
| 1 | Đã đọc code, thay hai mục "Cần kiểm tra": **không có file upload nào được lưu** (poster chỉ giữ trong RAM rồi bỏ; upload minh chứng mới là stub); **`state`/PKCE nằm trong cookie có ký**, không nằm trong RAM | §1.2, Plan 1, Plan 2 |
| 2 | Bỏ interface `storage` khỏi chặng 1. Thay bằng bảng tạm `raw_media` chỉ để giữ ảnh Facebook chờ xử lý | Plan 1, Plan 4B |
| 3 | Chế độ `hybrid`: tự duyệt khi **N nguồn hoặc người gửi độc lập** cùng gửi một sự kiện (dựa trên khử trùng lặp sẵn có), thay cho "N người xác nhận". Bài pending chỉ admin và người gửi thấy | Plan 4A |
| 4 | Thêm **Bước 0** (thứ Năm 03/12): build thử Vercel Preview, đo bundle (giới hạn 250 MB) và thời gian gọi LLM | Plan 1, §4 |
| 5 | Giới hạn body 4,5 MB của Vercel: hạ giới hạn poster xuống 4 MB và nén ảnh phía trình duyệt trước khi gửi | Plan 1 |
| 6 | Cron xử lý hàng đợi: lô nhỏ (tối đa 3 bài hoặc theo ngân sách thời gian) và khóa dòng bằng `FOR UPDATE SKIP LOCKED` | Plan 4B |
| 7 | Crawler phải **tải ảnh ngay lúc crawl** và gửi kèm; bỏ phương án chỉ gửi `image_urls` (link `fbcdn` hết hạn nhanh, dễ 403) | Plan 4B |
| 8 | Test OAuth bằng **email sinh viên của trường** ở chế độ "In production (unverified)" vào thứ Bảy | Plan 2 |
| 9 | Quyết định cho lỗi triage: **#21, #22 vá trước thứ Ba** (M8, M6); **#25, #27 dời sau thứ Ba** | §1.2, §3 |
| 10 | Plan 3 (RBAC) chuyển từ M1 sang **M5**, chạy song song từ thứ Sáu | §3, §4 |
| 11 | Plan 5: mặc định chỉ hiện Đang theo dõi, Gợi ý, Lịch bận; tối đa 3 pill mỗi ô kèm `+N khác` | Plan 5 |
| 12 | §5 bỏ các câu hỏi đã được chốt bởi ràng buộc kỹ thuật; §6 tách hai luồng hạ tầng và code | §5, §6 |

### 0.3 v1.0 → v1.1 (04/12/2026)

| # | Thay đổi | Ở đâu |
|---|---|---|
| 1 | **Bỏ Vercel và serverless.** Production chạy thẳng trên một VPS (Docker Compose: `db`, `migrate`, `app`, `caddy`). Bỏ cờ `RUNTIME`, `NullPool`, endpoint `/internal/cron/*`, nén ảnh bằng JS, bước 0 build thử Vercel | §2, Plan 1 |
| 2 | Plan 1 thành kế hoạch triển khai T1.12 (11 task). Production có guard cấu hình; chỉ `caddy` mở cổng; `/internal/*` và `/dev/*` không bao giờ public; một worker uvicorn | Plan 1 |
| 3 | Đăng ký công khai trước; giới hạn email sinh viên là tùy chọn (T1.12 Task 11). Crawler Facebook chạy trên cùng VPS (profile compose `crawler`, tắt mặc định) | Plan 1, Plan 4B |
| 4 | Giới hạn poster giữ 5 MiB; Caddy chặn body trên 6 MB và trả thông báo tiếng Việt cho 413 | Plan 1 |
| 5 | Xung đột spec đã được CR T1.12.2 xử lý (doc 00 v1.2.1: NG-6, D-05, I-24, I-27) | §1.4 |
| 6 | Lịch §4 và câu hỏi §5 cập nhật | §4, §5 |

## 1. Phân tích hiện trạng

### 1.1 Đã hoàn thành (nối đủ FE, BE và DB)

| Hạng mục | Bằng chứng |
|---|---|
| Xác thực: Argon2id, khóa tài khoản, CSRF, cookie có ký | `app/core/auth_routes.py`. Khóa tài khoản lưu trong DB |
| Nhận thông báo (text, URL, poster) → LLM trích xuất → khử trùng lặp → catalog | `ingestion/service.py`, `pipeline.py` |
| Tính ĐRL, dashboard, gợi ý | Router đã include, e2e 18/18 |
| Tracker, minh chứng dạng ghi chú hoặc link, xác minh và báo cáo theo ngưỡng, thông báo | `tracker/web.py`, `verification.yaml` (ngưỡng 2/20) |
| Google Calendar: OAuth PKCE, chỉ đọc free/busy, token mã hóa Fernet, chế độ fake và real | `app/modules/calendar/*`, #65 |
| Thêm vào lịch bằng template link và `.ics` | Không cần quyền ghi lịch |
| PRO-06, ING-03 kèm tự đăng (phương án B), LLM gateway | `profile/web.py`, `sources.yaml`, `app/llm/` |
| Test | 191 file, có quét authz |

### 1.2 Đang làm dở hoặc cần sửa

| Hạng mục | Vấn đề | Quyết định v1.0 |
|---|---|---|
| Lỗi triage #21 | Thẻ `/tasks` thiếu tên hoạt động. Lộ ngay khi demo | **Vá trước thứ Ba.** Owner M8 |
| Lỗi triage #22 | Khung "có thể trùng" thiếu ngày giờ. Lộ khi demo luồng gửi bài | **Vá trước thứ Ba.** Owner M6 |
| Lỗi triage #25 | Câu hỏi phân loại C2/C3 cho ngày hội việc làm | **Dời sau thứ Ba**, M4 và M5 chốt quy định |
| Lỗi triage #27 | Khóa cache `replay` phụ thuộc ngày | **Dời sau thứ Ba.** Production và máy dự phòng đều chạy `LLM_MODE=real`, không dùng `replay` |
| Config mặc định localhost | `AppEnv` chỉ có `development` và `demo`; `public_base_url` và redirect URI mặc định localhost; `cookie_secure=False` | T1.12 Task 3 (guard `production`) |
| Middleware chỉ dành cho localhost | `LocalhostRedirectMiddleware` (`app/core/middleware.py:85`) | T1.12 Task 4: không thêm middleware khi `production` |
| Việc chạy nền trong process | APScheduler (`app/jobs.py`); `BackgroundTasks` ở `ingestion/web.py` (dòng 131, 165, 217, 280) và `verification/web.py:386` | Giữ nguyên: một worker uvicorn, APScheduler và `BackgroundTasks` chạy trong process (T1.12 Task 4) |
| Trạng thái chỉ nằm trong RAM | Link nguồn (`ingestion/sources.py`), token bucket của LLM | Giữ nguyên nhờ một worker; ghi vào runbook. Chuyển sang DB nếu sau này cần nhiều worker |
| **Lưu file upload** (đã kiểm tra) | **Không có file nào được lưu.** Poster: `POST /submit/poster` đọc ảnh vào RAM (`ingestion/web.py:215-222`), `submit_poster` gọi Gemini chép chữ **ngay trong request** rồi chỉ lưu text vào `raw_announcements` (`ingestion/service.py:334-363`); docstring ghi rõ ảnh không bao giờ ghi ra đĩa hay DB (`ingestion/poster.py:101-104`). Giới hạn `POSTER_MAX_BYTES = 5 MiB` (`poster.py:23`), (v1.0 lo vì lớn hơn giới hạn body 4,5 MB của Vercel; v1.1 không còn giới hạn này). Minh chứng: upload file là stub sau cờ `FEATURE_EVIDENCE_UPLOAD` mặc định tắt (`tracker/evidence.py:31-41`, `:128-133`); cột `storage_key` có sẵn nhưng chưa dùng (`app/models/tracker.py:96`) | **Không cần** interface `storage`. Giữ giới hạn 5 MiB; Caddy chặn body trên 6 MB và hiện thông báo tiếng Việt (T1.12 Task 8). Upload minh chứng (P1) vẫn tắt |
| **`state`/PKCE của OAuth** (đã kiểm tra) | **Nằm trong cookie có ký, không nằm trong RAM hay DB.** `POST /calendar/connect` tạo `state` và `code_verifier`, ký bằng `itsdangerous.URLSafeTimedSerializer` (salt riêng, HMAC-SHA256) rồi đặt cookie `cq_cal_oauth`: HttpOnly, `SameSite=Lax`, sống 10 phút, `secure=settings.cookie_secure` (`calendar/oauth.py:25-27`, `:72-89`; `calendar/web.py:176-193`). Callback giải mã cookie và so `state` bằng `compare_digest` (`calendar/web.py:213`, `oauth.py:64-68`) | Không phụ thuộc instance. Chỉ cần `SECRET_KEY` (≥ 16 ký tự) và khóa Fernet **cố định, giống nhau sau mỗi lần restart**, cùng `cookie_secure=True` (T1.12 Task 3). Bỏ mục "chuyển state sang cookie/DB" khỏi Plan 2 |
| Tab "Lịch" | `/calendar` mới chỉ là trang kết nối Google | Plan 5 |

### 1.3 Chưa làm

- RBAC, khu vực quản trị, hàng đợi duyệt bài.
- Lịch dạng tháng.
- Endpoint nhận bài từ crawler Facebook, bảng tạm `raw_media` cho ảnh.
- Cấu hình deploy VPS (`docker-compose.prod.yml`, `Caddyfile`, `.env.production.example`, runbook): T1.12.
- Trang `/privacy` và `/terms`.
- P2: MAP-01, CAL-03, TRK-05. P1: upload file minh chứng (PRO-05).

### 1.4 Xung đột hoặc lỗi thời

| Spec hoặc quyết định cũ | Xung đột với |
|---|---|
| "Localhost only [C]", I-24, `04_Local_Runtime_and_Demonstration.md`, Docker CMD tự chạy migration | VPS production. **Đã sửa bởi CR T1.12.2** (doc 00 v1.2.1, `AGENTS.md`, M01 §12, planning 04 §9) |
| "Student là vai trò duy nhất", `User` không có cột role | RBAC |
| I-26 không có kiểm duyệt viên, tự đăng phương án B, quyết định 27/11 "chỉ hiện banner" | Admin duyệt, tự duyệt theo số nguồn độc lập |
| I-17 không thu thập mạng xã hội, `unsupported_domains` có facebook.com | Crawler Facebook |
| IO-57 "ảnh poster không bao giờ được lưu" | Bảng tạm `raw_media` giữ ảnh Facebook tới khi chép chữ xong rồi xóa. CR cần ghi rõ ngoại lệ có thời hạn này |
| Plan 01 §8 | Đã quyết 03/12: VPS (T1.12 trong planning 01) |

## 2. Nguyên tắc kiến trúc: một codebase, một runtime (server)

v1.0 chia hai runtime (`serverless` và `server`). v1.1 **bỏ phần serverless**: không có cờ `RUNTIME`, mọi môi trường chạy cùng một cách.

| Khía cạnh | Production (VPS, Docker Compose) |
|---|---|
| Job định kỳ | APScheduler trong process, **một worker** |
| Việc sau request | `BackgroundTasks` như hiện tại |
| Ảnh | Không lưu (poster). Ảnh Facebook: bảng tạm `raw_media` hoặc thư mục tạm, Plan 4B quyết định |
| DB | Postgres pgvector trong Docker, volume có tên, không mở cổng; sao lưu bằng `pg_dump` |
| HTTPS | Caddy (cổng 80 và 443, cổng duy nhất mở ra ngoài) |
| Crawler | Chạy trên cùng VPS, profile compose `crawler`, tắt mặc định |

1. Mọi job vẫn là một hàm service thuần; cách kích hoạt chỉ là lớp bọc mỏng.
2. **Dùng custom domain ngay từ đầu.** Redirect URI và hồ sơ xác minh Google gắn với domain; đổi host sau này chỉ cần đổi DNS.
3. Migration chạy bằng một bước riêng (`migrate` service hoặc `make prod-migrate`), không chạy lúc app khởi động.
4. `/internal/*`, `/dev/*` và tài liệu API không bao giờ truy cập được từ Internet.

## 3. Kế hoạch

| Plan | Nội dung | Hạn đề xuất | Owner đề xuất |
|---|---|---|---|
| 1 | Production trên một VPS (T1.12) | Task 1 thứ Năm 03/12; go-live **thứ Ba 08/12** | M1 |
| 2 | Google Calendar cho mọi người dùng | Code xong thứ Sáu; nộp xác minh và test email trường thứ Bảy | M7 |
| 3 | RBAC | Thứ Sáu → Chủ Nhật 06/12 | **M5** (M1 review migration, M3 viết test authz) |
| 4 | Duyệt bài và tích hợp crawler Facebook | 4A mode `admin_review` kịp thứ Ba; 4B sau thứ Ba | M9, M6, người làm crawler |
| 5 | Tab Lịch kiểu Moodle | Song song, không chặn deploy | M7 hoặc M8 |
| — | Vá #21 và #22 | Trước staging freeze tối thứ Hai | #21 M8, #22 M6 |

### Plan 1 — Production trên một VPS (T1.12)

**Mục tiêu và lý do xếp đầu.** Mốc cứng thứ Ba 08/12, và các plan 2–4 cần domain, DB và HTTPS của production. v1.1 đi thẳng vào VPS, bỏ Vercel.

**Kế hoạch chi tiết.** "Production on a VPS (T1.12) Implementation Plan" (03/12/2026): mỗi task một cuộc hội thoại theo quy trình M1 của `AGENTS.md` §8 (nêu task, liệt kê file và test, chờ "go", giao file đầy đủ, lệnh chạy, danh sách lệnh gọi thư viện cần kiểm tra).

**Kiến trúc.** Docker Compose trên VPS: `db` (pgvector, không mở cổng), `migrate` (chạy một lần), `app` (một worker uvicorn, APScheduler và `BackgroundTasks` giữ nguyên), `caddy` (HTTPS tự động, cổng duy nhất mở ra ngoài), sau này `crawler`. `Settings` có `AppEnv.PRODUCTION` và guard: cấu hình sai thì app **từ chối khởi động**.

| Task | Nội dung | Hạn |
|---|---|---|
| 1 | VPS, SSH bằng key, firewall, Docker, DNS, thử HTTPS bằng Caddy | Thứ Năm 03/12 |
| 2 | CR gộp và cập nhật tài liệu (file này, `AGENTS.md`, M01, doc 00, planning 01 và 04, `decisions.md`). **Cổng merge** cho các task thêm cấu hình hosting | Thứ Sáu 04/12 → Chủ Nhật 06/12 |
| 3 | Guard `production` trong `app/config.py`; `seed_demo` từ chối chạy ở production | Thứ Sáu 04/12 |
| 4 | Không có `LocalhostRedirectMiddleware` ở production; Dockerfile chạy non-root, `--proxy-headers`, một worker, không chạy migration | Thứ Sáu 04/12 |
| 5 | `docker-compose.prod.yml`, `Caddyfile`, `.env.production.example`, target Makefile `prod-*` | Thứ Sáu tối → Thứ Bảy 05/12 |
| 6 | Deploy lần đầu, nạp quy định chính thức, kiểm tra không lộ cổng, runbook | Thứ Bảy 05/12 |
| 7 | `make prod-backup`, `make prod-restore`, cron hằng đêm, thử khôi phục | Thứ Bảy → Chủ Nhật |
| 8 | Header bảo mật, thông báo tiếng Việt cho 413, test không lộ `/dev/*`, `/docs`, giới hạn gọi LLM | Chủ Nhật 06/12 |
| 9 | Đóng băng, smoke test, thử rollback, khôi phục trên laptop dự phòng, tag `v1.0`, go-live | Thứ Hai 07/12 → Thứ Ba 08/12 |
| 10 | Slot crawler Facebook (profile `crawler`) | Từ thứ Tư 09/12 |
| 11 | (Tùy chọn) giới hạn đăng ký theo email sinh viên | Nếu còn thời gian |

**Ràng buộc.**

- Không đổi contract, schema hay migration; không thêm dependency Python.
- **Một worker uvicorn**: trạng thái trong RAM (link nguồn, token bucket LLM) và APScheduler giả định một process. Nhiều worker cần plan mới.
- Chỉ `caddy` mở cổng. `db` và `app` không mở cổng nào.
- Bí mật sinh trên server, chỉ nằm trong `.env.production` (`chmod 600`, không commit).
- Đăng ký công khai trước; giới hạn email sinh viên là tùy chọn.

**Đã bỏ so với v1.0 (YAGNI).** Vercel, cờ `RUNTIME`, `NullPool`, `/internal/cron/*`, nén ảnh phía trình duyệt, tự động deploy, giám sát uptime, fail2ban, chuyển trạng thái RAM sang DB.

**Rủi ro cần soi kỹ (theo thứ tự).**

1. Production khởi động với cấu hình yếu hoặc sai (khóa ngắn, Fernet không hợp lệ, URL localhost, chế độ fake). Phải từ chối khởi động.
2. Dữ liệu demo lọt vào production (tài khoản `sv1`–`sv4`, quy định TEST). Seed và loader (M4) phải từ chối.
3. Internet chạm tới `/internal/*`, `/dev/*`, `/docs`, cổng DB hoặc cổng app.
4. Ảnh điện thoại vượt giới hạn body: phải thấy thông báo tiếng Việt, không phải trang 413 trần.
5. Đăng ký mở khiến bot dùng hết quota Gemini: gateway từ chối khi vượt `LLM_MAX_CALLS_PER_MINUTE` bằng `AppError` có `message_vi`; app và `/health` vẫn chạy.

**Phụ thuộc owner khác.** M4: loader coi `production` như `demo` cho INV-9, trước Task 6. M7: redirect URI và consent screen dùng `https://<DOMAIN>`. M5: migration `users.role` (Plan 3), M1 review. M9, M6 và người làm crawler: `POST /internal/ingest/facebook` (Plan 4B).

**Definition of Done.**

- [ ] HTTPS trên custom domain; `/health` trả `ok` với `llm_mode` và `calendar_mode` là `real`.
- [ ] `/docs`, `/internal/*`, `/dev/llm-logs` trả 404; cổng 5432 và 8000 đóng từ ngoài.
- [ ] Chạy trọn luồng đăng ký → gửi thông báo → xác nhận → theo dõi → ĐRL trên production.
- [ ] Gửi ảnh 8 MB từ điện thoại: hiện thông báo tiếng Việt, không có trang 413 trần.
- [ ] Sao lưu hằng đêm; khôi phục thử có số `users` khớp; một bản sao nằm ngoài server.
- [ ] Rollback về tag trước và deploy lại, mỗi chiều dưới 5 phút.
- [ ] Có runbook với danh sách biến môi trường (chỉ tên).
- [ ] Tag `v1.0`.

### Plan 2 — Google Calendar cho mọi người dùng

**Mục tiêu và lý do.** Google xác minh sensitive scope mất nhiều ngày đến vài tuần, nên phải nộp sớm. Phần code nhỏ, chỉ phụ thuộc domain của Plan 1.

**Phạm vi.**

- **Code:** redirect URI lấy từ config; `/privacy`, `/terms` và trang chủ công khai; giữ scope tối thiểu (`calendar.freebusy`, `calendar.calendarlist.readonly`); xử lý `invalid_grant` và token bị thu hồi.
- **Không cần làm** (đã kiểm tra ở §1.2): `state`/PKCE đã nằm trong cookie có ký, không phụ thuộc instance.
- **Ngoài code (Cloud Console):** redirect URI và authorized domain; xác minh domain qua Search Console; consent screen; video demo; nộp xác minh.

**File và module.** `calendar/{service,web,google_client}.py`, template mới `legal/{privacy,terms}.html`, `base.html`.

**Các bước chính.**

1. Làm phần code, test `invalid_grant`.
2. Cấu hình Console.
3. **Thứ Bảy:** nộp xác minh ngay khi domain đã chạy, rồi chuyển app sang "In production" (chưa xác minh) và **test OAuth bằng email sinh viên của trường** (tài khoản Google Workspace của trường), không chỉ Gmail cá nhân. Nhiều tenant Workspace trường học chặn hẳn app chưa xác minh hoặc chưa được admin tin cậy: người dùng thấy lỗi kiểu "Access blocked" và **không có nút bỏ qua cảnh báo** như ở Gmail cá nhân. Ghi lại kết quả cho cả hai loại tài khoản.

**Phương án dự phòng nếu chưa được duyệt trước thứ Ba:**

- (a) Để app ở "In production" dù chưa xác minh: tài khoản Gmail cá nhân thấy cảnh báo "unverified app" và bấm qua được; giới hạn 100 người dùng; token không hết hạn sau 7 ngày.
- (b) **Nếu tenant trường chặn:** UI hướng dẫn sinh viên kết nối bằng Gmail cá nhân (nếu họ dùng lịch ở đó), hoặc dùng lịch bận thủ công. Song song, hỏi IT trường có thể cho phép Client ID của app không (thường lâu, không trông vào cho thứ Ba).
- (c) Giữ chế độ Testing với tối đa 100 test user; refresh token hết hạn sau 7 ngày.
- (d) Luôn còn đường nhập lịch bận thủ công (đã có).

**Rủi ro.** Domain dùng chung của nhà cung cấp hosting khó qua bước xác minh thương hiệu; custom domain giải quyết việc này và cho phép chuyển host mà không phải nộp lại hồ sơ. Tenant trường có thể chặn bất kể trạng thái xác minh nếu admin chỉ cho phép app trong danh sách.

**Definition of Done.**

- [ ] OAuth chạy trên production với một tài khoản Gmail cá nhân không nằm trong danh sách test user.
- [ ] Đã test bằng email sinh viên của trường; kết quả (được hay bị chặn) ghi trong runbook, UI có hướng dẫn tương ứng.
- [ ] Trang privacy và terms công khai.
- [ ] Hồ sơ xác minh đã nộp.

### Plan 3 — RBAC (`admin` và `user`)

**Mục tiêu và lý do.** Điều kiện tiên quyết của Plan 4. Không phụ thuộc hạ tầng, nên **giao cho M5 chạy song song từ thứ Sáu** để M1 tập trung vào Plan 1. M1 review migration (CODEOWNERS `alembic/`), M3 viết test authz.

**Phạm vi.** Cột `users.role` với CHECK `('user','admin')`, mặc định `user`. `require_admin` và router `/admin`. Tách UI theo vai trò. Cấp quyền admin bằng CLI hoặc `ADMIN_EMAILS`.

**File và module.** Một migration; `app/models/platform.py`, `app/core/deps.py`, `app/main.py`, `base.html`; mới `scripts/make_admin.py`; sửa `tests/integration/test_authz.py`; CR cho doc 02 và 03.

**Các bước chính.**

1. Viết migration.
2. `require_user` đã nạp `User` nên đọc được role; cookie không đổi.
3. `require_admin`: chưa đăng nhập thì chuyển về trang đăng nhập; không phải admin thì trả 403.
4. Quét authz bắt buộc mọi `/admin/*` đi qua `require_admin`.
5. Menu ẩn hoặc hiện theo vai trò.

**Lưu ý.** App render ở server, nên "route guard phía client" chỉ là ẩn link; chặn thật nằm ở server.

**Definition of Done.**

- [ ] User thường gọi `/admin/*` nhận 403, có test.
- [ ] Admin thấy menu quản trị.
- [ ] Script cấp quyền chạy được trên production.
- [ ] Quét authz xanh.

### Plan 4 — Duyệt bài (pending → approved / rejected) và tích hợp crawler Facebook

**Mục tiêu và lý do.** Cần Plan 3. Crawler Facebook (do một thành viên đang làm) là nguồn bài lớn nhất đổ vào hàng đợi duyệt, nên plan này định nghĩa điểm ghép nối để PR crawler ghép vào trơn tru.

**Phạm vi, phần A: duyệt bài.**

- Thêm `ActivityStatus.PENDING_REVIEW`. Không dùng chung `PENDING_CONFIRMATION`, vì trạng thái đó nghĩa là người gửi xác nhận các trường đã trích xuất.
- Duyệt: `PENDING_REVIEW → PUBLISHED`. Từ chối: `→ REJECTED`, kèm lý do mới `ADMIN_REJECTED`.
- **Ai thấy bài pending:** chỉ admin và chính người gửi (trên trang "Bài tôi đã gửi"). Catalog, gợi ý, tracker và lịch của user khác **không bao giờ** thấy bài pending.
- **Cơ chế tự duyệt của `hybrid` (chốt v1.0):** tự duyệt khi cùng một sự kiện được gửi từ **N nguồn độc lập**. Hệ thống đã có khử trùng lặp: lần gửi sau khớp với hoạt động đã có sẽ gộp vào hoạt động đó. Mỗi lần gộp từ một nguồn mới làm tăng bộ đếm. Vì vậy không cần user thường nhìn thấy bài pending.
  - **Nguồn độc lập** là: người gửi khác nhau (`submitted_by`), hoặc page Facebook khác nhau (`page_id`). Một người gửi nhiều lần, hoặc một page đăng lại, chỉ tính 1.
  - Tài khoản tạo dưới 24 giờ không được tính.
  - Nguồn trong `trusted_sources` được duyệt ngay.
- **Báo cáo** chỉ áp dụng cho bài đã `PUBLISHED` (ngưỡng hiện có trong `verification.yaml` giữ nguyên). Đủ `escalate_after_reports` thì bài tự ẩn và quay về `PENDING_REVIEW`.
- Policy nằm trong `data/config/moderation.yaml`:

```yaml
mode: admin_review                        # open | admin_review | hybrid
auto_approve_min_independent_sources: 2   # chỉ dùng ở hybrid; null = tắt
min_account_age_hours: 24                 # tài khoản mới hơn không được tính là nguồn độc lập
escalate_after_reports: 2                 # áp dụng cho bài PUBLISHED: tự ẩn và đưa về PENDING_REVIEW
trusted_sources: []                       # vd: page_id của Đoàn trường, email phòng CTSV
per_source_mode:
  facebook: admin_review
```

| Mode | Hành vi | Hợp khi |
|---|---|---|
| `open` | Như hiện tại: đăng ngay hoặc tự đăng theo phương án B | Ít người dùng, demo |
| `admin_review` | Mọi bài vào hàng đợi | Lúc mới mở (**đề xuất cho thứ Ba**) |
| `hybrid` | Nguồn tin cậy, hoặc đủ N nguồn độc lập, thì tự duyệt; còn lại vào hàng đợi | Khi số người dùng tăng |

**Phạm vi, phần B: hợp đồng tích hợp crawler Facebook.** Phần thu thập thuộc PR của thành viên khác; plan này chỉ quy định điểm ghép nối.

1. **Nơi chạy.** Crawler chạy trên **cùng VPS** như một service compose riêng (profile `crawler`, tắt mặc định, không mở cổng), gọi app qua `http://app:8000`. Caddy chặn `/internal/*` từ Internet, nên crawler ở máy khác không vào được; muốn chạy nơi khác cần quyết định mới.
2. **Tải ảnh ngay lúc crawl (bắt buộc).** Link ảnh `fbcdn` có chữ ký thời gian, hết hạn nhanh và hay trả 403 khi tải từ IP khác. Crawler phải tải ảnh ngay khi crawl, thu nhỏ (cạnh dài ≤ 2000 px, JPEG) và gửi kèm bài. **Không chấp nhận** payload chỉ có `image_urls`.
3. **Điểm vào.**
   - (3a, đề xuất) Webhook `POST /internal/ingest/facebook`, `multipart/form-data`, **mỗi request một bài**: phần `meta` (JSON) và tối đa 4 phần `image`, tổng **≤ 4 MB** (dưới giới hạn body 6 MB của Caddy). Ký HMAC-SHA256 trên toàn bộ body, header `X-Signature`, khóa `INGEST_WEBHOOK_SECRET`.
   - (3b) CLI `import_facebook dir/` khi crawler chạy trên cùng server: đọc `posts.jsonl` cùng thư mục ảnh, cùng định dạng `meta`.
4. **`meta` mỗi bài:**

```json
{"source": "facebook", "page_id": "…", "page_name": "…", "post_id": "…",
 "post_url": "https://facebook.com/…", "posted_at": "2026-12-03T08:00:00+07:00",
 "text": "…", "images": [{"part": "image0", "sha256": "…", "mime": "image/jpeg"}],
 "crawled_at": "…"}
```

5. **Idempotency.** Khóa `(source, post_id)`. Gửi lại cùng một bài thì trả 200 và không tạo bản ghi mới.
6. **Webhook chỉ lưu bản thô.** Text vào `raw_announcements` với trạng thái `queued`; ảnh vào bảng tạm `raw_media` (bytea, khóa ngoại tới bản thô); trên VPS chủ Plan 4B có thể chọn thư mục tạm thay cho bảng, quyết khi làm 4B. Không gọi LLM trong request webhook. Sau khi chép chữ xong thì **xóa ảnh** khỏi `raw_media` (giữ đúng tinh thần IO-57; CR ghi rõ ngoại lệ có thời hạn).
7. **Cron xử lý hàng đợi** (job `process-ingest-queue` chạy bằng APScheduler trong process; không cần endpoint cron):
   - **Lô nhỏ:** mỗi lượt tối đa 3 bài (`max_items`), và **dừng nhận bài mới khi hết ngân sách thời gian của lượt** (`time_budget_s`). Mỗi bài có thể tốn 5–15 giây gọi LLM, thêm chép chữ ảnh.
   - **Khóa dòng để không chạy trùng:** lấy bài bằng `SELECT … WHERE status='queued' ORDER BY created_at LIMIT :n FOR UPDATE SKIP LOCKED`, đổi ngay sang `processing` kèm `claimed_at`, commit, rồi mới gọi LLM. Hai lượt cron chồng nhau sẽ lấy hai tập bài khác nhau, không gọi LLM trùng.
   - **Thu hồi bài kẹt:** bài ở `processing` quá 10 phút (instance bị kill) được trả về `queued`; quá 3 lần thì chuyển `failed` để admin xem.
   - Kết quả: hoạt động ở `PENDING_REVIEW` (hoặc gộp vào hoạt động đã có).
8. Giữ facebook.com trong `unsupported_domains`, vì app không tự fetch Facebook.

**Checklist review PR crawler:**

- [ ] Không có secret hoặc cookie Facebook trong repo.
- [ ] Crawler nằm ở thư mục riêng (ví dụ `workers/facebook_crawler/`) với dependency riêng; không làm image của `app` nặng thêm.
- [ ] Tải ảnh lúc crawl, nén về ≤ 4 MB mỗi request; không gửi `image_urls` để tải sau.
- [ ] Payload đúng hợp đồng, có test với payload mẫu, ký HMAC đúng.
- [ ] Có giới hạn tốc độ crawl và danh sách page cấu hình được.
- [ ] Ghi rõ rủi ro ToS và cách dừng crawler.

**Dự phòng nếu PR crawler chưa kịp.** Người dùng hoặc admin dán nội dung bài kèm link (`source_url`), hoặc gửi ảnh poster chụp màn hình. Admin nhập hàng loạt bằng CLI 3b.

**File và module.** `contracts/enums.py` (CR) và migration (`PENDING_REVIEW`, `ADMIN_REJECTED`, `raw_media`, cột `claimed_at`, `attempts`, khóa duy nhất `(source, post_id)`); mới `app/modules/moderation/{service,web}.py` và template `/admin/moderation`; sửa `ingestion/{pipeline,service}.py`, `catalog/upsert.py` (đếm nguồn độc lập khi gộp), `verification/service.py`; route `/internal/ingest/facebook`, job `process-ingest-queue`, `scripts/import_facebook.py`; thông báo cho người gửi; catalog, gợi ý, tracker và lịch lọc theo `PUBLISHED`; `moderation.yaml`.

**Các bước chính.**

1. Enum và migration.
2. Hàm thuần `decide_status(policy, activity, independent_sources, reports)` kèm unit test cho 3 mode.
3. Trang hàng đợi admin: lọc theo nguồn, xem bản thô và bản trích xuất, Duyệt hoặc Từ chối kèm lý do, ghi revision.
4. Thông báo cho người gửi.
5. *(Mốc thứ Ba dừng ở đây, mode `admin_review`.)*
6. Chốt hợp đồng với người làm crawler, rồi làm webhook/CLI, `raw_media`, job hàng đợi; test idempotency và test hai lượt cron chạy song song.
7. Ghép PR crawler, chạy thử với 1–2 page.

**Rủi ro.** ToS và login wall của Facebook: crawler có thể hỏng bất cứ lúc nào, app phải vẫn chạy bình thường khi không có dữ liệu Facebook. Bài pending không được lọt ra catalog hay gợi ý. Khử trùng lặp phải nhận ra cùng một sự kiện được đăng trên nhiều page; nếu khử trùng lặp bỏ sót thì `hybrid` không bao giờ đủ N nguồn (an toàn: bài vẫn chờ admin). Tạo nhiều tài khoản để "đủ N nguồn" bị hạn chế bằng `min_account_age_hours`, và admin luôn gỡ được bài.

**Definition of Done.**

- [ ] Đổi `mode` là đổi hành vi; có test cho 3 mode, ngưỡng nguồn độc lập và ngưỡng báo cáo.
- [ ] Hai lần gửi từ hai người khác nhau cho cùng một sự kiện (mode `hybrid`, N = 2) thì bài tự `PUBLISHED`; hai lần từ cùng một người thì vẫn pending.
- [ ] Admin duyệt hoặc từ chối được; người gửi nhận thông báo.
- [ ] User thường (không phải người gửi) không thấy bài pending ở bất kỳ trang nào, có test.
- [ ] HMAC sai thì nhận 401; gửi cùng bài hai lần chỉ tạo một bản ghi; body > 4 MB bị từ chối rõ ràng.
- [ ] Hai lượt cron chạy cùng lúc không xử lý trùng bài nào (test bằng hai session song song).
- [ ] Ảnh trong `raw_media` bị xóa sau khi chép chữ xong.
- [ ] Ít nhất 1 bài thật đi trọn luồng crawl → pending → approved → catalog.

### Plan 5 — Tab "Lịch" dạng tháng kiểu Moodle

**Mục tiêu và lý do.** Chỉ sửa UI, không đổi schema, làm song song được.

**Phạm vi.**

- `/calendar` thành lưới tháng; trang kết nối Google chuyển sang `/calendar/settings`.
- **Lớp hiển thị mặc định:** chỉ bật **Đang theo dõi**, **Gợi ý cho bạn** và **Lịch bận** (thủ công và Google, khối xám "Bận"). Lớp **Tất cả hoạt động đã đăng** tắt mặc định, chỉ hiện khi người dùng bật trong bộ lọc. Lý do: catalog có thể có hàng chục hoạt động mỗi tuần, bật sẵn sẽ làm vỡ lưới.
- **Giới hạn mỗi ô ngày:** tối đa 3 pill (2 pill khi màn hình hẹp), phần còn lại gom thành nút `+N khác`; bấm vào mở danh sách đầy đủ của ngày đó. Thứ tự ưu tiên: Đang theo dõi → Lịch bận → Gợi ý → Tất cả.
- Pill tô màu theo C1–C5 hoặc theo nguồn; bộ lọc theo lớp; bấm pill mở modal; dưới 640px hiện dạng agenda.

**File và module.** `calendar/{web,service}.py`; template mới `calendar/month.html`, `_grid.html`, `_event_modal.html`, `_day_list.html`; CSS và một file JS nhỏ.

**Các bước chính.**

1. Hàm gom sự kiện theo khoảng ngày (một query mỗi lớp), kèm test.
2. Hàm thuần chọn pill hiển thị cho mỗi ô (ưu tiên, cắt ở 3, đếm phần dư), kèm unit test.
3. Lưới tháng render ở server; HTMX đổi tháng với `?month=2026-12`; lớp bật bằng query param (`?layers=tracked,recommended,busy`).
4. Modal và danh sách `+N khác` qua HTMX, có nút Theo dõi và `.ics`.
5. Dưới 640px hiện agenda.
6. Cập nhật e2e.

**Rủi ro.** Tránh N+1 query. Múi giờ `Asia/Ho_Chi_Minh`. Modal truy cập được bằng bàn phím.

**Definition of Done.**

- [ ] Chuyển được tháng trước, tháng này, tháng sau.
- [ ] Mặc định không hiện "Tất cả hoạt động đã đăng"; bật lớp đó qua bộ lọc thì hiện.
- [ ] Ngày có 10 sự kiện vẫn hiện tối đa 3 pill và `+7 khác`; lưới không giãn.
- [ ] Modal mở và đóng được bằng chuột và bàn phím.
- [ ] Hiển thị đúng ở desktop và mobile 375px.
- [ ] Test xanh; luồng Google chạy ở `/calendar/settings`.

## 4. Lịch đề xuất (03/12 → 08/12)

Cột hạ tầng theo các task của kế hoạch T1.12 (Plan 1).

| Ngày | Luồng hạ tầng (M1) | Luồng tính năng |
|---|---|---|
| **Thứ Năm 03/12** | **Task 1: VPS, SSH, firewall, Docker, DNS, thử HTTPS.** Chọn nhà cung cấp và mua domain | Team duyệt plan, trả lời §5 |
| Thứ Sáu 04/12 | Task 2 (CR gộp và tài liệu), Task 3–4 (guard production, Dockerfile), bắt đầu Task 5 | Plan 2 code (M7). **Plan 3 bắt đầu (M5).** Chốt hợp đồng crawler (M9 với người làm crawler) |
| Thứ Bảy 05/12 | Task 5–6: compose, Caddy, deploy lần đầu, runbook; bắt đầu Task 7 | **Nộp xác minh Google, test OAuth bằng email trường** (M7). Plan 3 tiếp |
| Chủ Nhật 06/12 | Task 7–8: sao lưu, khôi phục thử, hardening; duyệt CR | Plan 3 xong. Plan 4A bước 1–4 (M9, M6). Vá #21 (M8) và #22 (M6) |
| Thứ Hai 07/12 | **Task 9: đóng băng buổi tối**; smoke test, thử rollback, khôi phục trên laptop dự phòng | Chỉ sửa lỗi chặn |
| **Thứ Ba 08/12** | **Go-live: sao lưu cuối, tag `v1.0`** | |
| Song song | | Plan 5 (M7 hoặc M8), không chặn deploy |
| Sau thứ Ba | Task 10 (slot crawler), Task 11 nếu còn thời gian | Plan 4B (webhook, hàng đợi, ghép crawler); #25, #27 |

## 5. Câu hỏi còn cần team chốt

Đã được chốt, **bỏ khỏi danh sách hỏi**:

- *Hosting:* một VPS (Docker Compose và Caddy). Bỏ Vercel (team, 03/12).
- *Custom domain:* bắt buộc (cho xác minh Google và đổi host sau này).
- *Đăng ký:* công khai trước; giới hạn email sinh viên là tùy chọn (T1.12 Task 11).
- *Định dạng crawler:* theo hợp đồng Plan 4B (multipart, tải ảnh lúc crawl, HMAC); chạy trên cùng VPS.
- *Mode duyệt bài ngày thứ Ba:* `admin_review` (an toàn nhất khi chưa có số liệu người dùng).
- *Hiện cảnh báo "unverified app" khi demo:* phụ thuộc kết quả test thứ Bảy, đã có phương án dự phòng.

Còn lại:

1. **Nhà cung cấp VPS, tên miền và chi phí.** Gói nào (gợi ý của M1: ít nhất 2 vCPU và 2 GB RAM, Ubuntu 24.04 LTS), mua tên miền nào (ví dụ `.id.vn`, `.io.vn`), ai thanh toán?
2. **Vận hành và sao lưu:** ai là người thứ hai có quyền SSH (không để một người là cửa vào duy nhất)? Bản sao lưu ngoài server để ở đâu (mặc định M1 giả định: `rsync` về laptop dự phòng)?
3. **Crawler Facebook:** khi nào push? (Đã chốt: chạy trên cùng VPS.) Người làm crawler đã đồng ý với hợp đồng Plan 4B và với việc chạy trong compose chưa?
4. **Admin và giảng viên:** ai là admin lúc ra mắt? Giảng viên có chấp nhận đổi spec không (bỏ localhost only, thêm vai trò admin, có thu thập Facebook, lưu tạm ảnh Facebook)?

## 6. Cách duyệt

Hai luồng chạy song song:

- **Luồng hạ tầng — làm ngay thứ Năm, không chờ CR.** Chọn VPS, mua domain, Task 1 (SSH, firewall, Docker, DNS, thử HTTPS). Các việc này không đổi code nghiệp vụ, đảo ngược được, và cho kết quả mà cả team cần biết sớm.
- **Luồng thay đổi code và spec — chờ duyệt.**
  1. Mỗi owner đọc plan mình phụ trách và comment trực tiếp trên doc này trong ngày thứ Năm.
  2. M1 tổng hợp, chốt các câu trả lời §5 vào file `05_Production_Roadmap_Plan.md`.
  3. Mở một CR gộp sửa doc 00, 02, 03; code bắt đầu từ thứ Sáu, mỗi plan một nhánh và một PR riêng.
