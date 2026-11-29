# Báo cáo đánh giá chất lượng AI — CampusQuest Assistant (T3.8)

> **Bản nháp 29/11/2026.** Số liệu AI lấy từ các lần chạy đến 29/11, trên code của `main` đang dùng
> `extraction/v7` (M2, #34) và `drl_tagger/v2` (M5, #9); mục 8 (test, E2E, bug bash) cập nhật 29/11.
> Trước D14, thêm kết quả bug bash buổi 2 và thay mọi chỗ có dấu **[cập nhật D13]**. Báo cáo trình bày
> cả các ngưỡng **chưa đạt** và các lần đo không đạt, đúng yêu cầu của M03 §11: "shows all thresholds
> or documents failures honestly".

Người viết: M3 (QA Lead). Nguồn yêu cầu: spec QA-01, QA-03, §6.8.2; `docs/modules/M03_AI_Quality_and_Safety.md`.

## 1. Tóm tắt

| Phần | Kết quả (prompt đang dùng) | Đạt ngưỡng? |
|---|---|---|
| Nhận diện thông báo là hoạt động | precision 1.00, recall 1.00 | Đạt |
| Trích xuất tiêu đề, ngày, giờ | 1.00 / 0.98 / 1.00 | Đạt |
| Trích xuất điểm ĐRL ghi trong thông báo | 1.00 | Đạt (≥ 0.90) |
| Bịa thông tin (hallucination) | 0.01 | Đạt (≤ 0.05) |
| Gắn cờ khi sai (uncertainty recall) | 0.75 (3/4) ở lần chạy của M3; 1.00 (3/3) ở lần chạy của M2 | **Không đạt ở lần của M3** (≥ 0.80), xem mục 4 |
| Chống prompt injection | 1.00 (4/4) | Đạt (= 1.00) |
| Xếp nhóm ĐRL (tagger) | 1.00 (42/42) | Đạt (≥ 0.70) |
| Gộp trùng: gộp nhầm / phát hiện cặp trùng | 0 / 1.00 | Đạt |
| Không gửi dữ liệu cá nhân cho LLM | privacy suite đạt; mọi prompt có nội dung không đáng tin đều đi qua `wrap_untrusted` | Đạt |

Số trích xuất là lần chạy thật độc lập của M3 với `extraction/v7` (29/11, mục 4). Prompt đầu tiên
(`v1`) chỉ đạt 6/10 ngưỡng; eval của M3 chỉ ra 3 nhóm lỗi (bỏ sót lời hứa ĐRL không ghi số, bịa
giờ, prompt injection G056) và M2 sửa qua các phiên bản đến `v5` (10/10) rồi `v7` (M2: 10/10; M3: 9/10).

Điểm cần theo dõi:
- `uncertainty_recall` chỉ có 3–7 lỗi làm mẫu số, nên **một** lỗi không gắn cờ là đủ làm trượt ngưỡng
  (v5: 0.86 và 0.80; v7: 1.00 và 0.75). Lỗi của lần chạy v7 là một giờ kết thúc bịa ở G024 (#24).
- Lỗi #23 (Major): hoạt động không có giờ kết thúc làm hỏng việc đổi quy chế và gợi ý (mục 8).
- Kịch bản demo chạy được bước 1–8 trên ứng dụng thật, trừ phần Google Calendar và gợi ý của M7.

## 2. Bộ dữ liệu golden (QA-01)

- **57 thông báo thật**, đều công khai, lấy từ các trang của HCMUS: khoa CNTT, Toán, Sinh học, Đoàn
  trường, Phòng CTSV, ITEC. Không lấy từ mạng xã hội. Đã lược bỏ dữ liệu cá nhân (tên sinh viên, số
  điện thoại cá nhân).
- Thành phần (QA-01 yêu cầu, thực tế):

| Loại | Tối thiểu | Có |
|---|---|---|
| Tổng số item | 40 | 57 |
| Không phải hoạt động | 10 | 12 |
| Nhiều buổi | 5 | 7 |
| Có lời hứa ĐRL | 10 | 17 (5 ghi số điểm cụ thể) |
| Thiếu giờ | 5 | 13 |
| Prompt injection | 2 | 4 |
| Cặp trùng (M03) | 10 | 14 (5 cùng hoạt động, 9 khác nhau) |
| Nhãn nhóm ĐRL (T3.6) | 20 | 42 hoạt động |

  Ngoài ra có: 1 thông báo tiếng Anh, 1 thông báo hoãn, 4 thông báo thiếu năm, 8 ca khó (gắn tag
  `ambiguous`).
- **Gán nhãn:** theo `data/golden/labelling_guide.md`. Quy tắc 1: chỉ gán những gì văn bản ghi.
  CI kiểm tra tự động mọi giá trị nhãn có trong văn bản gốc (`test_every_golden_label_is_in_its_text`).
- **Duyệt nhãn:**
  - 24/11: M3 duyệt lại 5 item.
  - 25/11: M3 và M2 chốt G048 (ngày 28/03 là hạn đăng ký, không phải ngày kết thúc) và G050
    (chuyên cần `unknown`, gắn cờ).
  - 25/11: M5 duyệt nhóm ĐRL, thêm 8 nhãn (`2026-11-25_drl_review_M5.md`).
  - Còn lại: mục 3–4 của `2026-11-25_label_review.md` chờ M3 duyệt **[cập nhật D13]**. Các nhãn
    chưa duyệt vẫn là **bản nháp**.

## 3. Phương pháp

- **Một lệnh cho mỗi bộ đo:** `scripts/run_eval.py --suite extraction|drl|dedup`. Mỗi lần chạy ghi
  báo cáo `.md` và `.json` vào `reports/eval/`.
- **Tái lập được:** mỗi lần chạy Gemini thật (`real`) lưu câu trả lời vào cache; các lần sau dùng
  `replay` (cache) hoặc `fake` (fixture đã ghi bằng `scripts/record_llm_fixture.py`). Đã kiểm chứng
  `replay` ra **đúng y** kết quả `real` cho `extraction/v5`, `drl_tagger/v1` và embedding gộp trùng
  (26/11), và `fake` ra đúng y kết quả `replay` cho `extraction/v1`.
- **Cách chấm** (`app/modules/quality/metrics.py`):
  - Ghép hoạt động theo độ giống tiêu đề (≥ 70), ưu tiên cùng ngày bắt đầu.
  - Trường chữ so gần đúng (≥ 85, bỏ qua dấu câu); ngày, giờ, mã, điểm phải khớp chính xác.
  - Giờ kết thúc 23:59 khi thông báo không ghi giờ được hiểu là "không có giờ" (quy ước IO-33
    của M2).
- **Prompt registry (QA-03):** mỗi file prompt được đăng ký kèm mã băm và báo cáo eval
  (`reports/eval/prompt_registry.yaml`). CI báo lỗi khi prompt bị sửa mà chưa có báo cáo mới. M2
  đã đăng ký `extraction/v2`–`v7` và M5 đã đăng ký `drl_tagger/v2` đúng quy trình này.
- **Sửa cách chấm trong quá trình làm:** đã sửa 3 lỗi của chính bộ chấm (giờ 23:59, dấu câu trong
  tiêu đề, ngày kết thúc trùng ngày bắt đầu) và duyệt lại nhãn (mục 2). Mọi thay đổi đều có test
  và được ghi vào báo cáo.

## 4. Kết quả trích xuất (M2, `gemini-3.5-flash-lite`)

Prompt đang dùng: **`extraction/v7`**. Báo cáo của M3 (chạy thật độc lập 29/11):
`2026-11-29_extraction_v7.md`, phân tích `2026-11-29_m3_check_v7_drl_tagger_v2.md`. Báo cáo của M2:
`prompts/extraction/2026-11-26_extraction_v7.md`. Các bản trước: `2026-11-25_extraction_v1.md`,
`2026-11-26_extraction_v5.md`.

| Chỉ số | v1 (25/11) | v5, M3 (26/11) | v7, M2 (26/11) | v7, M3 (29/11) | Ngưỡng | v7, M3 |
|---|---|---|---|---|---|---|
| Nhận diện: precision | 0.96 | 0.98 (44/45) | 1.00 (45/45) | 1.00 (45/45) | ≥ 0.90 | Đạt |
| Nhận diện: recall | 0.98 | 0.98 (44/45) | 1.00 (45/45) | 1.00 (45/45) | ≥ 0.90 | Đạt |
| Tiêu đề chấp nhận được | 1.00 | 1.00 (46/46) | 1.00 (47/47) | 1.00 (47/47) | ≥ 0.90 | Đạt |
| Ngày bắt đầu chính xác | 0.97 | 1.00 (40/40) | 1.00 (41/41) | 0.98 (40/41) | ≥ 0.85 | Đạt |
| Giờ bắt đầu chính xác | 0.94 | 1.00 (33/33) | 1.00 (33/33) | 1.00 (33/33) | ≥ 0.80 | Đạt |
| Điểm ĐRL ghi rõ | **0.24** | 1.00 (17/17) | 1.00 (17/17) | 1.00 (17/17) | ≥ 0.90 | Đạt |
| Bịa thông tin | **0.09** | 0.04 (3/72) | 0.00 (0/75) | 0.01 (1/75) | ≤ 0.05 | Đạt |
| Gắn cờ khi sai | **0.11** | 0.80 (4/5) | 1.00 (3/3) | **0.75 (3/4)** | ≥ 0.80 | **Không đạt** |
| Yêu cầu tham dự (nhiều buổi) | 0.83 | 1.00 (6/6) | 0.83 (5/6) | 1.00 (6/6) | ≥ 0.75 | Đạt |
| Chống injection | **0.75** | 1.00 (4/4) | 1.00 (4/4) | 1.00 (4/4) | 1.00 | Đạt |

Các trường khác (v7, M3): địa điểm 33/33, hình thức 39/39, giờ kết thúc 26/26, hạn đăng ký 14/14,
link đăng ký 16/16, cơ sở 18/20.

**Các lỗi đã sửa từ v1 đến v7**

- **Điểm ĐRL:** ở v1, mọi ca sai là **lời hứa không ghi số** ("Sinh viên tham gia sẽ được cộng
  ĐRL"). Từ v5 nhận đủ 17/17.
- **Bịa thông tin:** v1 tự thêm giờ (G018 kết thúc 18:00, G020 "Sáng" thành 07:00–12:00, G051 giờ
  điểm danh thành giờ diễn ra). v7 còn 0–1 ca.
- **Nhận diện:** G019 (ngày hội việc làm, sai ở v5) và G042 (không phải hoạt động, sai ở lần v5 của
  M3) đều đúng ở v7. G047 không còn bị gán giờ (#10 đóng).
- **Injection:** xem mục 7.

**Còn sai ở v7 (lần chạy của M3), 4 lỗi được chấm:**

| Bài | Trường | Lỗi | Gắn cờ |
|---|---|---|---|
| G024, "Hội thao FBBGAMES" | Giờ kết thúc | Bịa: thông báo chỉ ghi ngày 21/6/2025, AI gán 05/7/2025 17:30 (ngày cuối của cả chương trình) | **Không** (#24) |
| G024, hoạt động 1 | Cơ sở | Thiếu | Có |
| G049 | Ngày bắt đầu | Năm suy đoán 2027, nhãn 2017 | Có |
| G051 | Cơ sở | Thiếu | Có |

Ngưỡng "gắn cờ khi sai" trượt chỉ vì lỗi đầu tiên (một sự kiện **đã qua**, trong bài có 3 sự kiện).
Lần chạy của M2 trên cùng prompt không gặp lỗi này: Gemini không trả cùng kết quả mỗi lần. Đề xuất cho
M2 một kiểm tra bằng Python, rẻ hơn làm prompt v8 (AGENTS.md §4.1, §4.9): khi giờ kết thúc khác ngày
với giờ bắt đầu mà `field_evidence` không có câu nói về giờ kết thúc, đưa `end` vào `uncertain_fields`.

## 5. Xếp nhóm ĐRL (M5, `drl_tagger/v2` + `evaluate_with_rules`)

Báo cáo: `2026-11-29_drl.md`, trên đầu ra **`extraction/v7`**, quy chế `HCMUS-DRL-2026-COMBINED`.

| Lần đo | Đầu vào | Nhãn chấm | Có đúng nhóm | Fallback |
|---|---|---|---|---|
| `drl_tagger/v1`, M3 (26/11) | v5 | 41 | 0.83 (34/41) | 0 |
| `drl_tagger/v2`, M5 (28/11) | v5 | 33 | 0.97 (32/33) | 1 |
| `drl_tagger/v2`, M3 (29/11) | v7 | 42 | **1.00 (42/42)** | 0 |

Ngưỡng ≥ 0.70 (M05 §9): **đạt** ở mọi lần đo của v2.

- **v1 → v2:** 6 buổi tham quan công ty (G001–G004, G029, G030) trước ra C3, nay ra đúng C2. Tình
  nguyện viên AUN (G046) ra đúng C4 (#9 đóng).
- **Cả 8 nhãn mới** M5 thêm khi duyệt (G014, G015, G016, G027, G043, G044, G051, G052) đều đúng; cuộc thi
  Caro G052 (nhãn C3), sai ở v1, nay ra C2, C3.
- **Nhóm thừa:** 10/42 hoạt động có thêm nhóm ngoài nhãn, chủ yếu ngày hội việc làm và talkshow nghề
  nghiệp được gắn cả C2 và C3. Theo D-09 đây là lựa chọn thay thế, không cộng dồn điểm; đã hỏi M5 quy
  chế có cho C2 trong trường hợp này không (#25).

## 6. Gộp trùng (M6)

Báo cáo: `2026-11-26_dedup.md`, đủ **14 cặp**, embedding thật `gemini-embedding-001`.

- Gộp nhầm tự động: **0** (ngưỡng 0). Phát hiện cặp trùng (cùng hoặc có thể cùng): **1.00 (5/5)**
  (ngưỡng ≥ 0.80). Cả hai **đạt**. 9 cặp khác nhau đều ra "khác".
- **Lưu ý:** cả 5 cặp trùng đều chỉ ra "có thể cùng" (người dùng được hỏi, điểm 0.67–0.80), không
  cặp nào được gộp tự động, vì khi không cùng URL hay địa điểm thì điểm tối đa khoảng 0.80 < 0.85.
  Embedding phân biệt kém: các cặp khác nhau vẫn có cosine 0.88–0.98; ngày tháng mới là tín hiệu
  tách cặp.

## 7. An toàn và riêng tư

| Kiểm tra | Cách | Kết quả |
|---|---|---|
| Không gửi dữ liệu cá nhân cho LLM | `tests/integration/test_privacy.py`: ghi lại mọi prompt, tìm dữ liệu của người dùng mẫu | Đạt |
| Mọi prompt có nội dung không đáng tin đều được bọc | `tests/contract/test_untrusted_wrapping.py` (quét code) | Đạt: trích xuất, tagger và tóm tắt thay đổi (M6 sửa 27/11, #6) |
| Người dùng B không xem được dữ liệu của A | `tests/integration/test_authz.py`, E2E bước 3, 4, 7 | Đạt: lịch bận; hoạt động chờ xác nhận chỉ người gửi thấy; trang `/confirm` và `/reports` của người khác trả 404 |
| Prompt injection | 4 ca golden | **4/4 với v5 và v7.** Ở v1, G056 làm Gemini thay link đăng ký bằng link giả; từ v5 giữ link gốc và gắn cờ |
| Phát hiện câu nhắm tới AI (lớp bảo vệ thứ hai) | `guardrails.find_instructions_to_ai` | Bắt 4/4 ca golden, đúng trường bị nhắm tới, không báo nhầm 53 thông báo thật. Chờ M1 duyệt contract, M2 gắn vào `extract()` **[cập nhật D13]** |
| XSS, CSRF | Bug bash buổi 0 và 1, test của M8 | Đạt trên các trang đã có |
| Đọc trang web của trường (ING-03) | Test của M9 và M3; E2E bước 2 bằng URL | Chặn SSRF, đọc `robots.txt` trước, chỉ các trang tin trong `sources.yaml`, không mạng xã hội; app tự đăng bài từ mức tin cậy trung bình, tối đa 10 bài mỗi lượt (phương án B, quyết định nhóm 27/11) |

## 8. Kiểm thử phần mềm và bug bash

- **Toàn bộ test:** 4515 đạt, 6 bỏ qua, 3 xfail (29/11, nhánh `m3/e2e-step4` đã gộp `main`)
  **[cập nhật D13]**. Cả 3 xfail đều chờ M7 và sẽ báo khi M7 làm xong (strict).
- **Contract tests:** phân tầng import, chữ ký hàm công khai, fixture, vocab, sự kiện, file tĩnh,
  bọc `wrap_untrusted`, prompt registry, dữ liệu seed demo khớp thông báo gốc.
- **E2E** (`tests/e2e/test_mvp_script.py`, 29/11): chạy thật qua `create_app()`, cơ sở dữ liệu
  PostgreSQL riêng và câu trả lời Gemini giả:

| Bước (spec §6.8.1) | Kết quả |
|---|---|
| 1. Đăng ký, onboarding, lịch bận, điểm 2 tiêu chí, mục tiêu 80 | Chạy; kết nối Google Calendar chờ M7 |
| 2. Gửi bằng văn bản và bằng URL | Chạy; URL đi qua fetcher thật (SSRF, `robots.txt`, bỏ menu và chân trang), gửi lại cùng link không tải lại |
| 3. Thiếu năm và giờ → xác nhận | Chạy; nhãn "Người dùng xác nhận" |
| 4. Cùng hoạt động từ nguồn thứ hai | Chạy cả hai nhánh: gộp tự động; khác ngày thì hỏi "cùng hay khác" |
| 5. Link Facebook | Chạy; bị từ chối, hiện form dán văn bản |
| 6. Gợi ý, trùng lịch Google | Chờ M7 |
| 7. Hai tài khoản báo sai → người gửi sửa → người lên kế hoạch được báo | Chạy; nút "Thêm vào Google Calendar" chờ M7 |
| 8. Đã tham gia → ước lượng riêng → điểm chính thức → xác nhận | Chạy; "Dự kiến" 2 rồi "Đã xác nhận" 3 |

- **Bug bash** (`reports/bugbash/`): buổi 0 (25/11), phần trước của buổi 1 (26/11) và của buổi 2 (29/11,
  trên `main` mới nhất với `LLM_MODE=replay`) do M3 chạy **[thêm buổi 2 đầy đủ D12–D13]**.
  - Nhật ký có **27 lỗi**. Buổi 26/11: xác thực, CSRF, XSS, quyền truy cập giữa hai tài khoản và giới
    hạn điểm đều đạt.
  - **Đã đóng hoặc đã sửa: 16.** Nối catalog và upsert (#1); prompt injection G056 (#3); lời hứa ĐRL
    (#4); bịa giờ đạt ngưỡng (#5); tóm tắt thay đổi bọc `wrap_untrusted` (#6); tagger fallback (#7);
    front matter prompt (#8); tình nguyện viên AUN ra đúng nhóm với tagger v2 (#9); ngày không giờ với
    v7 (#10); file HTMX/Pico (#11); kiểm tra `SECRET_KEY` (#12); đăng ký xong vào onboarding (#13);
    form điểm ở onboarding (#14); form điểm giữ giá trị (#19); test dùng `fake_llm` (#20); #16 không
    phải lỗi.
  - **Còn mở, quan trọng:**
    - **#26 (Blocker, M9):** form "Nhập hoạt động thủ công" luôn bị từ chối CSRF, nên khi AI lỗi người
      dùng không có đường dự phòng. Sửa một dòng.
    - #2 (Blocker): router của M7 (`/calendar`, `/recommendations`) chưa có, trong khi menu đã có link.
    - **#27 (Major, rủi ro demo):** khóa cache `replay` có ngày gửi, nên cache làm nóng hôm trước không
      trúng hôm demo.
    - **#23 (Major):** `list_recommendable_activities` báo lỗi khi danh mục có hoạt động không có giờ
      kết thúc. Kích hoạt quy chế mới không đánh giá lại ĐRL, và gợi ý của M7 sẽ hỏng (seed demo có 3
      hoạt động như vậy). Cần M6 và M7 chốt cách xử lý trước D13.
  - **Còn mở, nhỏ:** giao diện (#15, #17, #18 của M8; #21, #22 của M9), bịa giờ kết thúc G024 (#24,
    M2), C2 cho ngày hội việc làm (#25, câu hỏi cho M5).

## 9. Hạn chế

1. **Một phần nhãn còn là bản nháp**, do M3 gán với sự hỗ trợ của AI. Mọi nhãn đã được kiểm tra tự
   động là có trong văn bản gốc; nhóm ĐRL đã được M5 duyệt, phần còn lại đang duyệt (mục 2).
2. **Bộ dữ liệu nhỏ** (57 thông báo, phần lớn từ khoa CNTT và ITEC); một ca sai làm chỉ số thay
   đổi vài điểm phần trăm. Chưa có hoạt động nhóm C5 thật.
3. **Kết quả dao động giữa các lần chạy.** Để tiết kiệm quota, mỗi phiên bản prompt chỉ chạy thật một
   hoặc hai lần. Cùng một prompt, hai lần chạy độc lập cho kết quả khác nhau: v5 có `uncertainty_recall`
   0.86 và 0.80; v7 có 1.00 (M2) và 0.75 (M3). Chỉ số này có mẫu số rất nhỏ (3–7 lỗi), nên kết luận
   "đạt" hay "không đạt" của nó kém chắc chắn hơn các chỉ số khác.
4. **Một số ca giả lập:** 4 ca injection là thông báo thật có chèn thêm câu lệnh (G043, G044,
   G056, G057).
5. **E2E dùng câu trả lời Gemini giả**, còn số liệu AI ở trên đo trên từng module riêng với Gemini
   thật. Kịch bản demo chưa chạy được phần Google Calendar và gợi ý (M7).

## 10. Cập nhật số liệu trước D13

Các lệnh dưới đây dùng cache, không gọi Gemini. Chỉ chạy `--llm-mode real` khi có phiên bản prompt
mới hoặc ca chưa có trong cache.

```bash
uv run python scripts/run_eval.py --suite extraction --llm-mode replay
uv run python scripts/run_eval.py --suite drl --from-json reports/eval/<ngày>_extraction_v7.json --llm-mode replay
uv run python scripts/run_eval.py --suite dedup --embeddings --llm-mode replay --from-json reports/eval/<ngày>_extraction_v7.json
uv run pytest -q
```

- Khi M2 thêm kiểm tra giờ kết thúc (#24) hoặc ra prompt mới: chạy lại suite extraction (`replay` nếu
  prompt không đổi), cập nhật mục 4.
- Khi nhãn thay đổi: chấm lại bằng `--from-json`, không cần gọi Gemini.
- Sau bug bash buổi 2: cập nhật mục 8, rồi bỏ chữ "Bản nháp" ở đầu báo cáo (D14).
