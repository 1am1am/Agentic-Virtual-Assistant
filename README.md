# CampusQuest Assistant

Ứng dụng chạy trên máy cá nhân cho sinh viên HCMUS. Bạn có thể gửi thông báo hoạt động, kiểm tra thông tin trích xuất, tìm hoạt động phù hợp với mục tiêu Điểm Rèn Luyện (ĐRL) và xem xung đột lịch.

## Chạy lần đầu

Cần **Git**, [uv](https://docs.astral.sh/uv/) và Docker có lệnh `docker compose`. Docker chạy PostgreSQL, còn uv cài Python 3.12 và các thư viện trong `uv.lock` để chạy ứng dụng. Trên Windows, chọn PowerShell **hoặc** WSL cho cả quá trình cài và chạy ứng dụng. Nếu chạy ứng dụng ở hai môi trường, dùng hai bản clone để mỗi môi trường có `.venv` riêng.

### Windows PowerShell

Mở Docker Desktop và đợi Docker khởi động. Sau đó chạy trong PowerShell.

```powershell
git clone https://github.com/1am1am/Agentic-Virtual-Assistant.git
Set-Location Agentic-Virtual-Assistant
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item .env.example .env }
uv sync --locked
```

Nếu đã clone repo, mở thư mục gốc đang dùng và chạy `git pull --ff-only` trên nhánh muốn chạy. Sau đó chạy lại `uv sync --locked`.

### WSL

Mở terminal của distro Linux, chẳng hạn Ubuntu. Dùng Docker Desktop với WSL integration cho distro đó, hoặc Docker Engine đã cài sẵn trong distro. Kiểm tra `docker compose version` và `docker info` trong WSL. Với Docker Engine quản lý bằng systemd, chạy `sudo systemctl start docker` nếu dịch vụ chưa chạy.

Chạy khối lệnh Linux bên dưới từ thư mục Linux, chẳng hạn `~/Projects`. Nếu mở trình duyệt trên Windows, dùng địa chỉ `http://localhost:8000` như trên Linux.

### Linux

Cài Docker Engine cùng Compose plugin hoặc dùng Docker Desktop. Tài khoản của bạn cần chạy được `docker info`. Các lệnh sau dùng trong terminal Linux hoặc WSL.

```bash
git clone https://github.com/1am1am/Agentic-Virtual-Assistant.git
cd Agentic-Virtual-Assistant
[ -f .env ] || cp .env.example .env
uv sync --locked
```

### Cấu hình ứng dụng

Chạy lệnh sau trên terminal của bạn để tạo một giá trị riêng cho `SECRET_KEY`. Điền giá trị vào file `.env` của bản clone và giữ lại cho các lần chạy sau. Cấu hình tối thiểu cần một khóa dài từ 16 ký tự.

```shell
uv run --locked python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Giữ `APP_ENV=development`, `LLM_MODE=fake` và `GOOGLE_CALENDAR_MODE=fake` để chạy thử với dữ liệu giả lập. File `.env` chứa cấu hình riêng của máy. Giữ file và các khóa trên máy của bạn.

### Khởi động cơ sở dữ liệu và tạo bảng

Chạy từ thư mục chứa `docker-compose.yml`. Chờ bước Docker báo database `healthy` rồi mới chạy migration. Với cấu hình mới tạo từ `.env.example`, database có tên `campusquest`.

```shell
docker compose up -d --wait db
```

**Nếu PowerShell dùng Docker cài riêng trong WSL**, thay dòng Docker bằng lệnh dưới đây. Chạy Alembic và ứng dụng trong PowerShell như bình thường. Thay `Ubuntu-24.04` bằng tên distro từ `wsl --list --verbose`.

```powershell
wsl -d Ubuntu-24.04 -- sudo systemctl start docker
wsl -d Ubuntu-24.04 -- docker compose up -d --wait db
```

**Nếu cần database demo riêng**, ví dụ khi đã có dữ liệu phát triển trong `campusquest`, chạy `docker compose exec -T db createdb -U campusquest cq_ui_demo` một lần. Đổi tên database ở cuối `DATABASE_URL` trong `.env` thành `cq_ui_demo`. Các bước sau dùng cấu hình này. Biến môi trường `DATABASE_URL` trong terminal được ưu tiên hơn file `.env`.

Tạo hoặc cập nhật bảng sau khi đã chọn database.

```shell
uv run --locked alembic upgrade head
```

### Quy chế ĐRL chính thức và dữ liệu mẫu

Sau khi migration thành công, nạp **quy chế ĐRL chính thức** của HCMUS cùng tài khoản và hoạt động mẫu. Ở bước tạo tài khoản (`--base`), nhập mật khẩu demo dài ít nhất 12 ký tự khi được hỏi.

```shell
uv run --locked python -m scripts.load_regulation data/regulation/hcmus_drl_tt40_2026.yaml --activate --approved-by "M4,M5"
uv run --locked python -m scripts.seed_demo --base
uv run --locked python -m scripts.seed_demo --activities
```

- `data/regulation/hcmus_drl_tt40_2026.yaml` là quy chế chính thức (`HCMUS-DRL-2026-COMBINED`, 5 nhóm `C1`–`C5`, 29 quy tắc, đã được M4 và M5 đồng duyệt trong [`tt40_2026_rule_checklist.md`](data/regulation/tt40_2026_rule_checklist.md)).
- Nếu database trước đó đang kích hoạt bản thử nghiệm `TEST_fixture.yaml`, chỉ cần chạy lại đúng lệnh `load_regulation` với `hcmus_drl_tt40_2026.yaml` ở trên (không cần xóa database): hệ thống sẽ tự lưu trữ (`archived`) bản cũ, tắt banner thử nghiệm và đánh giá lại điểm ĐRL theo quy chế chính thức.
- Chỉ dùng quy chế thử nghiệm `TEST_fixture.yaml` khi cần test dữ liệu giả lập lúc phát triển (`uv run --locked python -m scripts.load_regulation data/regulation/TEST_fixture.yaml --activate --approved-by TEST`). Khi chạy chế độ demo (`APP_ENV=demo`), giữ `ALLOW_TEST_REGULATION=false` trong `.env`.
- Chạy lại `--base` sẽ giữ nguyên mật khẩu của những tài khoản đã có. Nếu bạn muốn tự tạo tài khoản, dùng [trang đăng ký](http://localhost:8000/register).

## Mở ứng dụng và xem log

Chạy lệnh tương ứng từ thư mục gốc. Terminal hiển thị log backend và ghi đồng thời vào `campusquest-backend.log` trong thư mục tạm, bao gồm access log và traceback.

**Windows PowerShell**

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONUNBUFFERED = '1'
$logPath = Join-Path $env:TEMP 'campusquest-backend.log'
uv run --locked uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000 --access-log --no-use-colors 2>&1 |
    Tee-Object -FilePath $logPath
```

Ở cửa sổ PowerShell khác, chạy `Get-Content -LiteralPath "$env:TEMP/campusquest-backend.log" -Wait` để đọc và theo dõi log.

**Linux và WSL**

```bash
PYTHONUNBUFFERED=1 uv run --locked uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000 --access-log --no-use-colors 2>&1 |
    tee "${TMPDIR:-/tmp}/campusquest-backend.log"
```

Ở terminal khác, chạy `tail -n +1 -f "${TMPDIR:-/tmp}/campusquest-backend.log"` để đọc và theo dõi log.

1. Mở [health](http://localhost:8000/health) và kiểm tra `"db": "ok"`.
2. Vào [đăng nhập](http://localhost:8000/login). Nếu đã seed, dùng `sv1@campusquest.test` và mật khẩu demo đã chọn.
3. Vào [Lịch](http://localhost:8000/calendar) để thử kết nối, đồng bộ hoặc ngắt kết nối với dữ liệu lịch giả lập.

Nếu dùng cổng web khác, đổi `--port` và `PUBLIC_BASE_URL` cùng nhau. Ví dụ cổng `8020` dùng `PUBLIC_BASE_URL=http://localhost:8020`.

### Dùng Gemini và Google Calendar thật

- **Gemini** dùng `LLM_MODE=real` và `GEMINI_API_KEY` trong `.env`. Tuỳ cấu hình nhóm, điền thêm tên model nếu cần.
- **Google Calendar** dùng `GOOGLE_CALENDAR_MODE=real`, `FEATURE_GOOGLE_CALENDAR=true`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` và `CALENDAR_TOKEN_KEY` (khóa Fernet). Điền `GOOGLE_OAUTH_REDIRECT_URI=http://localhost:8000/calendar/oauth/callback` và đăng ký đúng URL đó trên OAuth client. Nếu chạy trên cổng khác, sửa cả hai nơi. Các trường cấu hình và lệnh tạo khóa Fernet có trong [`.env.example`](.env.example). Tính năng tự đồng bộ lịch (Plan 6) cần thêm scope `https://www.googleapis.com/auth/calendar.app.created` trên màn hình đồng ý OAuth; đây là scope nhạy cảm nên khi chạy production cần Google xác minh ứng dụng, còn ở chế độ testing chỉ cần thêm tài khoản test.
- Khởi động lại ứng dụng sau khi đổi `.env`. Kiểm tra `llm_mode` và `calendar_mode` ở [health](http://localhost:8000/health).

### Khi gặp lỗi

| Dấu hiệu | Cách kiểm tra |
| --- | --- |
| `ConnectionTimeout` hoặc `"db": "error"` | Chạy `docker compose ps db` và `docker compose logs --tail 100 db`. Nếu Docker chạy trong WSL, gọi các lệnh này từ chính distro đó. Kiểm tra Docker còn chạy và database đang `healthy`. |
| PostgreSQL báo không tìm thấy database | Kiểm tra tên ở cuối `DATABASE_URL`. Tạo database demo nếu dùng tên riêng rồi chạy Alembic. |
| Cổng 5432 đã được dùng | Chọn cổng khác trong `DB_PORT`, rồi dùng cùng cổng đó trong `DATABASE_URL`. Chạy lại `docker compose up -d --wait db`. |
| App báo thiếu bảng hoặc báo sai phiên bản schema | Chạy lại `uv run --locked alembic upgrade head` từ đúng thư mục và đúng cấu hình database. |
| `redirect_uri_mismatch` | Kiểm tra URL trong OAuth client và `GOOGLE_OAUTH_REDIRECT_URI` giống hệt địa chỉ callback đang dùng, gồm hostname, cổng và đường dẫn. |

Dừng ứng dụng bằng **Ctrl+C**. Dùng `docker compose stop db` khi muốn dừng PostgreSQL và giữ dữ liệu cho lần chạy sau.

## Kiểm thử và tài liệu nhóm

| Việc cần làm | Lệnh hoặc tài liệu |
| --- | --- |
| Kiểm tra mã nguồn | `uv run --locked ruff check .` và `uv run --locked ruff format --check .` |
| Chạy test | Khởi động PostgreSQL rồi chạy `uv run --locked pytest`. Bộ test tích hợp dùng database tạm. |
| Chạy đánh giá AI | `uv run --locked python scripts/run_eval.py --suite dedup`. Các suite khác gồm `extraction` và `drl`. Xem [hướng dẫn đánh giá](reports/eval/README.md). |
| Chạy app trong Docker trên laptop demo hoặc máy dự phòng | Xem [checklist laptop demo](docs/notes/t1-8-demo-laptop.md) để cài đặt, nạp dữ liệu, sao lưu và phục hồi. |
| Quy trình làm việc và kiến trúc | [Hướng dẫn làm việc theo module](docs/Module_Workflow_Guide.md) · [Quy tắc cho trợ lý lập trình](AGENTS.md) · [Tài liệu dự án](docs/README.md) · [Nhật ký thay đổi](CHANGELOG.md) |
