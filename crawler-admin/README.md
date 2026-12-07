# Crawler Admin

Dashboard để cấu hình crawler và bấm **"Cào ngay"** (chạy lập tức, không chờ lịch).

## Chạy

```bash
pip install -r requirements.txt
export ADMIN_TOKEN=doi-mat-khau-nay             # bảo vệ API admin
export FB_PAGE_ACCESS_TOKEN=...                 # Page access token của Page nhóm quản lý
# export FB_GRAPH_VERSION=v21.0                 # tuỳ chọn, đổi theo version Graph API hiện tại
uvicorn app:app --host 127.0.0.1 --port 8000
```

Mở http://127.0.0.1:8000. Lần đầu trình duyệt sẽ hỏi admin token.

## Cách hoạt động

- **Cào ngay**: `POST /api/crawl/run` với `{"source_id": "..."}` cho 1 nguồn, hoặc `{"source_id": null}` cho tất cả nguồn đang bật. Không phụ thuộc lịch. Nguồn đang chạy thì không chạy trùng (trả 409).
- **Theo lịch**: mỗi nguồn có `schedule_minutes` (0 = chỉ chạy tay). Scheduler kiểm tra mỗi 20 giây. Có thể tắt toàn bộ lịch trong "Cấu hình chung".
- **Dữ liệu**: mỗi job ghi ra `data/<source_id>/<thời gian>-job<id>.jsonl`. Lịch sử job lưu trong `jobs.db` (SQLite), cấu hình trong `crawler_config.json`.
- **Nguồn hỗ trợ**:
  - `facebook_graph_page`: Graph API chính thức (`/{page_id}/posts`), cần token của Page mà nhóm quản lý.
  - `web`: trang web thường, luôn tôn trọng `robots.txt` và crawl-delay, chỉ đi theo link cùng domain.

## API

| Method | Path | Mô tả |
|---|---|---|
| GET | `/api/config` | Cấu hình + nguồn (kèm `running`, `next_run`) |
| PUT | `/api/settings` | Lưu cấu hình chung |
| POST / PUT / DELETE | `/api/sources[/{id}]` | Thêm / sửa / xoá nguồn |
| POST | `/api/crawl/run` | Cào ngay |
| POST | `/api/jobs/{id}/stop` | Dừng job |
| GET | `/api/jobs` | Lịch sử job |
| GET | `/api/status` | Trạng thái lịch, token, số job đang chạy |

## Thêm loại nguồn mới

Viết một hàm generator `crawl_xxx(src, settings, fetch, should_stop)` trong `core/crawlers.py`, yield từng item (dict), rồi đăng ký vào `CRAWLERS` và thêm giá trị vào `SourceType` trong `core/config_store.py`.
