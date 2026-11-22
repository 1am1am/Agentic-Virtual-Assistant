# Hướng dẫn làm việc theo module — CampusQuest Assistant

| Mục | Giá trị |
|---|---|
| Dành cho | Cả 9 thành viên (M1–M9). Đọc trước khi viết dòng code đầu tiên |
| Phạm vi | MVP **P0** theo `docs/00_Product_Specification.md` v1.2 |
| Phiên bản | v1.3 (14/11/2026), khớp với contract `CONTRACTS_VERSION = "1.3.1"` |
| Dựa trên | `docs/01_Architecture_Overview.md`, `docs/02_Database_Design.md`, `docs/03_API_and_Integration_Contracts.md`, `docs/handoff/Module_IO_Rules.md`, `docs/planning/*` |

> **Tóm tắt.** Repo là **một ứng dụng duy nhất** chia thành 9 module. Mỗi người sở hữu một module: một package trong `app/modules/`, các bảng của mình, template, file cấu hình và test của mình. Module chỉ nói chuyện với nhau qua `service.py`, các kiểu trong `app/contracts/`, event và job. Nếu bạn chỉ sửa trong "vùng" của mình và gọi người khác đúng chữ ký trong doc 03, code của 9 người sẽ ghép vào nhau mà không xung đột.

---

## 1. Đọc gì trước

| Thứ tự | Tài liệu | Đọc để biết |
|---|---|---|
| 1 | File này | Repo được chia thế nào, quy trình làm một task |
| 2 | `AGENTS.md` (gốc repo) | Luật bắt buộc cho bạn và AI assistant của bạn |
| 3 | `docs/03_API_and_Integration_Contracts.md` | Chữ ký hàm, DTO, event, route, mã lỗi |
| 4 | `docs/handoff/Module_IO_Rules.md` | Quy tắc input/output ở ranh giới module |
| 5 | Các bảng của bạn trong `docs/02_Database_Design.md` | Bảng bạn sở hữu |
| 6 | Module doc của bạn trong `docs/modules/` | Việc của bạn, file bạn được sửa (§10, §12) |
| 7 | `docs/planning/01_Three_Week_Execution_Plan.md` | Task ID, lịch D1–D15, mốc, phụ thuộc |
| 8 | `docs/notes/decisions.md` | Những quyết định còn mở và giả định đang dùng |

---

## 2. Cây thư mục

```
Agentic-Virtual-Assistant/
├── AGENTS.md                     # luật cho AI — NGUỒN DUY NHẤT (CLAUDE.md chỉ import file này)
├── CLAUDE.md, CHANGELOG.md, README.md, .env.example
├── pyproject.toml, Makefile, Dockerfile, docker-compose.yml, alembic.ini
├── .gitattributes, .gitignore, .pre-commit-config.yaml
├── .github/                      # CI, CODEOWNERS, PR template, issue templates, copilot-instructions.md
├── .cursor/rules/                # trỏ Cursor về AGENTS.md
├── alembic/versions/             # migration (chỉ M1 merge)
├── app/
│   ├── main.py  config.py  db.py  jobs.py
│   ├── contracts/                # kiểu dùng chung, ĐÃ FREEZE từ D3 (v1.3.1)
│   ├── core/                     # auth, CSRF, event bus, lỗi, giờ, mã hoá, urls, stubs
│   ├── llm/                      # cổng DUY NHẤT tới Gemini
│   ├── models/                   # ORM, mỗi chủ một file
│   ├── modules/
│   │   ├── quality/              # M3   L1
│   │   ├── notifications/        # M4   L1
│   │   ├── extraction/           # M2   L2
│   │   ├── calendar/             # M7   L2
│   │   ├── catalog/              # M6   L3
│   │   ├── drl/                  # M4: regulation*.py (L1) · M5: service.py + phần còn lại (L4)
│   │   ├── profile/              # M8   L4
│   │   ├── tracker/              # M8   L5
│   │   ├── ingestion/            # M9   L5
│   │   ├── verification/         # M9   L5
│   │   └── recommendation/       # M7   L6
│   └── web/
│       ├── filters.py
│       ├── templates/            # base, components/, và một thư mục cho mỗi module
│       └── static/               # css/app.css, vendor/ (htmx, pico)
├── prompts/<purpose>/vN.md       # extraction, drl_tagger, regulation_draft
├── data/
│   ├── vocab/                    # activity_fields, activity_tags, campuses, faculties, report_fields
│   ├── regulation/               # TEST_fixture.yaml, bản chính thức sau khi duyệt
│   ├── config/                   # dedup, ranking, reminders, verification, ingestion
│   ├── golden/                   # bộ dữ liệu vàng + item.schema.json (M3)
│   └── demo/inputs/              # đầu vào cho buổi demo
├── scripts/                      # load_regulation, run_eval, seed_demo, delete_user, ...
├── tests/
│   ├── conftest.py               # fixture dùng chung (M3)
│   ├── unit/<module>/            # test của từng module
│   ├── contract/                 # test giữ contract không bị lệch
│   ├── integration/  e2e/
│   └── fixtures/                 # activities, users, busy_slots, calendar, llm, contracts
├── reports/eval/                 # báo cáo đánh giá AI
└── docs/                         # toàn bộ tài liệu; docs/archive/ chứa bản cũ, không dùng nữa
```

Mỗi file `.py` có sẵn một docstring ghi **chủ sở hữu, tầng, vai trò của file** (public / private / handlers / jobs / web) và tài liệu liên quan. Mỗi template có một dòng chú thích ghi chủ sở hữu. Đọc dòng đó trước khi sửa file.

**P1 chưa có trong cây.** Khi bắt đầu P1 (chỉ sau MS3), thêm file vào đúng module của chủ sở hữu, ví dụ `ingestion/poster.py`, `profile/timetable.py`, `drl/retrieval.py`, `recommendation/interest.py`, `prompts/poster/`, `prompts/timetable/`, `prompts/change_summary/`. Mọi tính năng P1 nằm sau feature flag `FEATURE_*` (mặc định tắt).

---

## 3. Ai sở hữu cái gì

Bạn chỉ sửa trong vùng của mình. Muốn thay đổi chỗ của người khác thì mở issue hoặc nhắn chủ sở hữu.

| Thành viên | Code | Bảng (`app/models/`) | Template | Dữ liệu / cấu hình | Test |
|---|---|---|---|---|---|
| **M1** | `app/main.py`, `config.py`, `db.py`, `jobs.py`, `app/core/` (kể cả `urls.py`, `stubs.py`), `app/llm/`, `app/contracts/` (người giữ), `app/web/filters.py`, `alembic/`, file gốc repo, `AGENTS.md`, `.github/` | `base.py`, `platform.py` | `base.html`, `error.html`, `auth/`, `dev/`, `components/{flash,pagination,badge,empty_state,form_errors}` | `.env.example`, `static/`, `data/vocab/activity_fields.yaml` | `tests/unit/{core,llm}` |
| **M2** | `app/modules/extraction/` | `extraction.py` | — | `prompts/extraction/`, bản nháp `data/vocab/{campuses,faculties,activity_tags}.yaml` | `tests/unit/extraction`, `tests/fixtures/llm/extraction` |
| **M3** | `app/modules/quality/`, `scripts/{run_eval,record_llm_fixture}.py`, `scripts/seed_demo.py` (cùng M4) | — | — | `data/golden/`, `reports/eval/` | `tests/conftest.py`, `tests/fixtures/`, `tests/{integration,e2e,contract}`, `tests/unit/quality` |
| **M4** | `drl/regulation.py`, `drl/regulation_loader.py`, `app/modules/notifications/`, `scripts/{load_regulation,draft_regulation,warm_replay_cache}.py` | `regulation.py`, `notifications.py` | `drl/regulation.html`, `notifications/`, `components/bell.html` | `data/regulation/`, `prompts/regulation_draft/` | `tests/unit/notifications`, phần regulation trong `tests/unit/drl` |
| **M5** | `drl/{service,evaluation,tagger,rules_engine,explicit,scores,gain,handlers,jobs}.py` | `drl_eval.py` | `drl/dashboard.html`, `components/{drl_panel,score_form,target_form}` | `prompts/drl_tagger/` | `tests/unit/drl` |
| **M6** | `app/modules/catalog/` | `catalog.py` | `catalog/`, `components/{activity_card,field_source_label}` | `data/config/dedup.yaml` | `tests/unit/catalog` |
| **M7** | `app/modules/calendar/`, `app/modules/recommendation/`, `scripts/smoke_google_calendar.py` | `calendar.py`, `recommendation.py` | `calendar/`, `recommendation/`, `components/{for_me_box,add_to_calendar}` | `data/config/ranking.yaml`, `tests/fixtures/calendar/` | `tests/unit/{calendar,recommendation}` |
| **M8** | `app/modules/profile/`, `app/modules/tracker/` | `profile.py`, `tracker.py` | `onboarding/`, `profile/`, `tracker/`, `components/{track_button,conflict_badge}` | `data/config/reminders.yaml`, duyệt `campuses.yaml`, `faculties.yaml`, `activity_tags.yaml` | `tests/unit/{profile,tracker}`, `tests/fixtures/busy_slots.json` |
| **M9** | `app/modules/ingestion/`, `app/modules/verification/` | `ingestion.py`, `verification.py` | `ingestion/`, `verification/`, `components/{activity_form,feedback_panel,open_tasks}` | `data/config/{ingestion,verification}.yaml`, `data/vocab/report_fields.yaml` | `tests/unit/{ingestion,verification}` |

File dùng chung `drl/web.py`: route `/regulation` thuộc M4, các route còn lại thuộc M5. Hai người thống nhất trước khi cùng sửa file này.

---

## 4. Bên trong một module

Mọi module có cùng một hình dạng. Ví dụ với `catalog` (M6):

```
app/modules/catalog/
├── __init__.py
├── service.py      # CỬA DUY NHẤT: các hàm public trong doc 03 §4.4. Module khác chỉ import file này
├── dedup.py        # private: logic riêng (ưu tiên hàm thuần, dễ test)
├── merge.py        # private
├── ...             # private
├── handlers.py     # (nếu có) nhận event; đăng ký trong app/main.py
├── jobs.py         # (nếu có) việc định kỳ; đăng ký trong app/jobs.py
└── web.py          # route và partial của module
app/models/catalog.py                 # ORM các bảng của M6; chỉ M6 import
app/web/templates/catalog/            # trang của M6
data/config/dedup.yaml                # ngưỡng, trọng số: đọc từ file, không viết cứng
tests/unit/catalog/                   # test của M6
```

| File | Ai được import | Chứa gì |
|---|---|---|
| `service.py` | Module ở tầng cao hơn (§5) và mọi `web.py` | Đúng các hàm trong doc 03. Không thêm hàm public ngoài contract |
| file private | Chỉ trong cùng package | Logic. Hàm thuần nhận DTO, không nhận `Session`, không tự đọc đồng hồ |
| `handlers.py` | Chỉ `app/main.py` | Hàm nhận event: mở session riêng, idempotent, không ném lỗi ra ngoài |
| `jobs.py` | Chỉ `app/jobs.py` | Hàm `(now) -> int`: tự mở session, tự commit |
| `web.py` | Chỉ `app/main.py` | Route: đọc form thành DTO, gọi service, render template. Không có logic nghiệp vụ |

Riêng package `drl` có **hai** file cửa: `regulation.py` (M4) và `service.py` (M5).

---

## 5. Các module nói chuyện với nhau thế nào

### 5.1 Ba cách, không có cách thứ tư

| Cách | Khi nào dùng | Ví dụ |
|---|---|---|
| **Gọi hàm trong `service.py`** | Cần kết quả ngay, hoặc hai việc phải cùng thành công hay cùng thất bại | Sau mỗi lần đổi trạng thái tham gia, M8 gọi `drl.sync_participation_scores(snapshot)` của M5 trong cùng transaction |
| **Phát event** (`publish(db, event)`) | Báo cho module khác một việc đã xảy ra; module nhận tự lo phần của mình | M6 đổi giờ hoạt động → phát `ActivityChanged` → M8 gửi thông báo cho người đã lên kế hoạch |
| **Job** | Việc định kỳ hoặc chạy nền | M4 gửi thông báo đến hạn mỗi 15 phút |

Không có cách nào khác: **không query bảng của người khác**, không import ORM model hay file private của người khác. Ngoại lệ: M6 được đọc view `activity_drl_filter` của M5; `profile` và `tracker` (cùng là M8) được đọc bảng của nhau.

### 5.2 Luật tầng

```
L6  recommendation (M7)
L5  tracker (M8) · ingestion, verification (M9)
L4  drl/service (M5) · profile (M8)
L3  catalog (M6)
L2  extraction (M2) · calendar (M7)
L1  quality (M3) · drl/regulation (M4) · notifications (M4)
L0  contracts, core, llm (M1)
```

**Chỉ gọi xuống tầng thấp hơn.** Muốn báo lên tầng trên thì phát event. Ví dụ: đổi hồ sơ, lịch bận, điểm hay trạng thái tham gia thì phát `UserContextChanged` để M7 tự xoá cache gợi ý, chứ không gọi thẳng M7. File `web.py`, `scripts/` và `tests/` được gọi `service.py` của bất kỳ module nào. Không né vòng phụ thuộc bằng cách import bên trong thân hàm; nếu thấy cần, báo M1.

### 5.3 Ba luồng chính để định hướng

```
Sinh viên dán thông báo
  → M9 lưu bản gốc → M2 trích xuất → M6 kiểm tra trùng, tạo/gộp hoạt động
  → (nếu AI chưa chắc) M9 hỏi người gửi → M6 công khai
  → event ActivityPublished → M5 đánh giá ĐRL
Sinh viên mở gợi ý
  → M7 lấy hồ sơ và giờ bận (M8, trong đó có lịch Google từ M7) + điểm (M5)
    + hoạt động (M6) + hoạt động đang bị báo sai (M9) → xếp hạng
Sinh viên theo dõi
  → M8 đổi trạng thái → M5 đồng bộ sổ điểm (sync_participation_scores)
  → lời nhắc qua M4 (M4 tự tạo khoá chống trùng) → nút Google Calendar của M7
```

---

## 6. Quy trình làm một task

```
Nhận task Tx.y → tạo branch → giao bối cảnh cho AI → stub trước
→ logic thuần + unit test → service → web → integration test → PR → review → merge trong ngày
```

1. **Nhận task** trên GitHub (issue dùng template "Task"). Task ID như `T6.3` nằm trong `docs/planning/01_Three_Week_Execution_Plan.md`.
2. **Tạo branch** từ `main` mới nhất: `m<N>/<chủ-đề>`, ví dụ `m6/dedup-similarity`. Branch không sống quá 2 ngày.
3. **Giao bối cảnh cho AI assistant** theo bảng ở §9.
4. **Stub trước.** Từ D3, mọi hàm trong `service.py` đã có stub `return load_fixture(<DTO>, "<case>")`. Khi thay stub bằng code thật, **giữ nguyên chữ ký**.
5. **Viết logic thuần trước** (không DB, không mạng) kèm unit test trong `tests/unit/<module>/`.
6. **Nối vào `service.py`**: truy vấn bảng của mình, gọi module khác qua `service.py` của họ, không tự commit (trừ hàm doc 03 ghi `commits`).
7. **Làm trang** trong `web.py` và `templates/<module>/` theo `docs/modules/Frontend_and_User_Interface.md`.
8. **Viết integration test** nếu thay đổi chạm tới module khác (người phụ trách từng điểm nối ở `docs/planning/03_Integration_and_Testing.md` §5).
9. **Chạy `uv run ruff check .`, `uv run ruff format --check .` và `uv run pytest`** (hoặc `make lint` và `make test`), mở PR theo template, ≤ 400 dòng (không tính fixture).
10. **Review và merge** theo §11. Không để `main` đỏ: người làm vỡ sửa hoặc revert trong 1 giờ.

---

## 7. Contract, schema và thay đổi dùng chung

| Muốn thay đổi | Làm thế nào | Ai duyệt |
|---|---|---|
| DTO, enum, event, chữ ký hàm public (`app/contracts/`, doc 03) | Mở issue bằng template "Contract change". PR chỉ chạm `app/contracts/`, doc 03 (và migration nếu cần), tăng `CONTRACTS_VERSION`, ghi `CHANGELOG.md` | M1 + chủ các module dùng kiểu đó. Sau D3, thay đổi chỉ thêm (additive) thì M1 tự duyệt; sau D7, thay đổi phá vỡ cần cả nhóm quyết trong stand-up |
| Bảng của mình | Revision Alembic tên `YYYYMMDD_<module>_<thay-đổi>` | M1 review và merge (chỉ M1 merge migration) |
| Bảng của người khác | Không được. Nhờ chủ bảng | — |
| Prompt | Thêm file phiên bản mới `prompts/<purpose>/vN+1.md`, chạy `run_eval.py`, đính kèm báo cáo vào PR | Chủ prompt + M3 |
| Ngưỡng, trọng số, từ vựng | Sửa file trong `data/` của mình, ghi lý do trong PR | Chủ file |
| Quy định ĐRL | Chỉ M4 kích hoạt, sau khi M5 cùng ký duyệt từng luật | M4 + M5 |
| CSS chung, `base.html`, component của người khác | Nhờ M1 hoặc chủ component | M1 / chủ |
| Luật cho AI | Chỉ sửa `AGENTS.md` | M1 |
| Thêm thư viện | Hỏi M1 trước | M1 |

Khi doc 03, doc 02 và module doc mâu thuẫn nhau: **dừng lại, báo M1**. Không tự chọn một bên.

---

## 8. Chạy dự án trên máy (kể cả Windows)

**Vì sao có Docker:** khi phát triển, Docker **chỉ chạy database** (PostgreSQL 16 + pgvector, rất khó cài trực tiếp trên Windows). Web chạy thẳng trên máy bạn, sửa code là trang tự cập nhật. Chỉ laptop demo mới chạy cả web lẫn database trong Docker.

**Cài một lần:** Git, Docker Desktop (Windows: bật **WSL 2**), [uv](https://docs.astral.sh/uv/) (tự cài Python 3.12 cho dự án).

**Hằng ngày** (PowerShell, macOS hay Linux đều được, không cần `make`):

```bash
docker compose up -d --wait db             # bật database, chờ đến khi sẵn sàng
uv sync                                    # cài/cập nhật thư viện theo uv.lock
uv run alembic upgrade head                # tạo/cập nhật bảng
uv run uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000
```

Mở `http://localhost:8000` (luôn dùng "localhost", không dùng 127.0.0.1). Lần đầu nhớ copy `.env.example` thành `.env`. Chi tiết và các lệnh `make` tắt (cho ai có Git Bash/WSL): `docs/planning/04_Local_Runtime_and_Demonstration.md` §2. Kiểm tra: `http://localhost:8000/health` phải trả `"db": "ok"`. Cài một lần: `uv run pre-commit install` (ruff + quét secret trước mỗi commit).

Lưu ý sau T1.1:

- **Thêm thư viện:** không tự chạy `uv add`. Nhắn M1; chỉ M1 sửa `pyproject.toml` và `uv.lock`. Sau khi `git pull`, chạy lại `uv sync`.
- **`.env`:** `DATABASE_URL` phải bắt đầu bằng `postgresql+psycopg://` (nếu `.env` cũ, copy lại từ `.env.example`). Nếu cổng 5432 đã bị chiếm, đặt `DB_PORT` **và** cổng trong `DATABASE_URL`.
- **Test:** thư mục test không cần `__init__.py` và tên file test không cần duy nhất (pytest chạy với `--import-mode=importlib`).
- **ruff** không format file `.md` (tài liệu cố ý giữ code rút gọn).
- **`/health`** trả 200 khi database sẵn sàng, 503 với `"db": "error"` khi không kết nối được.

| Bạn cần | Dùng tạm khi module khác chưa xong |
|---|---|
| Hàm của module khác | Stub của họ (có từ D3), trả dữ liệu từ `tests/fixtures/contracts/` |
| Gemini | `LLM_MODE=fake` (mặc định khi phát triển); `replay` cho demo offline |
| Google Calendar | `GOOGLE_CALENDAR_MODE=fake`, dữ liệu ở `tests/fixtures/calendar/default.json` |
| Quy định ĐRL chính thức | `data/regulation/TEST_fixture.yaml` (có banner "Dữ liệu quy định thử nghiệm") |
| Đồng hồ | `freeze_now("2026-11-12T09:00:00+07:00")` trong test |

Bảng "Needs / From / When / If late" trong §6 của mỗi module doc ghi rõ bạn chờ ai và làm gì nếu họ trễ. Bị chặn quá 4 giờ làm việc thì tag M1.

---

## 9. Làm việc với AI coding assistant

Mọi công cụ AI (Claude Code, Codex, Cursor, Copilot) đều đọc cùng một luật: `AGENTS.md`. Ngoài ra **chỉ đưa cho AI đúng các phần của module mình** theo bảng dưới, không cần đưa cả tài liệu dài.

| Module | `Module_IO_Rules.md` | Doc 03 | Bảng trong doc 02 | Đọc thêm |
|---|---|---|---|---|
| M1 | §1–§9, §10.1, §11–§17 | §1–§3, §4.1, §6, §9, §10 | §4.1 | `modules/Frontend_and_User_Interface.md` |
| M2 | §1–§9, §10.2, §11 | §2, §3.1–§3.2, §4.3, §6 | §4.3 | Spec §6.5.3, §6.6.2–§6.6.3 |
| M3 | §1–§9, §10.3, §11, §13, §17 | §3, §4.12 | — | Spec §6.8 |
| M4 | §1–§9, §10.4 | §3.6, §3.10, §4.6, §5 | §4.5 | Spec §6.6.6, §6.6.11 |
| M5 | §1–§9, §10.5, §11 | §3.6, §4.7, §5 | §4.6 | Spec §6.6.6–§6.6.8 |
| M6 | §1–§9, §10.6, §11 | §3.4, §4.4, §5 | §4.4, §9 | Spec §6.6.4–§6.6.5 |
| M7 | §1–§9, §10.7, §11 | §3.8–§3.9, §4.9–§4.10, §7 | §4.7 | Spec §6.6.7, §6.6.10 |
| M8 | §1–§9, §10.8 | §3.7, §3.10, §4.8, §4.11, §5 | §4.8 | Spec §6.6.7, §6.6.9, §6.6.11 |
| M9 | §1–§9, §10.9, §11 | §3.3, §3.5, §4.2, §4.5, §5 | §4.2 | Spec §6.6.1–§6.6.3, §6.6.5 |

Cộng thêm module doc của bạn (`docs/modules/Mxx_...md`) và task ID. Prompt khởi động có sẵn ở `AGENTS.md` §8.

| Nên | Không được |
|---|---|
| Yêu cầu AI liệt kê file sẽ sửa trước khi viết code, đối chiếu với §12 module doc | Để AI sửa `app/contracts/`, migration hay module của người khác |
| Yêu cầu AI viết test cho mọi logic thuần | Dán Gemini key, OAuth secret, `.env`, dữ liệu sinh viên thật, dữ liệu lịch thật vào AI |
| Tự chạy và đọc từng dòng AI viết; bạn phải giải thích được mọi dòng khi review | Chấp nhận lời gọi thư viện lạ mà không kiểm tra với tài liệu chính thức |
| Khi AI nói "cần đổi contract", dừng lại và mở issue "Contract change" | Để AI "tạm" import file private hay query bảng của module khác cho chạy được |
| Ghi trong PR đã dùng AI nào, cho việc gì | Để AI gửi dữ liệu cá nhân hay dữ liệu lịch vào prompt Gemini |

---

## 10. Test

| Loại | Đặt ở | Ai viết | Chạy |
|---|---|---|---|
| Unit (hàm thuần và có DB) | `tests/unit/<module>/` | Chủ module | Mỗi PR |
| Contract (chữ ký, tầng, fixture, từ vựng, event, enum) | `tests/contract/` | M3 + M1 | Mỗi PR từ D3 |
| Tích hợp giữa module (LLM fake, Google fake) | `tests/integration/` | M3 + người phụ trách điểm nối | Mỗi PR từ D7 |
| Phân quyền (user B mở dữ liệu của A → 404) | `tests/integration/test_authz.py` | M3, M1; mỗi chủ thêm route của mình | Mỗi PR từ D7 |
| Quyền riêng tư (không dữ liệu cá nhân trong payload LLM) | `tests/integration/` | M3 | Mỗi PR từ D7 |
| E2E kịch bản MVP | `tests/e2e/` | M3 | Trên `main`, và chạy tay trên laptop demo ở mỗi mốc |
| Chất lượng AI | `scripts/run_eval.py` → `reports/eval/` | M3 + M2, M5, M6 | Mỗi phiên bản prompt |

Mục tiêu: các module tất định (deterministic) đạt ≥ 80% dòng được test.

---

## 11. Git và review

| Chủ đề | Quy định |
|---|---|
| `main` | Chỉ nhận thay đổi qua PR, cần ≥ 1 người duyệt, không force-push. Nếu GitHub không bật được branch protection (repo private, gói Free) thì tuân thủ thủ công: chỉ merge khi `Lint`, `Tests`, `Secret scan` đều xanh |
| Branch | `m<N>/<chủ-đề>`, tạo từ `main` mới nhất, sống ≤ 2 ngày; mỗi ngày `git fetch origin && git rebase origin/main` |
| Commit | Conventional Commits: `type(scope): Tx.y mô tả`, ví dụ `feat(catalog): T6.3 add date compatibility score`. `type`: `feat`, `fix`, `test`, `docs`, `refactor`, `chore`. `scope`: tên package của module (`catalog`, `tracker`, ...), hoặc `docs` / `repo` |
| PR | ≤ 400 dòng (không tính fixture); điền đủ template trong `.github/pull_request_template.md` |
| Review | ≥ 1 người duyệt trong 4 giờ làm việc; CODEOWNERS bắt buộc với `app/contracts/`, `alembic/`, `app/llm/`, `app/modules/calendar/`, `prompts/extraction/`, `data/regulation/` |
| CI | `ruff check`, `ruff format --check`, `pytest` (unit + contract + integration với Postgres), coverage, quét secret (gitleaks). 3 check bắt buộc trên `main`: `Lint`, `Tests`, `Secret scan` |
| Merge | **Squash and merge** sau khi CI xanh; tác giả tự merge (riêng migration do M1 merge) |
| Label | `P0-blocker`, `bug`, `contract-change`, `regulation`, `oauth`, `task`, `module:<tên>` |
| Secret | Không bao giờ commit `.env`; secret chia sẻ qua password manager |
| Xuống dòng | `.gitattributes` ép LF cho mọi file văn bản; không cần chỉnh `core.autocrlf` |

```bash
git checkout main && git pull
git checkout -b m6/dedup-similarity
# ... code, commit ...
git push -u origin m6/dedup-similarity       # rồi mở PR trên GitHub
```

---

## 12. Nhịp làm việc

| Khi nào | Việc |
|---|---|
| Hằng ngày, 15 phút | Stand-up: hôm qua / hôm nay / bị chặn / yêu cầu đổi contract |
| Trước 18:00 | Merge các PR nhỏ đã xong; không để `main` đỏ |
| Hằng ngày | Review ít nhất 1 PR của người khác |
| D3, D5, D7, D10, D13 | Rà soát mốc trên laptop demo |

Lịch ngày cụ thể (D1 giả định là thứ Hai 16/11/2026, xác nhận ở buổi kickoff) nằm trong `docs/planning/01_Three_Week_Execution_Plan.md` §1.1.

| Mốc | Ngày | Điều kiện |
|---|---|---|
| MS1 | D3 | Contracts freeze, migration đầu tiên, mọi `service.py` có stub hợp lệ |
| MS2 | D5 | Walking skeleton chạy trên laptop demo |
| MS3 | D7 | **MVP checkpoint**: kịch bản spec §6.8.1 bước 1–8 |
| MS4 | D10 | Toàn bộ P0 đạt nghiệm thu; P1 sau feature flag |
| MS5 | D13 | **Feature freeze** |
| MS7 | D15 | Demo cuối |

---

## 13. Mở rộng mà không phá vỡ

| Muốn thêm | Làm ở đâu | Cần duyệt gì |
|---|---|---|
| Logic mới trong module | File private mới trong package của bạn | Review thường |
| Hàm public mới | Doc 03 + `service.py` | Contract change (§7) |
| Trang hoặc partial mới | `web.py` + `templates/<module>/` của bạn; partial dạng `/partials/<tên>/{id}` | Route mới phải có trong doc 03 §8 |
| Bảng hoặc cột mới | `app/models/<file của bạn>.py` + migration | M1 |
| Event mới | `app/contracts/events.py` + doc 03 §5 | Contract change |
| Ngưỡng hoặc cấu hình mới | File YAML của bạn trong `data/config/` | Không cần |
| Tính năng P1 | File mới trong module của chủ sở hữu, sau flag `FEATURE_*` | Chỉ sau MS3, và chỉ khi P0 của bạn đã đạt |
| Module mới (hiếm) | Package mới trong `app/modules/` theo hình dạng ở §4; xác định tầng; thêm bảng sở hữu vào doc 02 §2 | Cả nhóm quyết; M1 cập nhật doc 01 và `Module_IO_Rules.md` §2 |

---

## 14. Tình huống thường gặp

**Tôi cần dữ liệu trong bảng của module khác.**
Gọi hàm trong `service.py` của họ. Nếu chưa có hàm phù hợp, mở issue "Contract change". Không query thẳng.

**Hàm của người khác vẫn đang là stub.**
Code theo chữ ký và dữ liệu mẫu. Khi họ thay stub bằng code thật, chữ ký không đổi nên code của bạn vẫn chạy.

**Tôi cần báo cho module ở tầng trên rằng có gì đó vừa thay đổi.**
Phát event có sẵn trong doc 03 §5 (thường là `UserContextChanged`). Nếu không có event phù hợp, mở contract change.

**Hai việc phải cùng thành công hoặc cùng thất bại.**
Gọi hàm trực tiếp trong cùng transaction, không dùng event.

**Test của tôi đỏ vì module khác đổi hành vi.**
Kiểm tra chữ ký và DTO có đổi không (test trong `tests/contract/` sẽ báo). Nếu có, đó là vi phạm contract: báo M1 trong ngày. Nếu không, trao đổi với chủ module; module doc quyết định, rồi đến spec §6.6, cuối cùng M1 quyết.

**AI muốn sửa file ngoài vùng của tôi.**
Từ chối, ghi lại thay đổi cần làm và gửi cho chủ file.

**Tôi không chắc một giá trị là gì.**
Trả về `None`. Không trả `""`, `0` hay giá trị đoán.
