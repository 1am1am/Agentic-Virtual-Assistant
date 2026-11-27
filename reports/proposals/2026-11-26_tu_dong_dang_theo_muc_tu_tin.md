# Bàn nhóm: tự động đăng hoạt động lấy từ trang HCMUS theo mức tự tin của AI

Người soạn: M3 (QA Lead). Ngày: 26/11/2026. Trạng thái: **nhóm đã chọn phương án B (27/11/2026)**,
đã có code trên nhánh `m3/ing03-source-links` (mục 8).
Liên quan: `reports/proposals/2026-11-26_ING-03_tu_dong_lay_thong_bao.md` (ING-03).

## 1. Câu hỏi cần quyết

Hiện ứng dụng đọc các trang tin của FIT, HCMUS, Đoàn trường và FBB **mỗi 3 giờ** và liệt kê bài
mới ở trang `/sources`. Sinh viên phải bấm "Gửi thông báo này" thì bài mới được trích xuất, và người
bấm là người xác nhận các thông tin AI chưa chắc (phương án C, nhánh `m3/ing03-source-links`).

Đề xuất mới: **ứng dụng tự trích xuất bài mới và tự đăng khi AI đủ tự tin; chưa đủ tự tin thì không
đăng.** Nhóm cần chọn ngưỡng "đủ tự tin" (mục 4).

## 2. Ba điều cần biết trước khi chọn

1. **AI không trả ra phần trăm tự tin.** Phần trích xuất (M2) gắn cho mỗi hoạt động một trong 3
   mức, do **Python tính** từ các tín hiệu quan sát được (spec §6.6.3, `extraction/confidence.py`),
   không phải Gemini tự chấm:

   | Mức | Khi nào |
   |---|---|
   | Cao | Có tiêu đề, ngày, giờ, địa điểm (hoặc là hoạt động online), hình thức; năm ghi rõ; không có cảnh báo chất lượng |
   | Trung bình | Thiếu đúng **một** trong: giờ bắt đầu, địa điểm, hình thức, hoặc năm phải đoán |
   | Thấp | Thiếu tiêu đề hoặc ngày, giá trị mâu thuẫn, hoặc thiếu từ hai thứ trở lên |

   Ngoài mức tự tin, mỗi hoạt động còn có **danh sách trường chưa chắc** (ví dụ điểm ĐRL, địa
   điểm, giờ), kèm lý do tiếng Việt.

2. **Luật hiện tại của dự án cấm đăng thông tin chưa chắc khi chưa có người xác nhận.**
   - AGENTS.md §4.4 ("most important"): "Never publish uncertain AI output silently."
   - M09, Hard rules: "uncertain fields are never published without the submitter's confirmation."
   - Bài tự lấy không có người gửi, nên không có ai xác nhận.

3. **Chưa đăng được gì cho tới khi M6 và M1 nối bước lưu hoạt động** (`_bind_catalog_upsert`,
   decisions.md, T1.4 phần 2). Đây cũng là điều kiện của luồng gửi thông báo hiện có.

## 3. Số liệu: AI tự tin cao thì đúng tới đâu?

Đo trên lần chạy Gemini thật của M3 với prompt `extraction/v5` (26/11, 57 thông báo golden), ra
53 hoạt động:

| Mức tự tin | Có trường chưa chắc? | Số hoạt động | Lỗi **không** được gắn cờ | Lỗi đã gắn cờ (người xác nhận sẽ sửa) | Không phải hoạt động |
|---|---|---|---|---|---|
| **Cao** | Không | **9 (17%)** | **0** | 0 | 0 |
| Trung bình | Có (cả 14) | 14 (26%) | 1 (G047: bịa giờ kết thúc) | 1 (G047: giờ bắt đầu) | 0 |
| Thấp | Có (cả 30) | 30 (57%) | 0 | 3 (G018 giờ kết thúc, G024 và G051 địa điểm) | 1 (G042) |

Đọc bảng:

- **Mức cao không có lỗi nào** trong 9 hoạt động, và không có trường nào chưa chắc. Nhưng chỉ
  khoảng **1/6** số bài đạt mức này.
- **Mọi hoạt động mức trung bình và thấp đều có trường chưa chắc.** Trường hay chưa chắc nhất:
  điểm ĐRL (38 lần), địa điểm (30), giờ bắt đầu (24), hình thức (11).
- Nếu đăng cả mức trung bình mà không ai xác nhận, sinh viên sẽ thấy **giờ bịa của G047** và các
  trường chưa chắc khác (thường là điểm ĐRL) như thông tin thật.
- Bộ golden nhỏ (57 thông báo) và có chọn lọc, nên tỉ lệ thật trên trang tin có thể khác.

## 4. Các phương án

| | A. Chỉ đăng mức cao (đề xuất của M3) | B. Đăng từ mức trung bình | C. Giữ như hiện tại |
|---|---|---|---|
| Đăng tự động khi | Mức **cao** và **không có** trường chưa chắc | Mức cao hoặc trung bình | Không bao giờ |
| Bài còn lại | Không đăng; vẫn nằm trên `/sources` với nhãn "Cần người xác nhận" để sinh viên gửi và xác nhận | Không đăng (mức thấp) | Sinh viên tự bấm "Gửi" trên `/sources` |
| Theo số liệu golden | Khoảng 17% bài tự đăng, không có lỗi | Khoảng 43% bài tự đăng, có bài sai (G047) | 0% tự đăng |
| Đúng luật §4.4 và M09? | **Có** (không có gì chưa chắc để xác nhận) | **Không**: cần Tech Lead đổi luật | Có |
| Đổi contract hoặc dữ liệu | Có: hoạt động không có người gửi (`created_by` rỗng), nhãn nguồn "Tự động từ trang của trường" | Như A, cộng đổi luật | Không |
| Chi phí Gemini | Mỗi bài mới: 1 lệnh trích xuất, cộng tagger ĐRL. Lần quét đầu khoảng 64 bài; sau đó vài bài mỗi ngày | Như A | Chỉ khi sinh viên gửi |
| Việc thêm | M9 khoảng 1,5 ngày; M6 kiểm tra đường đăng không có người gửi; M3 test | Như A, cộng sửa tài liệu luật | Không |

## 5. Rủi ro chung khi tự đăng (A và B)

- **Bài cũ và bài không phải hoạt động:** trang tin có cả danh sách, thời khóa biểu, học bổng. Phần
  nhận diện "có phải hoạt động" của v5 sai 1/45 trên golden (G042). Bài đã qua ngày thì hệ thống
  đánh dấu `is_past_event`; cần quy định không tự đăng bài đã qua.
- **Báo sai sau khi đăng:** sinh viên vẫn báo sai được (2 người báo thì hiện banner), nhưng **không
  có người gửi để duyệt báo sai.** Cần chọn người xử lý (ví dụ: tự ẩn hoạt động khi có 2 báo sai).
- **Prompt injection:** nội dung trang web là dữ liệu không đáng tin. v5 đạt 4/4 ca injection trên
  golden; lớp `guardrails.find_instructions_to_ai` (chờ M1 duyệt) nên bắt buộc với bài tự lấy, và
  bài bị gắn cờ injection thì không tự đăng.
- **Quota Gemini:** cần trần số bài tự trích xuất mỗi lần quét (đề xuất 10) để không vượt
  `llm_max_calls_per_minute`.

## 6. Đề xuất của M3

1. Chọn **A**: chỉ tự đăng khi mức **cao** và **không có trường chưa chắc**, không phải bài đã qua,
   không bị gắn cờ injection. Bài còn lại vẫn ở `/sources` để sinh viên gửi và xác nhận.
2. Hiển thị rõ nhãn nguồn "Tự động từ trang của trường" trên hoạt động tự đăng (AGENTS.md §4.7:
   tách bạch giá trị AI và giá trị người dùng xác nhận).
3. Làm **sau khi** bước lưu hoạt động được nối (mục 2.3) và sau khi PR phương án C được merge.
4. Đo lại bảng ở mục 3 với bài tự lấy thật sau một tuần chạy, trước khi cân nhắc nới ngưỡng.

## 7. Cần nhóm trả lời

1. Chọn phương án **A**, **B** hay **C**?
2. Nếu A hoặc B: ai duyệt báo sai cho hoạt động không có người gửi?
3. Tech Lead có đồng ý đổi contract (hoạt động không có người gửi) không? Nếu chọn B: có đồng ý sửa
   luật AGENTS.md §4.4 không?

## 8. Quyết định của nhóm (27/11/2026) và cách đã làm

Nhóm chọn **phương án B**. Tech Lead (M1) đồng ý đổi luật AGENTS.md §4.4 và luật cứng của M09, và tự
sửa hai tài liệu đó. Ba câu hỏi ở mục 7 được trả lời như sau:

1. **Phương án:** B. App tự đăng bài từ mức tự tin **trung bình** trở lên.
2. **Báo sai trên hoạt động không có người gửi:** khi số người báo sai một mục đạt ngưỡng (mặc định
   **20**, `report_threshold_users_no_submitter` trong `data/config/verification.yaml`) thì hiện banner
   cảnh báo. Không ai duyệt, và app **không tự thay** giá trị bị báo sai
   (`auto_apply_when_submitter_deleted: false`).
3. **Trang chi tiết:** hoạt động tự đăng được hiển thị như mọi hoạt động đã đăng, không thêm nhãn
   "AI chưa chắc". Mỗi trường vẫn có nhãn nguồn "AI trích xuất", và danh sách trường chưa chắc kèm
   lý do vẫn được lưu trong cơ sở dữ liệu.

Cách làm (`data/config/sources.yaml`, mục `auto_publish`):

- Sau mỗi lần đọc trang nguồn (mỗi 3 giờ và khi khởi động), app lấy tối đa **10 bài mới**, mỗi lần
  một bài của từng nguồn. Mỗi bài tốn 1 lệnh trích xuất và tagger ĐRL. Bước này chỉ chạy khi app dùng
  Gemini thật (`LLM_MODE=real`).
- Python quyết định bằng `pipeline.auto_publish_refusal_vi`. Bài **không** được tự đăng khi:
  - mức tự tin thấp;
  - hoạt động đã diễn ra (theo cờ của AI hoặc theo ngày, Python so sánh);
  - đó là thông báo hủy hoặc dời lịch.
- Bài không được đăng vẫn nằm trên `/sources` kèm lý do, và sinh viên vẫn gửi được để tự xác nhận.
  Bài đã đăng có link "Đã tự đăng".
- Nếu tải bài thất bại (ví dụ robots.txt), app ghi lại và không thử lại. Nếu trích xuất thất bại
  (AI bận), app không ghi gì, nên lần sau sẽ thử lại.
- Hoạt động nghi trùng với hoạt động đã có (M6 trả về `possible`) không có ai để hỏi, nên được giữ
  ở trạng thái chờ và không công khai.

Còn mở: lớp phát hiện câu lệnh chèn cho AI (`guardrails.find_instructions_to_ai`, PR của M3) chưa được
merge, nên chưa được dùng để chặn tự đăng. `extraction/v5` đạt 4/4 ca injection trên golden.
