# Bug bash và phân loại lỗi (T3.7)

Người phụ trách: M3 (QA Lead). Kế hoạch: `docs/planning/01_Three_Week_Execution_Plan.md` T3.7 (hai
buổi, D10–D14, mọi lỗi Blocker phải đóng trước D14). Quy tắc mức độ:
`docs/planning/03_Integration_and_Testing.md` §6.

## 1. Lịch

| Buổi | Ngày | Mục tiêu | Điều kiện để chạy |
|---|---|---|---|
| Buổi 0 (chạy thử, M3) | 25/11 | Thử bộ tài liệu này trên các phần đã nối vào ứng dụng; ghi các lỗi đầu tiên | Không cần điều kiện gì |
| Buổi 1 phần trước (M3) | 26/11 | Thử trước mọi phần đã nối (đăng ký, onboarding, hồ sơ, tracker, dashboard ĐRL); kiểm tra lại lỗi buổi 0 (`2026-11-26_session1.md`) | `main` có T1.4 và T1.8 |
| Buổi 2 phần trước (M3) | 29/11 | Thử trên `main` mới nhất các phần nối sau buổi 1 (`/notifications`, `/sources`, quy chế chính thức, form nhập tay); kiểm tra lại lỗi còn mở (`2026-11-29_session2_prerun.md`) | `main` có #35, #36, #39 |
| **Buổi 1** | D10 | Chạy toàn bộ kịch bản demo (spec §6.8.1) và checklist trên máy demo | MS4: các router đã được nối vào `create_app()` và catalog đã nối (M1 T1.4) |
| Phân loại 1 | D10, ngay sau buổi | Gắn mức độ, người sửa, hạn sửa cho từng lỗi | — |
| **Buổi 2** | D12–D13 | Kiểm tra lại lỗi đã sửa, chạy lại kịch bản, thử với dữ liệu demo đã seed | Lỗi Blocker của buổi 1 đã sửa |
| Phân loại 2 | D13 | Quyết định giữ hay bỏ: Minor sau feature freeze chỉ sửa khi rất nhỏ | — |
| Chốt | D14 | Không còn Blocker mở; M3 báo go/no-go | — |

## 2. Vai trò

- **M3:** điều phối, giữ đồng hồ, ghi `triage_log.md`, phân loại, kiểm tra lại lỗi đã sửa.
- **Mọi thành viên:** **không tự test module của mình.** Mỗi người nhận một nhóm kịch bản của
  module khác (bảng phân công ở `checklist.md`), đóng vai sinh viên thật.
- **Chủ module:** nhận lỗi, sửa theo hạn của mức độ, báo M3 kiểm tra lại.

## 3. Chuẩn bị (máy demo)

Chạy theo thứ tự:

1. `make dev`: DB Docker, migration, app ở `http://127.0.0.1:8000`.
2. Quy chế đang hoạt động: `HCMUS-DRL-2026-COMBINED`, không có banner TEST.
3. `LLM_MODE=replay` (cache đã được làm nóng) hoặc `fake`; `GOOGLE_CALENDAR_MODE=fake`. Chỉ dùng
   `real` trong một kịch bản được ghi rõ.
4. Tài khoản `sv1`–`sv4` (`seed_demo.py --base`, M1). Mỗi người dùng tài khoản được phân công.
5. Mở `/dev/llm-logs` (`SHOW_LLM_LOG_PAGE=true`) để kiểm tra không có dữ liệu cá nhân bị gửi
   cho LLM.

Không dùng dữ liệu cá nhân thật hay lịch Google thật của ai trong buổi bug bash. Nếu cần
Google, dùng tài khoản test của M7.

## 4. Mức độ (planning 03 §6)

| Mức | Khi nào | Hạn sửa | Nhãn GitHub |
|---|---|---|---|
| **Blocker** | Làm hỏng kịch bản demo (spec §6.8.1); **hoặc** lỗi dữ liệu, riêng tư, bảo mật (lộ dữ liệu người khác, gửi dữ liệu cá nhân cho LLM, XSS, prompt injection thành công, link lừa đảo) | Trong ngày | `bug`, `P0-blocker`, `module:<tên>` |
| **Major** | Kết quả P0 sai (spec §6.8.3), nhưng demo vẫn đi tiếp được | 2 ngày | `bug`, `module:<tên>` |
| **Minor** | Giao diện, chữ, trường hợp hiếm | Sau feature freeze chỉ sửa khi rất nhỏ | `bug`, `module:<tên>` |

Khi phân vân giữa hai mức, chọn mức cao hơn; M3 hạ mức lúc phân loại.

## 5. Cách báo một lỗi

Mỗi lỗi là một GitHub issue, dùng mẫu `bug_template.md` (chép vào issue), và một dòng trong
`triage_log.md`. Ghi đủ:

- **Các bước làm lại** (tài khoản, trang, dữ liệu nhập), **kết quả mong đợi** (trích spec hoặc
  module doc), **kết quả thực tế**;
- ảnh chụp màn hình, `X-Request-ID` nếu trang lỗi có hiện;
- **không** dán mật khẩu, khóa API, token, hay dữ liệu cá nhân thật vào issue.

## 6. Sau mỗi buổi

1. M3 gắn mức độ, chủ module, hạn sửa trong `triage_log.md`.
2. Lỗi có thể tự động hóa thì thêm test: E2E (`tests/e2e/`), authz, privacy, hoặc một item
   golden. Lỗi đã sửa phải có test để không quay lại.
3. M3 báo cáo ở buổi stand-up: số lỗi theo mức độ, các Blocker còn mở.
