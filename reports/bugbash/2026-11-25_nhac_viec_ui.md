# Nhắc việc giao diện trước bug bash buổi 1 (D10)

Người gửi: M3 (QA Lead) · Ngày: 25/11/2026

M3 đã chạy thử ứng dụng thật trên localhost. Hiện **9/11 liên kết trên menu trả 404**, và đăng ký
xong thì người dùng gặp ngay trang lỗi. Vì vậy chưa chạy được kịch bản demo (spec §6.8.1) từ bước 2
trở đi, và bug bash buổi 1 (D10) cũng chưa chạy được.

Tài liệu liên quan:

- Ai làm trang nào: `docs/modules/Frontend_and_User_Interface.md` §3.
- Hướng dẫn viết trang: `docs/notes/t1-7-style-guide.md`.
- Chi tiết lỗi: `reports/bugbash/2026-11-25_session0.md` và `triage_log.md` (cột `#`).

Quy tắc chung: **mỗi module tự làm trang của mình** (`app/modules/<module>/web.py` + template).
**M1** làm khung chung (layout, component dùng chung, file HTMX/Pico) và **nối router vào
`create_app()`**.

---

## M1 — Khung chung và nối vào ứng dụng (gấp nhất, chặn tất cả)

- [ ] **#11 Blocker:** thêm `app/web/static/vendor/htmx.min.js` (2.0.11) và `pico.min.css` (2.1.1)
  theo `app/web/static/vendor/README.md`, và ghi SHA-256. Hiện cả hai file trả 404: mọi trang không
  có kiểu và **mọi tương tác HTMX không chạy**. Test: `tests/contract/test_static_assets.py` (đang
  `xfail`, sẽ báo khi đã thêm file).
- [ ] **#1 Blocker:** nối catalog runtime (`catalog.service._bind_catalog_reads` /
  `_bind_catalog_mutations`) trong `create_app()`. Chưa nối thì mọi luồng đọc/ghi hoạt động báo
  `RuntimeError`. Làm cùng M6.
- [ ] **#2 Blocker:** include router của các module vào `create_app()` khi chủ module xong trang.
  Router ĐRL của **M5 đã sẵn** (`/dashboard`, `/scores`, `/target`, `/partials/drl-panel/{id}`),
  chỉ chờ include.
- [ ] **#13 Blocker (demo):** sau khi đăng ký, người dùng đang bị đưa về `/`, mà trang này báo 404.
  Đề xuất đưa người dùng mới tới `/onboarding`.
- [ ] **#12 Major:** thiếu `SECRET_KEY` thì app vẫn khởi động, nhưng mọi trang có form báo lỗi 500.
  Nên báo lỗi ngay khi khởi động, hoặc trả `degraded` ở `/health`.

## M9 — Nộp thông báo và xác nhận (bước demo 2, 3, 5, 7)

`app/modules/ingestion/web.py` và `verification/web.py` mới là khung (0 route).

- [ ] `/submit`: tab "Dán nội dung" và "Đường dẫn".
- [ ] `/submissions/{id}`: trang trạng thái nộp.
- [ ] `/confirm/{activity_id}`: **màn hình xác nhận**, tô sáng các trường chưa chắc kèm lý do.
- [ ] `/tasks`, `/reports/{task_id}`.
- [ ] Partial: `/partials/feedback/{id}`, `/partials/open-tasks`.

## M7 — Trang chủ, gợi ý, lịch (bước demo 1, 6, 7)

`recommendation/web.py` và `calendar/web.py` mới là khung.

- [ ] `/`: **trang chủ**. Thiếu trang này nên đăng ký xong người dùng gặp 404 (lỗi #13).
- [ ] `/recommendations`: danh sách gợi ý kèm lý do và badge trùng lịch.
- [ ] `/calendar`: kết nối Google (fake), danh sách khoảng bận đã nhập (chỉ giờ, không có tiêu
  đề).
- [ ] Partial: `/partials/for-me/{id}`, `/partials/add-to-calendar/{pid}`.

## M6 — Danh mục hoạt động (bước demo 4)

`catalog/web.py` đã có các hàm dựng dữ liệu cho trang (`build_catalog_list_context`,
`build_catalog_detail_context`), nhưng **chưa có route**.

- [ ] `/activities`: danh sách hoạt động, có bộ lọc và phân trang.
- [ ] `/activities/{id}`: trang chi tiết, có nhãn nguồn của từng trường và chỗ cho các partial.
- [ ] `/partials/revisions/{id}`.
- [ ] Cùng M1 nối catalog runtime (#1).

## M4 — Thông báo và quy chế (bước demo 7)

`notifications/web.py` mới là khung.

- [ ] `/notifications`: danh sách, đánh dấu đã đọc.
- [ ] `/partials/bell`.
- [ ] `/regulation`: các nhóm, điểm tối đa, quy tắc, trích dẫn; banner khi dùng quy chế TEST.

## M5 — ĐRL (bước demo 1, 8)

- [x] Router `/dashboard`, `/scores`, `/target` đã có, chờ M1 include.
- [ ] **#14:** form nhập 2 điểm nhóm và mục tiêu ở **onboarding bước 2**. Hiện chỉ có dòng chữ
  "đang được hoàn thiện". Làm cùng M8.

## M8 — Hồ sơ, onboarding, tracker (đã chạy được, còn lỗi nhỏ)

- [ ] **#16 Minor (trợ năng):** ô chọn cơ sở, hình thức, sở thích ở onboarding có tên trợ năng là
  mã thô (`nvc`, `volunteer`…), nên trình đọc màn hình đọc mã thay vì nhãn tiếng Việt.
- [ ] **#15 Minor:** gửi `kind` lịch bận không hợp lệ thì báo "Lịch bận **một lần** chưa hợp lệ"
  (sai loại).
- [ ] **#17 Minor:** lịch bận một lần trong quá khứ vẫn được nhận. Có nên chặn không?

---

## Khi nào M3 chạy lại

Khi M1 xong #1, #2, #11, #13, và từng chủ trang báo xong:

- M3 chạy lại E2E: `tests/e2e/test_mvp_script.py`. Bước nào đã có route sẽ báo XPASS, và M3 viết
  bước thật cho bước đó.
- M3 chạy lại buổi bug bash thử.

Buổi 1 chính thức là **D10**.
