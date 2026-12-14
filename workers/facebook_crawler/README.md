# Crawler Facebook cho CampusQuest

Worker chạy **ngoài** app CampusQuest, trên máy người làm crawler. Nó cào bài từ các fanpage trong
`pages.txt` rồi đẩy từng bài lên webhook `POST /internal/ingest/facebook` của app, theo hợp đồng
Planning 05, Plan 4B. App không bao giờ tự gọi Facebook (`facebook.com` vẫn nằm trong `unsupported_domains`).

> Đây là ngoại lệ có chủ đích với quy định "không thu thập mạng xã hội" (I-17, AGENTS.md). Phạm vi dùng:
> đồ án môn học, phi thương mại, chỉ các fanpage công khai của trường, khoa, đoàn hội. Cần CR gộp của
> Planning 05 được duyệt trước khi chạy với dữ liệu thật.

## Cài đặt

```bash
cd <repo>
python -m venv .venv-bot
source .venv-bot/bin/activate          # Windows: .venv-bot\Scripts\activate
pip install -r workers/facebook_crawler/requirements.txt
python -m playwright install chromium
cp workers/facebook_crawler/.env.example workers/facebook_crawler/.env   # rồi điền giá trị
```

Đăng nhập Facebook một lần (bằng **tài khoản phụ**, không dùng tài khoản chính):

```bash
python workers/facebook_crawler/browser_login.py
```

Nếu Facebook hiện màn hình xác minh, bạn phải tự giải trong cửa sổ trình duyệt. Phiên được lưu ở
`workers/facebook_crawler/fb_profile/` (đã gitignore). Crawler **luôn chạy có cửa sổ**: chế độ headless
khiến Facebook đăng xuất phiên.

## Chạy

| Lệnh | Việc làm |
|---|---|
| `python workers/facebook_crawler/run.py --dry-run` | Cào, rồi ghi payload ra `outbox/<post_id>/`, không gửi |
| `python workers/facebook_crawler/run.py` | Cào rồi gửi (cần `INGEST_WEBHOOK_URL`, `INGEST_WEBHOOK_SECRET`) |
| `python workers/facebook_crawler/run.py --send-only` | Chỉ gửi những bài đã cào trong `output/`, không mở trình duyệt |
| `python workers/facebook_crawler/fake_receiver.py` | Server giả ở cổng 8900 để thử khi app chưa có webhook |

Mỗi dòng trong `pages.txt` là một link, có thể kèm số bài: `https://www.facebook.com/abc | 30`.

Admin sửa danh sách fanpage trên trang `/admin/crawler` của app (thêm, xóa). App ghi thẳng vào tệp mà
crawler đọc: khi chạy app từ repo là `workers/facebook_crawler/pages.txt`; trên VPS là
`workers/facebook_crawler/docker-data/pages.txt` (app gắn thư mục `docker-data` qua
`docker-compose.prod.yml`, crawler gắn tệp qua `docker-compose.vps.yml`). Trên VPS tạo tệp đó một lần,
trước khi khởi động lại app và trước lần chạy crawler tiếp theo:

```bash
cd ~/campusquest/workers/facebook_crawler
cp pages.txt docker-data/pages.txt
sudo chown 1000:1000 docker-data docker-data/pages.txt
```

Thử trọn vòng trên máy, không cần app:

```bash
# terminal 1
python workers/facebook_crawler/fake_receiver.py
# terminal 2
INGEST_WEBHOOK_URL=http://127.0.0.1:8900/internal/ingest/facebook python workers/facebook_crawler/run.py --send-only
```

Bài đã gửi thành công được ghi vào `output/_sent.json`, nên chạy lại không gửi trùng. Muốn gửi lại từ
đầu thì xoá file đó.

## Hợp đồng gửi (Plan 4B)

- Mỗi request một bài, `multipart/form-data`: phần `meta` (JSON) và tối đa 4 phần `image0`..`image3`.
- Ảnh tải ngay lúc cào, thu nhỏ còn cạnh dài ≤ 2000 px, JPEG; tổng body ≤ 4 MB. Ảnh nhỏ hơn 200 px
  (icon, emoji) bị bỏ. Không bao giờ gửi `image_urls`.
- Header `X-Signature: sha256=<hex>`, là HMAC-SHA256 của toàn bộ body với khoá `INGEST_WEBHOOK_SECRET`.
- Gửi lại cùng `(source, post_id)` thì server trả 200 và không tạo bản ghi mới.
- 5xx, 429, lỗi mạng: thử lại 3 lần. 4xx khác: không thử lại, in lý do.

```json
{"source": "facebook", "page_id": "61583699079021", "page_name": "…", "post_id": "122157095847123302",
 "post_url": "https://www.facebook.com/…", "posted_at": null, "text": "…",
 "images": [{"part": "image0", "sha256": "…", "mime": "image/jpeg"}],
 "crawled_at": "2026-12-05T15:00:00+07:00"}
```

Những chỗ cần M9 xác nhận:
- `posted_at` luôn là `null`: scraper chưa đọc được giờ đăng một cách tin cậy.
- `post_id` lấy từ permalink (`set=pcb.<id>`, `story_fbid`, `/posts/<id>`, `fbid`). Bài không có
  permalink đọc được dùng `h_<mã băm nội dung>`, nên nếu bài bị sửa chữ thì có thể thành bài mới.
- Định dạng header chữ ký (`sha256=<hex>`).

## Giới hạn tốc độ và lịch chạy

Nghỉ 30–45 giây giữa hai trang, 1 giây giữa hai lần gửi. Mặc định 20 bài mỗi trang. Lịch khuyến nghị
trên VPS chạy 3 lần/ngày lúc **07:00, 13:00, 19:00** giờ Việt Nam (`0 0,6,12 * * *` theo giờ UTC,
đồng bộ với `run_at_hours: [7, 13, 19]` trong `data/config/sources.yaml` — xem `deploy/crontab.example`).
Đừng chạy quá dày trong ngày: Facebook dễ bắt xác minh hoặc khoá tài khoản.

## Đổi IP theo chu kỳ crawl (Proxy)

Mỗi lần chạy `run.py` (1 chu kỳ crawl trong ngày), worker tự chọn **1 proxy** cho cả chu kỳ và xoay sang
proxy tiếp theo ở chu kỳ kế tiếp (`output/_proxy_state.json`):

- **1 rotating proxy / SOCKS5 tunnel:** đặt `CRAWLER_PROXY_URL=http://user:pass@host:port` (hoặc `socks5://127.0.0.1:1080`) trong `.env`.
- **Danh sách nhiều proxy:** đặt `CRAWLER_PROXIES=url1,url2,...` trong `.env` hoặc chép `proxies.example.txt` thành `proxies.txt` (mỗi dòng 1 proxy).
- **Proxy 4G có API đổi IP:** đặt thêm `CRAWLER_PROXY_ROTATE_URL=https://...` trong `.env` để worker gọi đổi IP trước khi mở trình duyệt.
- **Lưu ý quan trọng:** ưu tiên IP Việt Nam ổn định (4G/residential/tunnel về máy nhà ở VN). Tránh nhảy IP qua nhiều quốc gia khác nhau trên cùng một `fb_profile/` vì dễ bị Facebook checkpoint. Nếu gặp `/login` hoặc `/checkpoint`, scraper sẽ dừng ngay.

## Rủi ro và cách dừng

- **Điều khoản Facebook:** việc cào tự động vi phạm Điều khoản dịch vụ của Facebook. Tài khoản dùng để
  cào có thể bị khoá; giao diện Facebook đổi bất cứ lúc nào làm crawler hỏng. App phải chạy bình thường
  khi không có dữ liệu Facebook. Nếu crawler bị chặn lặp lại, nên chuyển sang API chính thức (Graph API)
  hoặc dán tay.
- **Dừng ngay:** Ctrl+C trong terminal đang chạy `run.py`. Không có tiến trình nền nào khác.
- **Dừng hẳn:** xoá `INGEST_WEBHOOK_SECRET` trong `.env` (crawler không gửi được nữa), hoặc nhờ Tech Lead
  đổi khoá phía app. Xoá `fb_profile/` để bỏ phiên đăng nhập Facebook.
- **Bí mật:** không commit `.env`, `fb_profile/` (chứa cookie Facebook), `output/`, `outbox/`.

## Test

```bash
source .venv-bot/bin/activate
python -m pytest workers/facebook_crawler/tests -q
```

Test không mở trình duyệt và không gọi mạng ngoài (server giả chạy ở 127.0.0.1).

## Các file

| File | Vai trò |
|---|---|
| `browser_login.py` | Đăng nhập tay một lần, lưu phiên vào `fb_profile/` |
| `scrape_page_posts.py` | Cào một trang, ghi `output/<trang>/posts.json`, `page.json`, ảnh |
| `scrape_all.py` | Chỉ cào các trang trong `pages.txt` (không gửi) |
| `payload.py` | Dựng `meta`, nén ảnh theo hợp đồng |
| `sender.py` | Multipart, ký HMAC, thử lại |
| `run.py` | Cào rồi gửi, ghi sổ bài đã gửi |
| `fake_receiver.py` | Server giả để thử |
| `api_server.py` | Công cụ xem kết quả cào trên máy (không bắt buộc, không liên quan app) |
