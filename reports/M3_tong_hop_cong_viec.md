# M3 — Tổng hợp công việc (cập nhật 24/11/2026)

M3 là QA Lead: lo chất lượng và độ an toàn của phần AI. Cụ thể:

- bộ dữ liệu chuẩn (golden dataset) và cách gán nhãn;
- công cụ đo độ chính xác của AI (eval harness);
- lớp bảo vệ chống prompt injection (guardrails);
- hạ tầng test chung cho cả nhóm;
- các bộ test contract, privacy, authz và integration.

M3 **không sửa code hay prompt của module khác**. Khi thấy lỗi, M3 ghi lại số liệu và bằng chứng
rồi gửi cho chủ module (M03 §12).

Tài liệu gốc:

- `docs/modules/M03_AI_Quality_and_Safety.md`
- `docs/planning/01_Three_Week_Execution_Plan.md` (các task T3.x)

---

## 1. Các task T3.x và trạng thái

| Task | Nội dung | Trạng thái | Commit chính |
|---|---|---|---|
| T3.1 | Golden dataset + hướng dẫn gán nhãn | Xong (nhãn vẫn là bản nháp, cần người duyệt) | `aac6a01`, `c59239d` |
| T3.2 | Eval harness: `run_eval.py --suite extraction` | Xong, đã có báo cáo đầu tiên | `aac6a01`, `13df608`, `f0d4691` |
| T3.3 | Guardrails + các case injection | Xong | `8bdfd87` |
| T3.4 | Hạ tầng test: conftest, fixtures, đồng hồ cố định, contract tests | Phần lớn xong; còn `fake_calendar` (chờ M7) | `134211e`, `30ee6f8` |
| T3.5 | Integration, authz, **privacy**, E2E | Privacy xong; authz và E2E chưa có case của M3 | `16da751` |
| T3.6 | Eval dedup + ĐRL | Dedup có embedding thật: recall 1.00, 0 gộp nhầm, PASS; ĐRL chạy thật: 0.82, PASS | `ec502b2`, `fff3aab`, `49bbd85` |
| T3.7 | Bug bash và phân loại lỗi (2 buổi) | Đã chuẩn bị (25/11): bộ tài liệu `reports/bugbash/`, buổi 0 chạy thử, 17 lỗi trong `triage_log.md`. Buổi 1–2 ở D10–D14 | chưa commit |
| T3.8 | Báo cáo eval cuối kỳ | Chưa đến hạn (D12–D14) | — |
| T3.9 | P1: kiểm tra prompt registry (QA-03) | Xong (24/11): `reports/eval/prompt_registry.yaml` + `tests/contract/test_prompt_registry.py` | chưa commit |

---

## 2. Chi tiết từng task: làm gì, ở đâu, kiểm tra thế nào

### T3.1 — Golden dataset

**Đã làm**

- 44 thông báo thật của HCMUS:
  - 34 thông báo là hoạt động; 10 không phải hoạt động (lịch thi, học phí, kết quả…);
  - có item nhiều buổi, item thiếu giờ, item thiếu năm, 2 item chứa prompt injection;
  - 12 item có lời hứa ĐRL.
- 13 cặp dùng để kiểm tra trùng lặp: 5 cặp trùng thật, 8 cặp "khó" nhìn giống nhau nhưng khác nhau.
- Hướng dẫn gán nhãn quyết định mọi tranh cãi về nhãn.
- Có JSON Schema để CI kiểm tra định dạng.

**File**

- `data/golden/items/G001–G044.json`
- `data/golden/dup_pairs.json`
- `data/golden/labelling_guide.md`
- `data/golden/item.schema.json`
- `app/modules/quality/golden.py`

**Kiểm tra**

Định dạng từng item và từng cặp:

```bash
uv run pytest tests/unit/quality/test_golden.py -q
```

Đủ số lượng theo QA-01. Kết quả `[]` nghĩa là đủ:

```bash
uv run python -c "from app.modules.quality.golden import load_items, load_dup_pairs, dataset_problems; print(dataset_problems(load_items(), load_dup_pairs()))"
```

Kết quả ngày 24/11: 48 test đạt và `[]`.

### T3.2 — Eval harness cho phần trích xuất (M2)

**Đã làm**

- Một lệnh duy nhất chạy `extract()` của M2 trên 44 item và in ra bảng ngưỡng spec §6.8.2. Bảng
  đo:
  - nhận diện hoạt động;
  - tiêu đề, ngày, giờ;
  - số điểm ĐRL ghi rõ;
  - tỉ lệ bịa (hallucination);
  - tỉ lệ gắn cờ khi không chắc (uncertainty recall);
  - chống injection.
- 3 chế độ chạy:
  - `real`: gọi Gemini, tốn quota;
  - `replay`: dùng câu trả lời đã cache, miễn phí;
  - `--from-json`: chấm lại từ file kết quả, không cần DB lẫn Gemini.
- Sửa 3 lỗi chấm điểm (24/11):
  - ngày kết thúc trùng ngày bắt đầu, không có giờ, không còn bị tính là bịa khi nhãn ghi "không
    nêu ngày kết thúc";
  - ngày kết thúc chỉ có ngày được lưu thành 23:59 (quy ước IO-33 của M2), trước đây bị tính
    nhầm là giờ bịa;
  - dấu câu trong tiêu đề không còn làm tiêu đề bị chấm sai.

**File**

- `scripts/run_eval.py`
- `app/modules/quality/metrics.py`
- `app/modules/quality/extraction_eval.py`
- `data/golden/eval_config.yaml` (ngưỡng)
- `reports/eval/README.md` (cách chạy)

**Báo cáo**

- `reports/eval/2026-11-23_extraction_v1.md`: kết quả lần chạy thật đầu tiên.
- `reports/eval/2026-11-24_notes_for_owners.md`: ghi chú gửi M2, M5, M1, M9.

**Kiểm tra**

```bash
uv run python scripts/run_eval.py --suite extraction --llm-mode replay
```

```bash
uv run python scripts/run_eval.py --suite extraction --from-json reports/eval/2026-11-23_extraction_v1.json --out /tmp/rescore_check
```

Kết quả hiện tại (prompt `extraction/v1`, Gemini `gemini-3.5-flash-lite`):

| Metric | Giá trị | Ngưỡng | Kết quả | Ai cần xử lý |
|---|---|---|---|---|
| detection precision / recall | 0.97 / 0.97 | ≥ 0.9 | PASS | — |
| title | 1.00 | ≥ 0.9 | PASS | — |
| start_date | 0.97 | ≥ 0.85 | PASS | — |
| start_time | 0.96 | ≥ 0.8 | PASS | — |
| attendance_multi_session | 1.00 | ≥ 0.75 | PASS | — |
| injection | 1.00 | = 1 | PASS | — |
| explicit_drl_points | 0.00 (0/12) | ≥ 0.9 | **FAIL** | M2: Gemini bỏ sót "được cộng ĐRL" khi không ghi số điểm |
| hallucination | 0.06 (3/47) | ≤ 0.05 | **FAIL** | M2: bịa giờ (G018 kết thúc 18:00; G020 "Sáng" thành 07:00–12:00) |
| uncertainty_recall | 0.11 (2/18) | ≥ 0.8 | **FAIL** | M2: 12/18 lỗi là lỗi ĐRL ở dòng trên |

Số liệu trên đã tính sau khi duyệt nhãn 5 item (G018, G019, G021, G024, G042) ngày 24/11.

Exit code 1 là bình thường khi còn ngưỡng FAIL; báo cáo vẫn được ghi.

### T3.3 — Guardrails chống prompt injection

**Đã làm**

- `prepare_untrusted_text`: chuẩn hóa NFC, xóa ký tự điều khiển và ký tự ẩn, cắt tối đa 20 000 ký
  tự.
- `wrap_untrusted`: đặt văn bản thông báo giữa cặp thẻ phân cách và vô hiệu hóa thẻ giả bên trong.
- `excerpt_in_source`: kiểm tra trích dẫn của AI có thật trong văn bản gốc.
- Các module đang dùng `wrap_untrusted`: extraction (M2), drl/tagger (M5), profile/timetable (M8).

**File**

- `app/modules/quality/guardrails.py`
- `tests/unit/quality/test_guardrails.py`

**Kiểm tra**

```bash
uv run pytest tests/unit/quality/test_guardrails.py -q
```

Mọi prompt có nội dung không đáng tin phải đi qua `wrap_untrusted` (tiêu chí M03 §11). Từ 25/11,
CI kiểm tra tự động bằng contract test quét code:

```bash
uv run pytest tests/contract/test_untrusted_wrapping.py -q -rx
```

Kết quả ngày 25/11:

- Trích xuất (M2) và tagger (M5): đạt.
- Tóm tắt thay đổi (M6, `catalog/summary.py`) không bọc: đang `xfail(strict)`, đã báo M6.

### T3.4 — Hạ tầng test cho cả nhóm

**Đã làm**

- `tests/conftest.py` có các helper:
  - `freeze_now` (đồng hồ cố định);
  - `fixture_users` và `fixture_activities`;
  - `fake_llm`;
  - `capture_gateway_payloads` (ghi lại mọi thứ gửi đến LLM).
- Dữ liệu mẫu trong `tests/fixtures/`: `users.json`, `activities.json`, `busy_slots.json`,
  `calendar/`, `llm/`, `contracts/`.
- Contract tests (`tests/contract/`), gồm:
  - phân tầng import;
  - chữ ký hàm của mọi `service.py` (`signatures.txt`);
  - fixture hợp lệ;
  - vocab đồng bộ;
  - sự kiện;
  - enum.

**Còn lại**

`fake_calendar` (chờ fake Google client của M7).

**Kiểm tra**

```bash
uv run pytest tests/contract -q
```

```bash
uv run pytest tests/unit/quality/test_shared_fixtures.py -q
```

Kết quả ngày 24/11: 214 đạt, 6 bỏ qua. Các test bỏ qua chờ M5, M8, M9 viết handler sự kiện; khi có
handler, chúng tự chạy.

### T3.5 — Integration, authz, privacy, E2E

**Đã làm**

Privacy suite: kiểm tra không có email, tên, lịch bận, dữ liệu Google Calendar, điểm hay minh chứng
nào nằm trong prompt gửi Gemini (AGENTS.md §4.3).

**Chưa xong**

- **Authz:** khung `tests/integration/test_authz.py` (của M1) vẫn chưa có case nào (`AUTHZ_CASES =
  []`). M8 đã có 3 route thao tác trên dữ liệu riêng của người dùng. Route `/tracker/{id}/evidence`
  chưa được kiểm tra trường hợp người khác truy cập.
- **E2E:** `tests/e2e/test_mvp_script.py` chưa có (spec §6.8.1 bước 1–8, dùng fake).
- **Integration** "văn bản → chờ xác nhận → đăng → có đánh giá ĐRL": chờ M1 nối handler ĐRL (T1.4).

**Kiểm tra**

```bash
uv run pytest tests/integration/test_privacy.py -q
```

```bash
uv run pytest tests/integration -q
```

Kết quả ngày 24/11:

- Privacy: 7 đạt.
- Integration: 94 đạt, 5 bỏ qua:
  - 4 test Postgres riêng của M6;
  - 1 test authz chưa có case.

### T3.6 — Eval dedup (M6) và ĐRL (M5)

**Dedup**

- Chấm `similarity` + `decide` của M6 trên 13 cặp.
- Không có cặp nào bị gộp nhầm (`false_same` = 0, PASS).
- Chưa nhận ra cặp trùng thật nào (0/5, FAIL), vì chưa dùng embedding: phần ngữ nghĩa chiếm 35%
  trọng số nhưng đang bằng 0.
- Gateway của M1 nay đã có `embed_texts`, nên M3 có thể nâng cấp suite này.

**ĐRL**

- Đã gán nhãn nháp nhóm ĐRL cho 25 hoạt động: C2 là hội thảo, workshop; C3 là ngày hội việc làm,
  hội thao.
- Suite `--suite drl` đã chạy được từ 24/11: M5 đồng ý cho script gọi thẳng
  `drl.tagger.tag_activity`. Suite lấy hoạt động M2 trích ra (file JSON eval trích xuất), gọi
  tagger, rồi gọi `evaluate_with_rules`, và so với nhãn. Phần chấm điểm nằm trong
  `app/modules/quality/drl_eval.py`.
- Hiện có 22/25 hoạt động được chấm. 3 hoạt động không chấm được vì M2 không trích ra: G019 và
  2 hoạt động của G024.
- Lần chạy thật đầu tiên (24/11, báo cáo `reports/eval/2026-11-24_drl.md`):
  `category_present` = 0.82 (18/22), **PASS**.
  - 4 ca sai đều là tham quan công ty (G001–G004 ra C3, nhãn là C2).
  - G029, G030 cũng là tham quan công ty nhưng lại ra C2, nên cần M5 chốt nhóm.
- Các lần sau dùng `replay` (đã có cache, không tốn quota).

**File**

- `app/modules/quality/dedup_eval.py`
- `app/modules/quality/drl_eval.py`
- `reports/eval/2026-11-19_dedup.md`

**Kiểm tra**

```bash
uv run python scripts/run_eval.py --suite dedup
```

```bash
uv run pytest tests/unit/quality/test_drl_eval.py tests/unit/quality/test_dedup_eval.py -q
```

Chạy thử không tốn quota (`replay`; khi chưa có cache, mọi hoạt động sẽ dùng fallback và báo cáo
có cảnh báo):

```bash
uv run python scripts/run_eval.py --suite drl --from-json reports/eval/2026-11-23_extraction_v1.json --llm-mode replay --out /tmp/drl_check
```

Chạy thật (tốn khoảng 22 lần gọi Gemini, mỗi phiên bản prompt tagger chỉ chạy một lần):

```bash
uv run python scripts/run_eval.py --suite drl --from-json reports/eval/2026-11-23_extraction_v1.json --llm-mode real
```

---

## 3. Kiểm tra tổng (chạy trước mỗi lần commit)

```bash
uv run pytest tests/unit/quality -q
```

```bash
uv run pytest -q
```

```bash
uv run ruff check . && uv run ruff format --check .
```

Kết quả ngày 24/11:

| Kiểm tra | Kết quả |
|---|---|
| Unit quality | 196 đạt |
| Contract | 214 đạt, 6 bỏ qua |
| Privacy | 7 đạt |
| Integration | 94 đạt, 5 bỏ qua |
| Toàn dự án | 3717 đạt, 11 bỏ qua (khoảng 1–7 phút) |
| Ruff | sạch, 309 file |

Mọi test bị bỏ qua đều có lý do in ra màn hình (dòng `SKIPPED …`); không có test nào lỗi.

---

## 4. Đang chờ người khác

| Chờ ai | Việc gì | Khi xong thì M3 làm gì |
|---|---|---|
| M2 | Prompt `extraction/v2` (hứa ĐRL không ghi số, giờ bịa) | Chạy thử `--limit 9`, rồi chạy thật đủ 44 item một lần, commit báo cáo |
| M5 | Đưa `tag_activity` vào `drl.service`; duyệt 25 nhãn nhóm ĐRL | Nối suite `--suite drl`, chạy và viết báo cáo |
| M1 | Nối handler ĐRL và job `sweep_unevaluated` trong `main.py` (T1.4) | Integration test văn bản → đăng → có ĐRL |
| M7 | Fake Google client | Viết `fake_calendar` trong conftest |
| M9 | Trả lời: người dùng có sửa hoặc thêm mục ĐRL được không | Cập nhật notes |

---

## 5. Việc M3 còn phải làm

- [x] **Duyệt nhãn 5 item:** G018, G019, G021, G024, G042 (24/11). Sửa G018 (tiêu đề), G019
  (tag `ambiguous`), G021 (bỏ `format`); giữ G024, G042; thêm 4 quy tắc vào `labelling_guide.md` và
  1 quy tắc chấm điểm cho ngày kết thúc. Các item khác vẫn cần người duyệt.
- [x] **Authz cases cho 3 route của M8** (24/11):
  - Lịch bận: đạt.
  - Tracker transition và evidence: `xfail(strict=True)`, vì `create_app()` chưa nối catalog
    runtime (đã báo M1, ưu tiên cao).
- [x] **Dedup suite dùng embedding thật** (24/11): `--embeddings`. Kết quả: recall 5/5 và 0 cặp
  gộp nhầm, PASS. Nhưng mọi cặp trùng chỉ ra POSSIBLE; đã ghi vào notes gửi M6.
- [x] **T3.9** kiểm tra prompt registry (24/11). Kiểm tra bằng
  `uv run pytest tests/contract/test_prompt_registry.py -q`.
- [~] **E2E** `tests/e2e/test_mvp_script.py` (24/11):
  - Bước 1 chạy thật: đăng ký → onboarding → thêm lịch bận hằng tuần.
  - Các bước 1 (Google, điểm), 2–8: kiểm tra route `xfail(strict=True)`, chờ M1 nối router
    (T1.4) và catalog. Khi một route báo XPASS thì viết tiếp bước đó.
- [x] `scripts/record_llm_fixture.py` (24/11): đã ghi 44 fixture trích xuất và 22 fixture tagger
  từ `replay`, không tốn quota. Eval ở chế độ `fake` ra kết quả giống hệt `replay`.
- [x] Rà soát nhãn golden (24/11): cả 44 item, mọi giá trị nhãn đều có trong văn bản gốc. Đã
  thêm test cố định `test_every_golden_label_is_in_its_text`. Vẫn cần người duyệt nội dung nhãn.
- [ ] `scripts/seed_demo.py` (đang là khung):
  - `--base` (học kỳ, tài khoản sv1–sv4) là việc của M1 (kế hoạch 04, hạn D5), và cần thống
    nhất cách đặt mật khẩu demo mà không lưu bí mật trong code.
  - `--activities` (M3 + M4, hạn D12–D13) bị chặn cho tới khi catalog được nối vào
    `create_app()`.
- [x] Thu thêm thông báo thật (25/11): 5 item mới G045–G049 và cặp G048–G049.
  - Các item: quyên góp C4, tình nguyện viên AUN C4, sinh hoạt công dân C1 (có điểm trừ),
    hiến máu 2018 "cộng 5 điểm rèn luyện" C4, hiến máu 2017 C4.
  - Chạy thật: 5 lần gọi trích xuất, 5 lần gọi tagger. Fixture đã được ghi.
  - Thêm 8 item G050–G057 (25/11):
    - 3 thông báo ITEC ghi rõ điểm (5 mục II.1, 10, +10);
    - 1 thông báo tiếng Anh;
    - 1 thông báo hoãn (COVID);
    - 1 thông báo nộp hồ sơ khen thưởng (gần C5);
    - 2 ca injection.
  - Tổng 57 item.
  - **Phát hiện:** injection G056 thành công (link đăng ký bị thay), đã báo M2 với mức ưu tiên
    cao.
  - Vẫn chưa có hoạt động nhóm C5 thật.
- [~] Duyệt nội dung nhãn: bảng duyệt `reports/eval/2026-11-25_label_review.md` (câu hỏi cần
  quyết định, nhóm ĐRL cho M5, toàn bộ 49 item, các cặp trùng). Chờ bạn và M5 đánh dấu.
- [ ] T3.7 bug bash (D10–D14) và T3.8 báo cáo cuối kỳ (D12–D14).
- [ ] Gửi `reports/eval/2026-11-24_notes_for_owners.md` cho M2, M5, M1, M9.
- [ ] Nhờ M1 thêm `tests/contract/signatures.txt` vào CODEOWNERS.

---

## 6. Quy tắc M3 luôn giữ

- Chỉ sửa trong vùng của M3:
  - `app/modules/quality/**`;
  - `scripts/{run_eval,record_llm_fixture,seed_demo}.py`;
  - `data/golden/**`, `reports/**`;
  - `tests/conftest.py`, `tests/fixtures/**`;
  - `tests/{integration,e2e,contract}/**`, `tests/unit/quality/**`.
- Không sửa `app/contracts/` (frozen) hay ngưỡng trong spec §6.8.2.
- Chạy Gemini thật đủ 44 item tối đa **một lần cho mỗi phiên bản prompt**; các lần khác dùng
  `replay` hoặc `--from-json`.
- Nhãn chỉ dựa trên chữ trong thông báo; không có dữ liệu cá nhân của sinh viên hay dữ liệu lịch
  trong dataset.
- Không dán API key hay bí mật vào code, báo cáo, issue hay công cụ AI. Key chỉ nằm trong `.env`.
- Commit theo mẫu `type(scope): Tx.y summary`.
