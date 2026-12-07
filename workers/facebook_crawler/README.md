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

## Chạy tự động mỗi ngày

Máy chạy crawler chỉ **gửi đi** tới webhook của app (Vercel hoặc server), không nhận kết nối nào từ
ngoài: không cần IP công khai hay mở cổng. Không cần GPU. Crawler **không** chạy trên Vercel.

| Cách | Hợp khi |
|---|---|
| 1. Docker (khuyên dùng) | Mọi hệ điều hành; không phải cài Python, Chromium |
| 1b. Docker trên VPS production | Cùng máy với app: gửi qua mạng nội bộ, không bị Caddy chặn `/internal*` |
| 2. Windows, không Docker | Máy Windows không muốn cài Docker Desktop |
| 3. Linux, không Docker | Server Linux không muốn cài Docker |

Cả ba cách đều cần đăng nhập Facebook **một lần trên chính máy đó**: không chép được `fb_profile/` từ
máy khác.

### Cách 1: Docker

Cần Docker Desktop (Windows, macOS) hoặc Docker Engine (Linux), và một VNC viewer để đăng nhập lần đầu
(macOS có sẵn; Windows: TightVNC Viewer hoặc RealVNC Viewer). Mọi lệnh chạy trong
`workers/facebook_crawler/`:

```bash
cp .env.example .env                 # Windows: copy .env.example .env  — rồi điền URL webhook và secret
docker compose build                 # lần đầu khoảng 5-10 phút, image khoảng 2 GB
docker compose run --rm --service-ports login
```

Lệnh cuối mở Chromium trên màn hình ảo trong container. Mở VNC viewer tới `localhost:5901`, đăng nhập
Facebook (tự giải màn hình xác minh nếu có). Container tự thoát khi thấy "Dang nhap thanh cong". Cổng
VNC chỉ mở ở `127.0.0.1` của máy, máy khác không vào được; nếu máy ở xa thì dùng
`ssh -L 5901:localhost:5901 <user>@<máy>` hoặc Remote Desktop.

Thử rồi chạy thật:

```bash
docker compose run --rm crawler --dry-run     # cào, ghi outbox, không gửi
docker compose run --rm crawler status        # dòng tóm tắt lần chạy gần nhất
docker compose run --rm crawler               # cào + gửi
```

Kết quả, log và sổ bài đã gửi nằm ở `docker-data/output/` trên máy (đã gitignore). Sửa `pages.txt` không
cần build lại. Sửa code thì chạy lại `docker compose build`. Gửi tới app chạy trên chính máy này thì
dùng `INGEST_WEBHOOK_URL=http://host.docker.internal:<cổng>/internal/ingest/facebook`.

Đặt lịch mỗi ngày:
- **Windows:** `powershell -NoProfile -ExecutionPolicy Bypass -File deploy\register_task.ps1 -Docker`
  (tạo task 07:10; đổi giờ bằng `-At 06:40`). Docker Desktop chỉ chạy khi user đã đăng nhập Windows,
  nên đừng Sign out; khoá màn hình thì vẫn chạy.
- **Linux:** `crontab -e`, thêm
  `10 7 * * * cd /đường/dẫn/workers/facebook_crawler && docker compose run --rm crawler >/dev/null 2>&1`
  (giờ theo múi giờ của server, xem `deploy/crontab.example`).

> **Cảnh báo:** `docker compose down -v` xoá volume `fb_profile`, tức là mất phiên đăng nhập Facebook.

### Cách 1b: Docker trên chính VPS production của app

Caddy trên VPS trả **404 cho mọi `/internal*` từ Internet** (`Caddyfile`: các endpoint ingest "never
reachable from the Internet"). Vì vậy crawler chạy trên cùng VPS gọi thẳng container `app` qua mạng
nội bộ của Docker, không đi qua Caddy:

```
crawler ──http──► app:8000/internal/ingest/facebook      (mạng Docker campusquest-prod_default)
```

`http` ở đây không ra Internet nên không lộ dữ liệu; webhook vẫn kiểm tra chữ ký HMAC.

**Trước khi làm:** hỏi M1. Đây là server production; Chromium cần thêm khoảng 1–2 GB RAM
(`docker-compose.vps.yml` giới hạn crawler ở 1,5 GB và 1 CPU để không ảnh hưởng app).

**Cài** (user `deploy`). Dùng **bản clone riêng**, đừng dùng `~/campusquest`: thư mục đó là bản đang
chạy production, đổi nhánh ở đó sẽ đổi luôn code của app ở lần `make prod-up` sau.

```bash
git clone https://github.com/1am1am/Agentic-Virtual-Assistant ~/crawler
cd ~/crawler && git switch feat/facebook-crawler-worker     # khi đã gộp vào main: git switch main
cd workers/facebook_crawler
docker network ls | grep campusquest-prod                   # phải thấy campusquest-prod_default
cp .env.example .env && chmod 600 .env && nano .env
alias dcc='docker compose -f docker-compose.yml -f docker-compose.vps.yml'
dcc build
```

Trong `.env`:

```
INGEST_WEBHOOK_URL=http://app:8000/internal/ingest/facebook
INGEST_WEBHOOK_SECRET=<cùng giá trị với biến secret webhook trong ~/campusquest/.env.production>
```

Tự gõ secret trong `nano`, không dán vào chat. Webhook do M9 làm (Plan 4B); trước khi có, app trả 404
và crawler báo "bi tu choi: HTTP 404", nên chỉ chạy `--dry-run`.

**Đăng nhập Facebook** (từ máy bạn mở đường hầm tới VPS, rồi mở VNC):

```bash
dcc run --rm --service-ports login                  # trên VPS, ghi lại "Mat khau VNC"
ssh -L 5901:localhost:5901 deploy@campusquest.online  # trên máy bạn, terminal khác
open vnc://localhost:5901                           # macOS; Windows dùng VNC Viewer
```

**Thử và đặt lịch:**

```bash
dcc run --rm crawler --dry-run
dcc run --rm crawler status
crontab -e
# 10 7 * * * cd /home/deploy/crawler/workers/facebook_crawler && docker compose -f docker-compose.yml -f docker-compose.vps.yml run --rm crawler >/dev/null 2>&1
```

Cập nhật crawler: `cd ~/crawler && git pull && cd workers/facebook_crawler && dcc build`. Việc này
không đụng tới app. Ngược lại, `make prod-up` của app cũng không đụng tới crawler; nếu bộ production
bị dựng lại từ đầu (`down` rồi `up`), mạng `campusquest-prod_default` được tạo lại cùng tên nên
crawler vẫn nối vào được.

### Cách 2: Windows, không Docker

Cần Python 3.12 và Git for Windows (`winget install --id Python.Python.3.12 -e` và
`winget install --id Git.Git -e`, rồi **đăng xuất và đăng nhập lại Windows** để PATH được nạp). Trong
PowerShell, ở thư mục gốc repo:

```powershell
py -3.12 -m venv .venv-bot
.\.venv-bot\Scripts\python.exe -m pip install -r workers\facebook_crawler\requirements.txt
.\.venv-bot\Scripts\python.exe -m playwright install chromium
copy workers\facebook_crawler\.env.example workers\facebook_crawler\.env
powershell -NoProfile -ExecutionPolicy Bypass -File workers\facebook_crawler\deploy\login.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File workers\facebook_crawler\deploy\run_daily.ps1 --dry-run
powershell -NoProfile -ExecutionPolicy Bypass -File workers\facebook_crawler\deploy\register_task.ps1
```

`Bypass` chỉ áp dụng cho đúng lần chạy đó, không đổi chính sách của máy. Task chạy khi user đang đăng
nhập (khoá màn hình vẫn được), vì Chromium cần màn hình nền. Tắt chế độ ngủ khi cắm điện; nếu vào bằng
Remote Desktop thì đừng thu nhỏ cửa sổ RDP lúc task đang chạy. Log và `last_status.txt` nằm ở
`output\_cron_logs\`.

### Cách 3: Linux, không Docker

Chromium chạy chế độ có cửa sổ trên màn hình ảo (Xvfb). Nên dùng Ubuntu 24.04 (Python 3.12).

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

**Đăng nhập Facebook trên server** (một lần):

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
- **Dừng ngay:** Ctrl+C trong cửa sổ đang chạy. Docker: `docker compose down` (không thêm `-v`).
  Windows: `Stop-ScheduledTask` / `Unregister-ScheduledTask -TaskName 'CampusQuest Facebook Crawler'`.
  Linux: `pkill -f facebook_crawler/run.py` và xoá dòng trong `crontab -e`.
- **Dừng hẳn:** xoá `INGEST_WEBHOOK_SECRET` trong `.env` (crawler không gửi được nữa), hoặc nhờ Tech Lead
  đổi khoá phía app. Xoá `fb_profile/` để bỏ phiên đăng nhập Facebook.
- **Bí mật:** không commit `.env`, `fb_profile/` (chứa cookie Facebook), `output/`, `outbox/`, `docker-data/`.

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
| `Dockerfile`, `docker-compose.yml`, `.dockerignore` | Chạy bằng Docker (cách 1) |
| `docker-compose.vps.yml` | Thêm vào khi chạy trên VPS production: nối mạng `campusquest-prod_default`, giới hạn RAM/CPU (cách 1b) |
| `deploy/docker_entrypoint.sh` | Điểm vào container: `crawl`, `login`, `status`, `shell` |
| `deploy/run_daily.ps1`, `deploy/login.ps1` | Chạy và đăng nhập trên Windows không Docker (cách 2) |
| `deploy/register_task.ps1` | Tạo lịch Task Scheduler (thêm `-Docker` cho cách 1) |
