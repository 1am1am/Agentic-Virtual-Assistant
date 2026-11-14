# Hướng dẫn làm việc theo module — CampusQuest Assistant

| Mục | Giá trị |
|---|---|
| Dành cho | Cả 9 thành viên (M1–M9). Đọc trước khi viết dòng code đầu tiên |
| Phạm vi | MVP **P0** theo `00_Product_Specification.md` v1.2 |
| Dựa trên | `01_Architecture_Overview.md`, `02_Database_Design.md`, `03_API_and_Integration_Contracts.md`, `planning/02` và `planning/03` |
| Lưu ý đường dẫn | Các tài liệu viết `docs/...`. Trong repo này, thư mục đó là **`rules/`** |

> **Tóm tắt.** Repo là **một ứng dụng duy nhất** chia thành 9 module. Mỗi người sở hữu một module: một package trong `app/modules/`, các bảng của mình, template của mình, file cấu hình của mình và test của mình. Module chỉ nói chuyện với nhau qua `service.py`, các kiểu trong `app/contracts/`, event và job. Nếu bạn chỉ sửa trong "vùng" của mình và gọi người khác đúng chữ ký trong doc 03, code của 9 người sẽ ghép vào nhau mà không xung đột.

---

## 1. Đọc gì trước

| Thứ tự | Tài liệu | Đọc để biết |
|---|---|---|
| 1 | File này | Repo được chia thế nào, quy trình làm một task |
| 2 | `AGENTS.md` (gốc repo) | Luật bắt buộc cho bạn và AI assistant của bạn |
| 3 | `rules/03_API_and_Integration_Contracts.md` | Chữ ký hàm, DTO, event, route, mã lỗi |
| 4 | `rules/handoff/Module_IO_Rules.md` | Quy tắc input/output ở ranh giới module |
| 5 | Các bảng của bạn trong `rules/02_Database_Design.md` | Bảng bạn sở hữu |
| 6 | Module doc của bạn trong `rules/modules/` | Việc của bạn, file bạn được sửa (§10, §12) |
| 7 | `rules/planning/01_Three_Week_Execution_Plan.md` | Task ID, mốc, phụ thuộc |

---

## 2. Cây thư mục

```
Agentic-Virtual-Assistant/
├── AGENTS.md, CLAUDE.md          # bản sao rules/handoff/AI_Coding_Ground_Rules.md
├── README.md, .env.example, pyproject.toml, Makefile, Dockerfile, docker-compose.yml
├── alembic.ini, .pre-commit-config.yaml
├── .github/                      # CI, CODEOWNERS, PR template
├── alembic/versions/             # migration (chỉ M1 merge)
├── app/
│   ├── main.py  config.py  db.py  jobs.py
│   ├── contracts/                # kiểu dùng chung, ĐÃ FREEZE từ D3
│   ├── core/                     # auth, CSRF, event bus, lỗi, giờ, mã hoá
│   ├── llm/                      # cổng DUY NHẤT tới Gemini
│   ├── models/                   # ORM, mỗi chủ một file
│   ├── modules/
│   │   ├── quality/              # M3   L1
│   │   ├── notifications/        # M4   L1
│   │   ├── extraction/           # M2   L2
│   │   ├── calendar/             # M7   L2
│   │   ├── catalog/              # M6   L3
│   │   ├── drl/                  # M4 (regulation*.py, L1) + M5 (phần còn lại, L4)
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
│   ├── vocab/                    # campuses, faculties, activity_tags, report_fields
│   ├── regulation/               # TEST_fixture.yaml, bản chính thức sau khi duyệt
│   ├── config/                   # dedup, ranking, reminders, verification, ingestion
│   ├── golden/                   # bộ dữ liệu vàng (M3)
│   └── demo/inputs/              # đầu vào cho buổi demo
├── scripts/                      # load_regulation, run_eval, seed_demo, delete_user, ...
├── tests/
│   ├── conftest.py               # fixture dùng chung (M3)
│   ├── unit/<module>/            # test của từng module
│   ├── integration/  e2e/
│   └── fixtures/                 # activities, users, busy_slots, calendar, llm
├── reports/eval/                 # báo cáo đánh giá AI
└── rules/                        # toàn bộ tài liệu (= docs/)
```

Mỗi file `.py` có sẵn một docstring ghi **chủ sở hữu, tầng, vai trò của file** (public / private / handlers / jobs / web) và tài liệu liên quan. Mỗi template có một dòng chú thích ghi chủ sở hữu. Đọc dòng đó trước khi sửa file.

**P1 chưa có trong cây.** Khi bắt đầu P1 (chỉ sau MS3), thêm file vào đúng module của chủ sở hữu, ví dụ `ingestion/poster.py`, `profile/timetable.py`, `drl/retrieval.py`, `recommendation/interest.py`, `prompts/poster/`, `prompts/timetable/`, `prompts/change_summary/`. Mọi tính năng P1 nằm sau feature flag `FEATURE_*` (mặc định tắt).

---

## 3. Ai sở hữu cái gì

Bạn chỉ sửa trong vùng của mình. Muốn thay đổi chỗ của người khác thì mở issue hoặc nhắn chủ sở hữu.

| Thành viên | Code | Bảng (`app/models/`) | Template | Dữ liệu / cấu hình | Test |
|---|---|---|---|---|---|
| **M1** | `app/main.py`, `config.py`, `db.py`, `jobs.py`, `app/core/`, `app/llm/`, `app/contracts/` (người giữ), `app/web/filters.py`, `alembic/`, file gốc repo, `.github/` | `platform.py`, `base.py` | `base.html`, `error.html`, `auth/`, `dev/`, `components/{flash,pagination,badge,empty_state,form_errors}` | `.env.example`, `static/` | `tests/unit/{core,llm}` |
| **M2** | `app/modules/extraction/` | `extraction.py` | — | `prompts/extraction/`, bản nháp `data/vocab/*` | `tests/unit/extraction`, `tests/fixtures/llm/extraction` |
| **M3** | `app/modules/quality/`, `scripts/run_eval.py`, `scripts/record_llm_fixture.py` | — | — | `data/golden/`, `reports/eval/` | `tests/conftest.py`, `tests/fixtures/`, `tests/integration`, `tests/e2e`, `tests/unit/quality` |
| **M4** | `drl/regulation.py`, `drl/regulation_loader.py`, `app/modules/notifications/`, `scripts/{load,draft}_regulation.py`, `warm_replay_cache.py` | `regulation.py`, `notifications.py` | `drl/regulation.html`, `notifications/`, `components/bell.html` | `data/regulation/`, `prompts/regulation_draft/` | `tests/unit/notifications`, phần regulation trong `tests/unit/drl` |
| **M5** | `drl/{service,evaluation,tagger,rules_engine,explicit,scores,gain,handlers}.py` | `drl_eval.py` | `drl/dashboard.html`, `components/{drl_panel,score_form,target_form}` | `prompts/drl_tagger/` | `tests/unit/drl` |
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
| `service.py` | Mọi module (theo luật tầng ở §5) | Đúng các hàm trong doc 03. Không thêm hàm public ngoài contract |
| file private | Chỉ trong cùng package | Logic. Hàm thuần nhận DTO, không nhận `Session` |
| `handlers.py` | Chỉ `app/main.py` | Hàm nhận event: mở session riêng, idempotent, không ném lỗi ra ngoài |
| `jobs.py` | Chỉ `app/jobs.py` | Hàm `(now) -> int`: tự mở session, tự commit |
| `web.py` | Chỉ `app/main.py` | Route: đọc form thành DTO, gọi service, render template. Không có logic nghiệp vụ |

---

## 5. Các module nói chuyện với nhau thế nào

### 5.1 Ba cách, không có cách thứ tư

| Cách | Khi nào dùng | Ví dụ |
|---|---|---|
| **Gọi hàm trong `service.py`** | Cần kết quả ngay, hoặc hai việc phải cùng thành công hay cùng thất bại | M8 chuyển trạng thái "đã tham gia" → gọi `on_participation_attended` của M5 trong cùng transaction |
| **Phát event** (`publish(db, event)`) | Báo cho module khác một việc đã xảy ra; module nhận tự lo phần của mình | M6 đổi giờ hoạt động → phát `ActivityChanged` → M8 gửi thông báo cho người đã lên kế hoạch |
| **Job** | Việc định kỳ hoặc chạy nền | M4 gửi thông báo đến hạn mỗi 15 phút |

Không có cách nào khác: **không query bảng của người khác**, không import ORM model hay file private của người khác. Ngoại lệ duy nhất: M6 được đọc view `activity_drl_filter` của M5.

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

**Chỉ gọi xuống tầng thấp hơn.** Muốn báo lên tầng trên thì phát event. File `web.py`, `scripts/` và `tests/` được gọi `service.py` của bất kỳ module nào. Doc 03 v1.2 còn bốn chỗ gọi ngược tầng (M5↔M6, M5↔M8, M7↔M8, M1→M8); cách xử lý nằm trong `rules/handoff/Module_IO_Rules.md` §2. Không tự né bằng cách import bên trong thân hàm.

### 5.3 Luồng chính để định hướng

```
Sinh viên dán thông báo
  → M9 lưu bản gốc → M2 trích xuất → M6 kiểm tra trùng, tạo/gộp hoạt động
  → (nếu AI chưa chắc) M9 hỏi người gửi → M6 công khai
  → event ActivityPublished → M5 đánh giá ĐRL
Sinh viên mở gợi ý
  → M7 lấy hồ sơ và giờ bận (M8, trong đó có lịch Google từ M7) + điểm (M5) + hoạt động (M6) → xếp hạng
Sinh viên theo dõi
  → M8 chuyển trạng thái → gọi hook điểm của M5, đặt lời nhắc qua M4, nút Google Calendar của M7
```

---

## 6. Quy trình làm một task

```
Nhận task Tx.y → tạo branch → giao bối cảnh cho AI → contract và stub trước
→ logic thuần + unit test → service → web → integration test → PR → review → merge trong ngày
```

1. **Nhận task** trên GitHub Project (cột Ready). Task ID như `T6.3` nằm trong `rules/planning/01_Three_Week_Execution_Plan.md`.
2. **Tạo branch** từ `main`: `m<N>/<chủ-đề>`, ví dụ `m6/dedup-similarity`. Branch không sống quá 2 ngày.
3. **Giao bối cảnh cho AI assistant** (§9): `AGENTS.md`, `Module_IO_Rules.md`, module doc của bạn, doc 03, các bảng của bạn trong doc 02, và task ID.
4. **Contract và stub trước.** Từ D3, mọi hàm trong `service.py` đã có stub trả dữ liệu hợp lệ theo contract. Khi thay stub bằng code thật, **giữ nguyên chữ ký**.
5. **Viết logic thuần trước** (không DB, không mạng) kèm unit test trong `tests/unit/<module>/`. Đây là phần dễ test nhất và chiếm phần lớn giá trị.
6. **Nối vào `service.py`**: truy vấn bảng của mình, gọi module khác qua `service.py` của họ, không tự commit.
7. **Làm trang** trong `web.py` và `templates/<module>/` theo `rules/modules/Frontend_and_User_Interface.md`.
8. **Viết integration test** nếu thay đổi chạm tới module khác (người phụ trách từng điểm nối ở `planning/03` §5).
9. **Chạy `ruff` và `pytest` local**, mở PR theo template, kích thước ≤ 400 dòng (không tính fixture).
10. **Review**: ít nhất 1 người duyệt trong 4 giờ làm việc; CODEOWNERS tự gắn người duyệt bắt buộc. Squash merge khi CI xanh. Không để `main` đỏ: người làm vỡ sửa hoặc revert trong 1 giờ.

---

## 7. Contract, schema và thay đổi dùng chung

| Muốn thay đổi | Làm thế nào | Ai duyệt |
|---|---|---|
| DTO, enum, event, chữ ký hàm public (`app/contracts/`, doc 03) | Mở issue "Contract change: …" có nhãn `contract-change`, nêu module bị ảnh hưởng. PR chỉ chạm `app/contracts/` và doc 03 | M1 + chủ các module dùng kiểu đó. Sau D3, thay đổi chỉ thêm (additive) thì M1 tự duyệt; sau D7, thay đổi phá vỡ cần cả nhóm quyết trong stand-up |
| Bảng của mình | Viết một revision Alembic tên `YYYYMMDD_<module>_<thay-đổi>` | M1 review và merge (chỉ M1 merge migration) |
| Bảng của người khác | Không được. Nhờ chủ bảng | — |
| Prompt | Thêm file phiên bản mới `prompts/<purpose>/vN+1.md`, chạy `run_eval.py`, đính kèm báo cáo vào PR | Chủ prompt + M3 |
| Ngưỡng, trọng số, từ vựng | Sửa file trong `data/` của mình, ghi lý do trong PR | Chủ file |
| Quy định ĐRL | Chỉ M4 kích hoạt, sau khi M5 cùng ký duyệt từng luật | M4 + M5 |
| CSS chung, `base.html`, component của người khác | Nhờ M1 hoặc chủ component | M1 / chủ |
| Thêm thư viện | Hỏi M1 trước | M1 |

Khi doc 03, doc 02 và module doc mâu thuẫn nhau: **dừng lại, báo M1**. Không tự chọn một bên.

---

## 8. Làm khi module khác chưa xong

| Bạn cần | Dùng tạm |
|---|---|
| Hàm của module khác | Stub của họ (có từ D3), trả dữ liệu từ `tests/fixtures/` |
| Gemini | `LLM_MODE=fake` (mặc định khi phát triển); `replay` cho demo offline |
| Google Calendar | `GOOGLE_CALENDAR_MODE=fake`, dữ liệu ở `tests/fixtures/calendar/default.json` |
| Quy định ĐRL chính thức | `data/regulation/TEST_fixture.yaml` (có banner "Dữ liệu quy định thử nghiệm") |
| Đồng hồ | `freeze_now("2026-11-12T09:00:00+07:00")` trong test |
| Dữ liệu mẫu | `tests/fixtures/{activities,users,busy_slots}.json` (M3 giữ; chỉ dữ liệu giả hoặc công khai) |

Bảng "Needs / From / When / If late" trong §6 của mỗi module doc ghi rõ bạn chờ ai và làm gì nếu họ trễ. Bị chặn quá 4 giờ làm việc thì tag M1.

---

## 9. Làm việc với AI coding assistant

**Đưa cho AI đúng 5 thứ:** `AGENTS.md`, `rules/handoff/Module_IO_Rules.md`, module doc của bạn, `rules/03_API_and_Integration_Contracts.md`, các bảng của bạn trong `rules/02_Database_Design.md`. Rồi dùng prompt khởi động ở `AGENTS.md` §8 kèm task ID.

| Nên | Không được |
|---|---|
| Yêu cầu AI liệt kê file sẽ sửa trước khi viết code, và đối chiếu với §12 module doc | Để AI sửa `app/contracts/`, migration hay module của người khác |
| Yêu cầu AI viết test cho mọi logic thuần | Dán Gemini key, OAuth secret, `.env`, dữ liệu sinh viên thật, dữ liệu lịch thật vào AI |
| Tự chạy và đọc từng dòng AI viết; bạn phải giải thích được mọi dòng khi review (DEV-04) | Chấp nhận lời gọi thư viện lạ mà không kiểm tra với tài liệu chính thức (DEV-07) |
| Khi AI nói "cần đổi contract", dừng lại và mở change request | Để AI "tạm" import file private hay query bảng của module khác cho chạy được |
| Ghi trong PR đã dùng AI nào, cho việc gì (DEV-09) | Để AI gửi dữ liệu cá nhân hay dữ liệu lịch vào prompt Gemini |

---

## 10. Test

| Loại | Đặt ở | Ai viết | Chạy |
|---|---|---|---|
| Unit (hàm thuần) | `tests/unit/<module>/` | Chủ module | Mỗi PR |
| Unit (có DB, rollback mỗi test) | `tests/unit/<module>/` | Chủ module | Mỗi PR |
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
| Branch | `m<N>/<chủ-đề>`, sống ≤ 2 ngày, tạo từ `main` mới nhất |
| Commit | Nhỏ, câu mệnh lệnh, có task ID: `T6.3 add date compatibility score` |
| PR | ≤ 400 dòng (không tính fixture); điền đủ template trong `.github/pull_request_template.md` |
| Review | ≥ 1 người duyệt; CODEOWNERS bắt buộc với `app/contracts/`, `alembic/`, `app/llm/`, `app/modules/calendar/`, `prompts/extraction/`, `data/regulation/` |
| CI | `ruff`, `pytest` (unit + integration với Postgres), coverage, quét secret |
| Merge | Squash, sau khi CI xanh; tác giả tự merge (riêng migration do M1 merge) |
| Secret | Không bao giờ commit `.env`; secret chia sẻ qua password manager |

---

## 12. Nhịp làm việc hằng ngày

| Khi nào | Việc |
|---|---|
| Hằng ngày, 15 phút | Stand-up: hôm qua / hôm nay / bị chặn / yêu cầu đổi contract |
| Trước 18:00 | Merge các PR nhỏ đã xong; không để `main` đỏ |
| Hằng ngày | Review ít nhất 1 PR của người khác |
| D3, D5, D7, D10, D13 | Rà soát mốc trên laptop demo |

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
| Logic mới trong module | File private mới trong package của bạn | Không cần, chỉ review thường |
| Hàm public mới | Thêm vào doc 03 và `service.py` | Contract change (§7) |
| Trang hoặc partial mới | `web.py` + `templates/<module>/` của bạn; partial theo dạng `/partials/<tên>/{id}` | Route mới phải có trong doc 03 §8 |
| Bảng hoặc cột mới | `app/models/<file của bạn>.py` + migration | M1 |
| Event mới | `app/contracts/events.py` + doc 03 §5 | Contract change |
| Ngưỡng hoặc cấu hình mới | File YAML của bạn trong `data/config/` | Không cần |
| Tính năng P1 | File mới trong module của chủ sở hữu, sau flag `FEATURE_*` | Chỉ sau MS3, và chỉ khi P0 của bạn đã đạt |
| Module mới (hiếm) | Package mới trong `app/modules/` theo hình dạng ở §4; xác định tầng; thêm bảng sở hữu vào doc 02 §2 | Cả nhóm quyết, M1 cập nhật tài liệu kiến trúc |

---

## 14. Tình huống thường gặp

**Tôi cần dữ liệu trong bảng của module khác.**
Gọi hàm trong `service.py` của họ. Nếu chưa có hàm phù hợp, mở contract change. Không query thẳng.

**Hàm của người khác vẫn đang là stub.**
Code theo chữ ký và dữ liệu mẫu. Khi họ thay stub bằng code thật, chữ ký không đổi nên code của bạn vẫn chạy.

**Tôi cần báo cho module ở tầng trên rằng có gì đó vừa thay đổi.**
Phát event có sẵn trong doc 03 §5. Nếu không có event phù hợp, mở contract change.

**Hai việc phải cùng thành công hoặc cùng thất bại.**
Gọi hàm trực tiếp trong cùng transaction, không dùng event.

**Test của tôi đỏ vì module khác đổi hành vi.**
Kiểm tra chữ ký và DTO có đổi không. Nếu có, đó là vi phạm contract: báo M1 trong ngày. Nếu không, trao đổi với chủ module; module doc quyết định, rồi đến spec §6.6, cuối cùng M1 quyết.

**AI muốn sửa file ngoài vùng của tôi.**
Từ chối, ghi lại thay đổi cần làm và gửi cho chủ file.

**Tôi không chắc một giá trị là gì.**
Trả về `None`. Không trả `""`, `0` hay giá trị đoán.
