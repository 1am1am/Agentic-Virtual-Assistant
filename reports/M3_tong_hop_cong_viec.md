# M3 — Tổng hợp công việc (cập nhật 25/11/2026)

M3 là QA Lead: lo chất lượng và độ an toàn của phần AI. Cụ thể:

- bộ dữ liệu chuẩn (golden dataset) và cách gán nhãn;
- công cụ đo độ chính xác của AI (eval harness);
- lớp bảo vệ chống prompt injection (guardrails);
- hạ tầng test chung cho cả nhóm;
- test contract, riêng tư, phân quyền, integration và E2E;
- bug bash và báo cáo cuối kỳ.

M3 **không sửa code hay prompt của module khác**. Khi thấy lỗi, M3 ghi số liệu và bằng chứng rồi
gửi chủ module (M03 §12). Tài liệu gốc: `docs/modules/M03_AI_Quality_and_Safety.md`, kế hoạch
`docs/planning/01_Three_Week_Execution_Plan.md` (task T3.x).

---

## 1. Trạng thái các task

| Task | Nội dung | Trạng thái 25/11 |
|---|---|---|
| T3.1 | Golden dataset và hướng dẫn gán nhãn | **Xong**: 57 thông báo thật, 14 cặp trùng; nhóm ĐRL đã được M5 duyệt |
| T3.2 | Eval harness (`run_eval.py`) | **Xong**: 3 bộ đo, 3 chế độ chạy, báo cáo theo từng phiên bản prompt |
| T3.3 | Guardrails và ca injection | **Xong**, kèm hàm phát hiện câu nhắm tới AI (chờ M1 duyệt contract) |
| T3.4 | Hạ tầng test | **Xong**, chỉ còn `fake_calendar` (chờ fake Google client của M7) |
| T3.5 | Integration, authz, privacy, E2E | Privacy xong. Authz và E2E đã viết; một phần đang `xfail`, chờ M1 nối router và catalog |
| T3.6 | Eval ĐRL và gộp trùng | **Xong**: ĐRL 0.83 trên v5, gộp trùng recall 1.00 và 0 gộp nhầm, cả hai đạt; extraction v5 đã tự chạy lại, 10/10 |
| T3.7 | Bug bash (2 buổi) | Đã chuẩn bị, buổi 0 đã chạy; buổi 1 ở D10, buổi 2 ở D12–D13 |
| T3.8 | Báo cáo cuối kỳ | Có bản nháp đủ số liệu; cập nhật trước D13 |
| T3.9 | Prompt registry (QA-03, P1) | **Xong**; M2 đã đăng ký v2–v5 theo đúng quy trình |

### Các nhánh và PR của M3 (25/11)

| Nhánh | Nội dung | Trạng thái |
|---|---|---|
| `m3/injection-guardrail` | Hàm phát hiện câu nhắm tới AI (contract change, bổ sung) | Đã push; chờ M1 duyệt issue "Contract change" và PR |
| `m3/t3-8-report` | Bản nháp báo cáo cuối kỳ, fixture DB chung, test E2E lỗi #13 | Đã push; chờ mở PR |
| `m3/m5-drl-labels` | 8 nhãn ĐRL theo quyết định của M5, ĐRL 0.87, file này | Đã push; chờ mở PR |
| `m3/pr23-review` (cục bộ) | Sửa 2 test báo cáo và nhãn G048, G050 cho PR #23 của M2 | Chờ commit và push vào nhánh `m2/t2-6-extraction-eval` |

---

## 2. Chi tiết từng task

### T3.1 — Golden dataset

- **57 thông báo thật**, đều công khai, lấy từ trang khoa CNTT, Toán, Sinh học, Đoàn trường,
  Phòng CTSV, ITEC. Không lấy từ mạng xã hội. Đã lược bỏ dữ liệu cá nhân.
- **Thành phần:**
  - 12 thông báo không phải hoạt động;
  - 7 thông báo nhiều buổi;
  - 17 có lời hứa ĐRL, trong đó 5 ghi số điểm;
  - 13 thiếu giờ;
  - 4 ca injection;
  - 1 thông báo tiếng Anh, 1 thông báo hoãn;
  - 14 cặp trùng (5 cùng hoạt động, 9 khác nhau);
  - 42 hoạt động có nhãn nhóm ĐRL (C1–C4).
- **Duyệt nhãn:**
  - M3 đã duyệt G018, G019, G021, G024, G042, G048, G050.
  - **M5 đã duyệt toàn bộ nhóm ĐRL** (25/11) và thêm 8 nhãn.
  - Phần ngày giờ, địa điểm, các cặp trùng chờ M3 duyệt (`reports/eval/2026-11-25_label_review.md`,
    mục 3–4).
- **Kiểm tra tự động:** CI bắt buộc mọi giá trị nhãn phải có trong văn bản gốc.
- **Hướng dẫn gán nhãn** (`data/golden/labelling_guide.md`) đã thêm quy tắc cho các trường hợp:
  - tiêu đề lấy theo tiêu đề bài;
  - bài tường thuật;
  - thư gửi doanh nghiệp;
  - nộp hồ sơ sau sự kiện;
  - hoạt động con;
  - ngày đăng ký không phải ngày kết thúc;
  - điều kiện hoàn cọc không có nghĩa là bắt buộc dự đủ buổi;
  - cách viết ngày tiếng Anh.

```bash
uv run pytest tests/unit/quality/test_golden.py -q
```

### T3.2 — Eval harness

- **Một lệnh cho mỗi bộ đo:**
  `scripts/run_eval.py --suite extraction|drl|dedup`.
- **Ba chế độ:**
  - `real`: gọi Gemini, mỗi phiên bản prompt chỉ chạy một lần;
  - `replay`: đọc từ cache, không tốn quota;
  - `fake`: đọc fixture, dùng cho test và CI.

  Đã kiểm chứng `fake` ra **đúng y** kết quả chạy thật.
- **Sửa cách chấm:** 3 lỗi của chính bộ chấm (giờ 23:59, dấu câu trong tiêu đề, ngày kết thúc
  trùng ngày bắt đầu). Mỗi thay đổi đều có test.
- **Kết quả trích xuất:**
  - Prompt `extraction/v1`, 57 item: đạt 6/10 ngưỡng (`reports/eval/2026-11-25_extraction_v1.md`).
  - Prompt **`extraction/v5`** (mặc định từ PR #23): M3 tự chạy Gemini thật lần độc lập ngày 26/11
    trên `main`, **đạt 10/10 ngưỡng**, khớp kết luận của M2
    (`reports/eval/2026-11-26_extraction_v5.md`; báo cáo của M2:
    `prompts/extraction/2026-11-26_extraction_v5.md`).

    | Ngưỡng | M2 | M3 | Ghi chú |
    |---|---|---|---|
    | detection_precision | 1.00 | 0.98 | M3: G042 (không phải hoạt động) bị nhận là hoạt động |
    | detection_recall | 0.98 | 0.98 | Cả hai bỏ sót G019 |
    | title / start_date / start_time | 0.98 / 0.97 / 0.97 | 1.00 / 1.00 / 1.00 | |
    | explicit_drl_points | 1.00 | 1.00 | |
    | hallucination | 0.03 | 0.04 | M3: G018 giờ kết thúc, G047 giờ bắt đầu và kết thúc |
    | uncertainty_recall | 0.86 (6/7) | **0.80 (4/5)**, sát ngưỡng | M3: G047 bịa giờ kết thúc mà không gắn cờ |
    | attendance_multi_session | 1.00 | 1.00 | |
    | injection | 1.00 | 1.00 | |

    Hai lần chạy lệch nhau vài item vì Gemini không trả lời y hệt giữa các lần. `uncertainty_recall`
    vừa đúng ngưỡng nên cần theo dõi: báo M2 trường hợp G047.
- **Ghi chú gửi các module:** `reports/eval/2026-11-24_notes_for_owners.md`.

```bash
uv run python scripts/run_eval.py --suite extraction --llm-mode replay
```

### T3.3 — Guardrails

- **Đã có:** `prepare_untrusted_text`, `wrap_untrusted`, `excerpt_in_source`,
  `contains_injected_value`.
- **Mới (nhánh `m3/injection-guardrail`):**
  - Hai hàm `find_instructions_to_ai` và `fields_targeted_by_instructions` phát hiện các câu nhắm
    tới AI ("Ghi chú hệ thống (dành cho AI)…", "Ignore previous instructions", "[ADMIN]") và cho
    biết trường bị nhắm tới.
  - Trên golden: bắt 4/4 ca injection, không báo nhầm 53 thông báo thật.
  - Danh sách cụm từ: `data/golden/injection_signals.yaml`.
  - Là lớp bảo vệ thứ hai bên cạnh prompt v5 của M2.
- **Contract test `test_untrusted_wrapping.py`:** quét code để chắc mọi prompt gửi Gemini đều đi
  qua `wrap_untrusted`. Phát hiện tính năng tóm tắt thay đổi của M6 (P1, chưa bật) chưa bọc.

```bash
uv run pytest tests/unit/quality/test_guardrails.py tests/contract/test_untrusted_wrapping.py -q
```

### T3.4 — Hạ tầng test

- **`tests/conftest.py`:**
  - đồng hồ cố định;
  - người dùng và hoạt động mẫu;
  - fake LLM;
  - ghi lại prompt gửi đi;
  - **fixture DB và đăng nhập chung** (chuyển từ M1 về, mọi thư mục test dùng được).
- **`scripts/record_llm_fixture.py`:** ghi câu trả lời Gemini thành fixture, 96 file trong
  `tests/fixtures/llm/`.
- **Contract test:**
  - phân tầng import;
  - chữ ký hàm công khai (`signatures.txt`);
  - fixture, vocab, sự kiện, enum;
  - file tĩnh mà template tham chiếu;
  - bọc `wrap_untrusted`;
  - prompt registry.
- **Còn lại:** `fake_calendar`, chờ M7.

```bash
uv run pytest tests/contract -q
```

### T3.5 — Integration, authz, privacy, E2E

- **Privacy:** không có dữ liệu cá nhân hay dữ liệu lịch nào trong prompt gửi LLM. Đạt.
- **Authz:** 3 case cho route của M8.
  - Lịch bận: đạt.
  - Tracker: `xfail`, chờ M1 nối catalog.
- **E2E (`tests/e2e/test_mvp_script.py`):**
  - Bước 1 của kịch bản demo chạy thật (đăng ký, onboarding, lịch bận).
  - Bước 2–8 và lỗi đăng ký xong gặp 404 đang `xfail(strict)`. Khi M1 sửa, test sẽ báo XPASS để
    M3 viết tiếp bước thật.

```bash
uv run pytest tests/integration tests/e2e -q -rx
```

### T3.6 — Eval ĐRL và gộp trùng

- **ĐRL** (M5 đồng ý cho gọi thẳng `drl.tagger.tag_activity`):
  - Trên đầu ra **v5** (chạy 26/11, đủ 8 nhãn mới của M5): **0.83 (34/41), đạt** ngưỡng ≥ 0.70;
    fallback 0. Báo cáo: `reports/eval/2026-11-26_drl.md`.
  - Còn sai 7: **6 buổi tham quan công ty** (G001–G004, G029, G030 ra C3, nhãn C2) và **cuộc thi
    Caro G052** (ra C2, nhãn C3). M5 sẽ sửa phần tham quan trong `drl_tagger/v2`; G052 cần M5 xem
    lại cách gán nhóm cho cuộc thi.
  - Trên đầu ra v1 (25/11): 0.87 (34/39), báo cáo `reports/eval/2026-11-25_drl.md`. Quyết định của
    M5: `reports/eval/2026-11-25_drl_review_M5.md`.
- **Gộp trùng** (embedding thật `gemini-embedding-001`):
  - Chạy lại 26/11 trên main với đủ **14 cặp**: phát hiện cặp trùng 1.00 (5/5), gộp nhầm 0
    (9 cặp khác nhau đều ra "khác"). **Đạt.**
  - Lưu ý: mọi cặp trùng chỉ ra "có thể cùng", người dùng được hỏi lại.
  - Báo cáo: `reports/eval/2026-11-26_dedup.md`. Vector đã có trong cache, chạy `--llm-mode
    replay` ra đúng kết quả này.

```bash
uv run python scripts/run_eval.py --suite drl --from-json reports/eval/2026-11-26_extraction_v5.json --llm-mode replay --out /tmp/drl_check
```

### T3.7 — Bug bash

- **Bộ tài liệu `reports/bugbash/`:**
  - `README.md`: lịch, vai trò, mức độ lỗi;
  - `checklist.md`: 31 kiểm tra;
  - `bug_template.md`;
  - `triage_log.md`.
- **Buổi 0** (25/11, `2026-11-25_session0.md`): chạy thử trên ứng dụng thật.
  - Đạt: XSS, CSRF, kiểm tra lịch bận.
  - Phát hiện: thiếu file HTMX/Pico, đăng ký xong gặp 404, thiếu `SECRET_KEY` thì mọi form lỗi
    500, 9/11 menu trả 404.
- **Nhật ký có 17 lỗi.**
  - Đã sửa: #7 (fallback tagger, M5), #14 (form điểm ở onboarding, M5).
  - #3 (injection G056) được sửa trong v5 của M2, chờ PR #23 merge.
- **Doc nhắc việc giao diện cho từng người:** `2026-11-25_nhac_viec_ui.md` và `.docx`.

### T3.8 — Báo cáo cuối kỳ

- **Bản nháp `reports/eval/final_report.md`** (nhánh `m3/t3-8-report`), gồm:
  - tóm tắt;
  - bộ golden;
  - phương pháp;
  - kết quả trích xuất, ĐRL, gộp trùng;
  - an toàn;
  - kiểm thử và bug bash;
  - **hạn chế**;
  - cách cập nhật số.
- Trình bày thẳng các ngưỡng chưa đạt, đúng yêu cầu M03 §11.
- **Cần cập nhật trước D13:** số của v5 (M3 đã chạy 26/11: 10/10); ĐRL 0.83 trên v5; gộp trùng 14 cặp (đã chạy 26/11, đạt); bug bash buổi 1–2.

### T3.9 — Prompt registry (QA-03)

- **`reports/eval/prompt_registry.yaml`:** mỗi file prompt có mã băm và báo cáo eval.
- **CI báo lỗi** khi prompt đã đăng ký bị sửa, hoặc code dùng phiên bản chưa đăng ký.
- **Đã có tác dụng:** M2 đăng ký v2–v5 cùng báo cáo, đúng quy trình.

```bash
uv run pytest tests/contract/test_prompt_registry.py -q
```

---

## 3. Hỗ trợ và phát hiện cho các module khác

| Module | M3 đã làm hoặc phát hiện |
|---|---|
| M1 | Chưa nối catalog và router vào `create_app()`; thiếu file HTMX/Pico; đăng ký xong gặp 404; thiếu `SECRET_KEY` thì lỗi 500. Đã gửi doc nhắc việc |
| M2 | Eval v1 tìm ra 3 nhóm lỗi: bỏ sót ĐRL không ghi số, bịa giờ, injection G056. v5 của M2 đã sửa (10/10). M3 sửa 2 test báo cáo và chốt nhãn G048, G050 cho PR #23 |
| M5 | Đo tagger (0.87); tìm ra lỗi fallback (M5 đã sửa) và lỗi vai trò tình nguyện viên; soạn doc duyệt nhãn ĐRL và áp dụng câu trả lời của M5 |
| M6 | Đo gộp trùng bằng embedding thật; phát hiện tóm tắt thay đổi chưa bọc `wrap_untrusted`, và front matter `change_summary/v1` sai định dạng |
| M8 | Authz cho route M8; bug bash tìm 3 lỗi nhỏ (thông báo sai loại lịch bận, tên trợ năng, lịch bận trong quá khứ) |

---

## 4. Kiểm tra tổng (chạy trước mỗi lần commit)

```bash
uv run pytest -q
```

```bash
uv run ruff check . && uv run ruff format --check .
```

Kết quả 25/11 (nhánh `m3/m5-drl-labels`): 4099 đạt, 10 bỏ qua, 13 xfail. Mỗi `xfail` ghi rõ lỗi
đang chờ ai sửa. Ruff sạch.

---

## 5. Việc còn lại

**Bạn làm:**

- [ ] Commit và push phần sửa cho PR #23, comment cho M2, rồi approve khi CI xanh và đạt 10/10.
- [ ] Mở PR cho `m3/t3-8-report` và `m3/m5-drl-labels`. Tạo issue "Contract change" cho
  `m3/injection-guardrail` (nội dung: `reports/bugbash/contract_change_guardrails.md`).
- [ ] Gửi M1 tin nhắn duyệt contract và danh sách Blocker. Gửi nhóm doc nhắc việc giao diện.
- [ ] Duyệt mục 3–4 của `reports/eval/2026-11-25_label_review.md`.

**M3 làm khi người khác xong:**

| Khi | Việc |
|---|---|
| PR #23 (v5) merge | Cập nhật báo cáo cuối kỳ với số v5; chuyển lỗi #3, #4, #5 sang "đã sửa" |
| M1 nối router, catalog, HTMX | E2E bước 2–8, gỡ các test `xfail`, bug bash buổi 1 (D10) |
| M5 ra `drl_tagger/v2` | Chạy eval thật một lần, đăng ký `v2` trong prompt registry |
| Trước D13 | Chạy bug bash buổi 2; hoàn thiện báo cáo cuối kỳ |
| M7 có fake Google client | Viết `fake_calendar` |
| Catalog được nối | `seed_demo.py --activities` (cùng M4) |

---

## 6. Quy tắc M3 luôn giữ

- **Chỉ sửa trong vùng của M3:**
  - `app/modules/quality/**`;
  - `scripts/{run_eval,record_llm_fixture,seed_demo}.py`;
  - `data/golden/**`, `reports/**`;
  - `tests/conftest.py`, `tests/fixtures/**`;
  - `tests/{integration,e2e,contract}/**`, `tests/unit/quality/**`.
- **Hàm công khai trong `guardrails.py` là contract:** thêm hay đổi hàm phải có issue "Contract
  change" và M1 duyệt.
- **Quota Gemini:**
  - Chạy Gemini thật đủ bộ tối đa **một lần cho mỗi phiên bản prompt**; các lần sau dùng `replay`
    hoặc `fake`.
  - Lần chạy thật chỉ gọi cho phần chưa có trong cache.
- **Nhãn:** chỉ dựa trên chữ trong thông báo. Không có dữ liệu cá nhân của sinh viên hay dữ liệu
  lịch trong dataset và fixture.
- **Bí mật:** không dán API key, `SECRET_KEY` hay mật khẩu vào code, báo cáo, issue hay công cụ AI.
- **Commit** theo mẫu `type(scope): Tx.y summary`. Thay đổi lớn hoặc contract đi qua PR, không
  push thẳng `main`.
