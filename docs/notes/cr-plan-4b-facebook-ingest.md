# CR — Plan 4B: nhận bài Facebook từ crawler (webhook, hàng đợi, `raw_media`)

| Mục | Giá trị |
|---|---|
| Trạng thái | **Đề xuất**, chờ duyệt |
| Người đề xuất | M9 |
| Cần duyệt | **M1** (migration `0008`, `app/config.py`, `app/core/deps.py`, `app/main.py`, `app/jobs.py`), **M6** (đồng chủ `moderation/service.py`), **M2** (prompt `poster/v2`) |
| Căn cứ | `docs/planning/05_Production_Roadmap_Plan.md` Plan 4 phần B; audit 2026-12-06 §Plan 4B |
| Contract (`app/contracts/`) | **Không đổi.** `CONTRACTS_VERSION` giữ nguyên |

## 1. Thay đổi so với hợp đồng Plan 4B

| Plan 4B ghi | Bản này làm | Lý do |
|---|---|---|
| Bản thô ở trạng thái `queued` | Dùng `received`, và hàng đợi chỉ đọc dòng có `source IS NOT NULL` | Không phải sửa `RawStatus` (contract đóng băng), không đổi CHECK `status` |
| Lấy tối đa `max_items` bài một lần | Lấy **từng bài một** (`LIMIT 1 … FOR UPDATE SKIP LOCKED`), tối đa `max_items` bài mỗi lượt | Kiểm tra ngân sách thời gian trước mỗi bài, đúng ý "dừng nhận bài mới khi hết thời gian" |
| Kết quả `PENDING_REVIEW` | Pipeline chạy với `AutoPublishPolicy(min_confidence=low)`: không tạo task cho người gửi (không có người gửi). Thông báo hủy/hoãn và sự kiện đã qua bị từ chối kèm lý do. Moderation đưa bài về `pending_review` nhờ `per_source_mode.facebook` | Không có người gửi để xác nhận; admin là người duyệt |

## 2. Schema (migration `0008`, bảng của M9)

`raw_announcements` thêm cột (đều nullable trừ `attempts`; dòng text/URL/poster giữ `NULL`):

| Cột | Kiểu | Ghi chú |
|---|---|---|
| `source` | text, CHECK `IN ('facebook')` | Nguồn đẩy bài |
| `source_post_id` | text | Khóa idempotency cùng `source`; CHECK `(source IS NULL) = (source_post_id IS NULL)` |
| `source_page_id` | text | Khóa "nguồn độc lập" cho moderation (Plan 4A) |
| `claimed_at` | timestamptz | Lượt hàng đợi đang giữ dòng |
| `attempts` | int not null default 0, CHECK `>= 0` | Số lần đã nhận xử lý |

Index: unique `uq_raw_announcements_source_post (source, source_post_id) WHERE source IS NOT NULL`, và `ix_raw_announcements_source_queue (status, created_at) WHERE source IS NOT NULL AND status IN ('received','processing')`.

Bảng mới `raw_media` (M9): `id`, `raw_announcement_id` (FK `ON DELETE CASCADE`), `position` 0–3 (unique cùng raw), `mime` (jpeg/png/webp), `sha256`, `data bytea`, `created_at`.

**Ngoại lệ append-only (docs/02 §1, INV-6):** với dòng có `source`, hàng đợi được ghi `raw_text` và `content_hash` **một lần** trước khi trích xuất (chữ của bài + chữ chép từ ảnh), và ghi `claimed_at`, `attempts`. Dòng text/URL/poster không đổi gì.

## 3. Ngoại lệ có thời hạn với IO-57 ("ảnh poster không bao giờ được lưu")

- Ảnh của bài Facebook nằm trong `raw_media` **chỉ tới khi bài rời hàng đợi**: thành công, lỗi cuối cùng (hết `max_attempts`, bài quá ngắn), đều xóa ảnh trong cùng transaction.
- Lỗi tạm thời (LLM bận) giữ ảnh cho lần thử sau, tối đa `max_attempts` (3) lần, cách nhau ≥ `interval_minutes`.
- Ảnh đi tới LLM qua `app/llm/gateway.generate_structured` (purpose `poster`, `Part` nhị phân). Không có dữ liệu cá nhân nào trong lời gọi (IO-10).

## 4. Điểm vào

- `POST /internal/ingest/facebook` (Plan 4B §3a): body ≤ 4 MiB (đọc theo chunk, vượt là 413), HMAC-SHA256 toàn body ở `X-Signature: sha256=<hex>` (đúng định dạng `workers/facebook_crawler/sender.py`), khóa `INGEST_WEBHOOK_SECRET`. 401 sai chữ ký, 400 sai hợp đồng, 202 bài mới, 200 bài đã có. **Chỉ mount khi có secret**; xác thực bằng HMAC nên được miễn CSRF qua `app.state.csrf_exempt_endpoints` (cơ chế giống webhook Discord). Caddy đã chặn `/internal/*` từ Internet.
- `scripts/import_facebook.py DIR` (§3b): đọc `posts.jsonl` hoặc thư mục `outbox/` của worker (`--dry-run`), cùng kiểm tra như webhook.
- Job `process-ingest-queue` (APScheduler, mỗi `interval_minutes` = 2 phút, `max_instances=1`), chỉ chạy khi `llm_status() == "ok"`. Cấu hình ở `data/config/ingestion.yaml` → `facebook_queue`.

## 5. Moderation

`moderation/service.py` truyền `page_id=row.source_page_id` và `source_kind=row.source` vào `SourceContribution`: một page đăng lại chỉ tính một nguồn; `trusted_sources` nhận được `page_id`. Pipeline truyền `source_kind=row.source or row.input_type` để `per_source_mode.facebook` có hiệu lực.

## 6. Việc còn lại sau khi duyệt

- Cập nhật docs/02 (bảng `raw_announcements`, bảng mới `raw_media`, dòng append-only), `Module_IO_Rules.md` (ngoại lệ IO-57 trỏ về CR này), M09 §10–§12 (file mới `facebook.py`, `scripts/import_facebook.py`).
- **Báo cáo đánh giá `poster/v2`** trên 5 poster thật (AGENTS.md §4.9) trước khi bật ở production.
- Lỗi có sẵn trên `main`, ngoài phạm vi CR này: `poster.transcribe_poster_image` (luồng P1 `/submit/poster`) chỉ gửi chuỗi `[mime:N bytes]` cho LLM chứ không gửi ảnh. Đề xuất chuyển sang `transcribe_images` trong một PR riêng.
- Thử trọn luồng với 1 bài thật: crawl → `pending_review` → admin duyệt → catalog (DoD Plan 4B).
