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

Thử trọn vòng trên máy, không cần app:

```bash
# terminal 1
python workers/facebook_crawler/fake_receiver.py
# terminal 2
INGEST_WEBHOOK_URL=http://127.0.0.1:8900/internal/ingest/facebook python workers/facebook_crawler/run.py --send-only
```

Bài đã gửi thành công được ghi vào `output/_sent.json`, nên chạy lại không gửi trùng. Muốn gửi lại từ
đầu thì xoá file đó.

## Chạy trên server Linux (không màn hình)

Server chỉ **gửi đi** tới webhook của app, không nhận kết nối nào từ ngoài: không cần IP công khai hay
mở cổng. Chromium vẫn chạy chế độ có cửa sổ, nhưng trên màn hình ảo (Xvfb). Không cần GPU. Nên dùng
Ubuntu 24.04 (Python 3.12).

**Cài một lần** (bằng user thường, không dùng root):

```bash
sudo apt update && sudo apt install -y git python3-venv xvfb x11vnc
git clone https://github.com/1am1am/Agentic-Virtual-Assistant.git && cd Agentic-Virtual-Assistant
git switch feat/facebook-crawler-worker        # khi đã gộp vào main thì bỏ dòng này
python3 -m venv .venv-bot && source .venv-bot/bin/activate
pip install -r workers/facebook_crawler/requirements.txt
python -m playwright install --with-deps chromium   # cài thêm thư viện hệ thống, sẽ hỏi sudo
cp workers/facebook_crawler/.env.example workers/facebook_crawler/.env
chmod 600 workers/facebook_crawler/.env            # rồi điền URL webhook production và secret
```

**Đăng nhập Facebook trên server.** Không chép được `fb_profile/` từ Mac sang (cookie được mã hoá
bằng keychain của máy), nên phải đăng nhập lại một lần trên server:

1. Trên server: `workers/facebook_crawler/deploy/login_vnc.sh`
2. Trên máy bạn: `ssh -L 5901:localhost:5901 <user>@<server>`
3. Mở VNC viewer (macOS: Finder → Go → Connect to Server → `vnc://localhost:5901`), đăng nhập trong
   cửa sổ Chromium, tự giải màn hình xác minh nếu có. Script tự thoát khi thấy "Dang nhap thanh cong".

VNC chỉ nghe ở localhost của server, nên chỉ vào được qua SSH tunnel ở bước 2.

**Thử một lần rồi đặt lịch:**

```bash
workers/facebook_crawler/deploy/run_daily.sh --dry-run     # cào, ghi outbox/, không gửi
cat workers/facebook_crawler/output/_cron_logs/last_status.txt
crontab -e    # dán dòng trong deploy/crontab.example, sửa đường dẫn và giờ
```

`run_daily.sh` chạy `run.py` trong `xvfb-run`, ghi log vào `output/_cron_logs/` (giữ 30 ngày), và
không cho hai lần chạy chồng nhau hoặc chạy trong lúc đang đăng nhập qua VNC. Mỗi lần chạy ghi một
dòng tóm tắt vào `output/_cron_logs/last_status.txt`. Khi dòng đó báo `CAN DANG NHAP LAI`, chạy lại
`login_vnc.sh`; lần chạy sau sẽ tự tiếp tục.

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

## Giới hạn tốc độ

Nghỉ 30–45 giây giữa hai trang, 1 giây giữa hai lần gửi. Mặc định 20 bài mỗi trang. Đừng chạy liên tục
nhiều lần trong ngày: Facebook dễ bắt xác minh hoặc khoá tài khoản.

## Rủi ro và cách dừng

- **Điều khoản Facebook:** việc cào tự động vi phạm Điều khoản dịch vụ của Facebook. Tài khoản dùng để
  cào có thể bị khoá; giao diện Facebook đổi bất cứ lúc nào làm crawler hỏng. App phải chạy bình thường
  khi không có dữ liệu Facebook. Nếu crawler bị chặn lặp lại, nên chuyển sang API chính thức (Graph API)
  hoặc dán tay.
- **Dừng ngay:** Ctrl+C trong terminal đang chạy `run.py`. Trên server: `pkill -f facebook_crawler/run.py`
  để dừng lần đang chạy, và xoá dòng trong `crontab -e` để không chạy lại.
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
| `deploy/run_daily.sh` | Chạy một lần trên server không màn hình (cron gọi file này) |
| `deploy/login_vnc.sh` | Đăng nhập Facebook trên server qua VNC và SSH tunnel |
| `deploy/crontab.example` | Dòng cron mẫu, mỗi ngày một lần |
