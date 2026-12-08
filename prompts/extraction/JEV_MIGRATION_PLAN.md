# Kế hoạch chuyển CampusQuest M2 sang Jev của TypeSafe

Ngày lập **07/12/2026**. Mốc nghiệm thu VPS **`694f0aa`**, đã lưu kết quả trên `main` qua **#131**. **M2 đã chuyển sang Jev v23 trên production.** Một người triển khai xuyên suốt và có quyền sửa các module liên quan. M1, M2, M3, M6 và M9 trong kế hoạch là đầu mối kỹ thuật để đối chiếu trách nhiệm, giao diện và bộ test. [Quy tắc repo](../../AGENTS.md) · [Phạm vi M2](../../docs/modules/M02_AI_Extraction.md#12-ai-coding-assistant-handoff)

## 1. Đích đến và phạm vi

- **Jev chính thức của TypeSafe chạy cả `classify` và `extract`.** Jev xác định bài có hoạt động, chọn các hoạt động riêng, nối bằng chứng với từng hoạt động và phân loại chuyên cần, hủy hoặc hoãn. Python lấy giá trị từ nguồn, chuẩn hóa, kiểm chứng và dựng kết quả.
- **Gemini chỉ đề xuất ứng viên bị bỏ sót trong đoạn đã khoanh.** Mỗi yêu cầu chỉ xét một hoạt động, một trường và một đoạn nguồn. Python xác thực ứng viên, rồi Jev chọn lại. Kết quả chỉ được sử dụng khi benchmark chứng minh phần hỗ trợ có lợi.
- **Dùng contract hiện hành làm ranh giới.** M2 trả `ExtractionResult` và `NormalizedActivity`, giữ phần lịch gốc trong `notice.original_*`. M9 tiếp tục hỏi người gửi khi có trường cần xác nhận, M6 xử lý ghi nhận hoặc thay đổi hoạt động. DB và giao dịch hiện tại đủ cho vòng thử đầu tiên. Nếu cần mở rộng nguồn hoặc DTO, owner gửi change request theo doc 03. [Contract extraction](../../app/contracts/extraction.py) · [Ranh giới module](../../docs/handoff/Module_IO_Rules.md) · [Quy trình đổi contract](../../docs/03_API_and_Integration_Contracts.md#10-contract-change-process)
- **Hai mốc nghiệm thu.** Mốc M2 hoàn thành khi Jev chạy chính trên VPS, kể cả khi tắt Gemini hỗ trợ. Mốc hạ tầng toàn hệ thống hoàn thành khi các tác vụ Gemini ngoài M2 đã có đường thay thế được nghiệm thu và dashboard chỉ còn ghi nhận Gemini ở khâu đề xuất ứng viên. Bảng kiểm kê ở mục 7 quy định việc còn lại theo owner.

Mốc hiện tại là `extraction/v7`. Báo cáo G024 đạt 10/10 ngưỡng trên 57 mẫu replay từ phản hồi Gemini đã lưu, với một lượt G024 không dùng cache. Dùng mốc này để so chất lượng. Đo độ trễ và token bằng các lượt gọi thật trên cùng VPS. [Báo cáo v7](2026-11-29_extraction_v7_g024.md) · [Tiêu chí M2](../../docs/modules/M02_AI_Extraction.md#11-acceptance-criteria)

## 2. Thiết kế luồng trích xuất

`Thông báo công khai → Python tạo ứng viên → Jev xác định hoạt động → Jev gán trường → Python kiểm chứng và normalize → ExtractionResult → M9 → M6`

| Khâu | Công việc | Điều kiện đầu ra |
| --- | --- | --- |
| **Chuẩn bị nguồn** | Đọc `raw_text` và `reference_date` theo IO-57. Dùng quy trình làm sạch và xử lý chỉ dẫn chèn vào nội dung hiện có. Lập vị trí trên một bản văn bản sạch đã lọc, trước khi escape hoặc bọc bằng `wrap_untrusted()`. Nếu khâu che thông tin thay đổi độ dài, giữ ánh xạ vị trí thống nhất với bản gửi model. | Trích dẫn được cắt lại từ đúng bản nguồn. Văn bản thông báo đi trong dữ liệu `state` hoặc khối đã bọc. Câu hỏi và tiêu chí do chương trình tạo. [Chuẩn bị prompt](../../app/modules/extraction/prompt.py) · [IO-57](../../docs/handoff/Module_IO_Rules.md#11-llm-input-allowlist-privacy) |
| **Tạo ứng viên** | Tách tiêu đề, đề mục, dòng lịch, đoạn và câu. Mỗi ứng viên có ID ổn định trong bài, vị trí bắt đầu/kết thúc, loại trường và mục chứa nó. Tìm tên hoạt động, ngày/giờ, địa điểm, URL, điều kiện tham gia, chuyên cần, câu ĐRL, câu thay đổi lịch. Đánh dấu các vai trò có thể có như hạn đăng ký, lịch gốc và lịch mới. Tái sử dụng bộ ngày giờ, từ vựng, kiểm URL và logic theo ngày đã có. | Từng giá trị có đoạn nguồn xác thực được. Giữ được ứng viên cho ngày thiếu năm, ngày không ghi giờ, nhiều buổi và một mục độc lập trong chương trình lớn. [Logic nhóm theo ngày](../../app/modules/extraction/agenda.py) · [Kiểm tra nguồn](../../app/modules/extraction/validate.py) |
| **Jev xác định hoạt động** | Dùng `Noul` để đánh giá bài có thông báo hoạt động và đánh giá theo từng ứng viên tiêu đề hoặc mục. Tách hoạt động riêng khỏi tiết mục, buổi thuộc cùng hoạt động, phần giới thiệu và bài tổng kết. Python loại trùng theo bằng chứng, giữ các mục độc lập và áp giới hạn 5 hoạt động theo contract. | Chỉ trả `not_activity` khi có căn cứ rõ. Bài có tín hiệu hoạt động nhưng thiếu ứng viên đủ để dựng bản ghi đi theo lỗi hoặc bất định hiện có. [Trạng thái pipeline](../../app/modules/ingestion/pipeline.py#L438) |
| **Jev gán trường** | Theo từng hoạt động, đưa các phương án cùng phạm vi vào `Choice` và dùng `Noul` đánh giá có phương án phù hợp khi trường có thể thiếu. Dùng các câu hỏi riêng cho chuyên cần, notice và vai trò ngày giờ. Gộp câu hỏi độc lập của các hoạt động trong một request khi vừa giới hạn. Tạo request tiếp theo khi kết quả chọn hoạt động thực sự quyết định ứng viên được hỏi. | Chỉ nhận ID trong tập ứng viên đã đưa. Đo và hiệu chỉnh ngưỡng trên dữ liệu phát triển. Thiếu căn cứ hoặc hai phương án xung đột thì giữ bất định. [Cách Jev xử lý Choice và câu hỏi phụ thuộc](https://docs.typesafe.ai/primitives) |
| **Dựng và kiểm chứng** | Dựng `ExtractionOutputLLM` từ ứng viên đã xác minh để tái sử dụng `normalize_with_warnings()`. Python đọc ngày, giờ và số điểm ghi rõ, kiểm tra vai trò và phạm vi đoạn, đối chiếu quy định ĐRL, chuẩn hóa lịch sang UTC và tạo tóm tắt tiếng Việt tối đa 400 ký tự từ dữ kiện đã kiểm chứng. | Giữ `start_has_time`, lịch cũ và mới, `field_evidence`, `uncertain_fields` và cờ xác nhận đúng contract. ĐRL có lời hứa nhưng chưa ghi số vẫn giữ được lời hứa nếu nguồn có căn cứ. [Bộ chuẩn hóa](../../app/modules/extraction/normalize.py) · [Quy tắc tóm tắt và bằng chứng](../../docs/modules/M02_AI_Extraction.md#7-main-processing-flow) |

**Phạm vi bằng chứng là điều kiện bắt buộc.** Một giá trị hợp lệ trong toàn bài chỉ được gán nếu thuộc đúng mục hoặc nguồn nêu rõ áp dụng chung. Giữ riêng ngày giờ sự kiện, hạn đăng ký và lịch gốc của notice. Với G024, phải giữ đủ ba hoạt động, để hội thao 21/06 chưa rõ giờ và gán đúng hai khung giờ ngày 05/07. Với bài có hai mục mà một mục bị hủy, chỉ mục đó mang notice. Nếu bài có notice và vẫn còn dấu hiệu một mục riêng chưa dựng được, đánh dấu `invalid` cho lần xử lý đó. Catalog dùng số hoạt động trong batch để quyết định có thể áp notice tự động hay cần xác nhận. [Hồi quy G024](2026-11-29_extraction_v7_g024.md) · [Điều kiện áp notice ở Catalog](../../app/modules/catalog/service.py#L2216)

### Nguồn HTML và link

Thử trực tiếp trên bộ đọc HTML của `main` với bài tổng hợp cho thấy nhãn nút “Register here” đi vào văn bản trong khi URL đích bị mất. Cả 16 URL đăng ký có nhãn trong golden đều xuất hiện nguyên văn trong văn bản, và harness chuyển mẫu thành đầu vào text. M9 bổ sung fixture từ HTML qua ingestion với nút đăng ký, bảng nhiều hàng, đề mục và ngày của từng hàng. Giữ URL hợp lệ cùng ngữ cảnh của nó trong dữ liệu đầu vào đã được review. Nếu text hiện tại đủ chứa dữ liệu rõ ràng, đo trên DTO hiện có trước. Nếu phải chuyển thêm metadata HTML có kiểu riêng, M1 và M9 mở change request cùng M2. [Đọc nội dung chính](../../app/modules/ingestion/content.py#L358) · [Dựng đầu vào golden](../../app/modules/quality/extraction_eval.py#L39)

## 3. Gemini đề xuất ứng viên theo đoạn nguồn

### Điều kiện gọi

1. M2 đã xác định **hoạt động và trường cụ thể**. Bộ tìm kiếm đã khoanh được một đoạn đã làm sạch thuộc hoạt động đó.
2. Có tín hiệu rằng thông tin **nằm trong đoạn**, chẳng hạn câu “chuyển sang” có cụm ngày giờ mà parser chưa nhận ra, hoặc tiêu đề “Đăng ký” đi kèm một giá trị có thể xác thực. Ứng viên hiện tại thiếu giá trị mà tín hiệu này chỉ tới.
3. Khâu hỗ trợ đã qua benchmark, đang được bật, còn ngân sách thời gian và số lượt cho bài đó. Vòng thử đầu chọn tối đa **một lần đề xuất trên mỗi thông báo**. Gateway theo dõi riêng số HTTP attempt, timeout và ngân sách retry.

| Tình huống | Đầu ra |
| --- | --- |
| Có đoạn phù hợp nhưng bộ tạo ứng viên bỏ sót | Gemini nhận đoạn đó, trường cần tìm và ngữ cảnh tối thiểu để phân biệt hoạt động. DTO phản hồi chỉ mang trích đoạn ứng viên hoặc rỗng. |
| Có nhiều ứng viên trái nhau, hoặc Jev thiếu tự tin với ứng viên hiện tại | Python đối chiếu phạm vi. Nếu vẫn chưa rõ, giữ `None` hoặc gắn trường cần xác nhận. |
| Nguồn không ghi giờ hoặc lịch mới, chỉ dẫn tới tệp chưa đọc, mất URL ở ingestion hoặc nội dung đã bị cắt | Ghi đúng nguyên nhân thiếu dữ liệu và giữ bất định. Hoãn chưa có lịch mới vẫn giữ lịch gốc trong notice và lịch mới `None`. |
| Jev gặp lỗi cấu hình, hết tín dụng, quá tải hoặc timeout | Gateway xử lý lỗi provider và áp retry có giới hạn. Sau khi hết hạn, M2 trả `failed`. Bài đã có đầu ra Jev hợp lệ nhưng Gemini hỗ trợ lỗi vẫn được xử lý theo kết quả và cờ bất định trước đó. |

### Xác minh trước khi sử dụng

1. Parse DTO bằng Pydantic và tìm lại trích đoạn trong **đúng đoạn được cấp**. Vị trí do Python xác định. Nếu trích đoạn xuất hiện nhiều lần mà không xác định được vị trí, giữ ứng viên ở trạng thái chưa xác minh.
2. Python đọc giá trị từ chính trích đoạn, áp kiểm tra định dạng, phạm vi hoạt động, vai trò và quy tắc nguồn. Loại ứng viên trùng, chỉ dẫn chèn vào bài và dữ kiện lấy từ mục bên cạnh.
3. Đưa ID mới vào câu hỏi Jev của trường đó. Chạy cùng tiêu chí chọn, kiểm chứng, chuẩn hóa và xác nhận như ứng viên ban đầu. Chỉ mở trường này trên production khi so sánh với Jev thuần cho thấy có thêm lỗi được sửa trên golden và tập chưa dùng để chỉnh luật. [Cách TypeSafe khuyến nghị chọn giá trị](https://docs.typesafe.ai/model-jaggedness#generation)

## 4. Nâng cấp gateway, vận hành và an toàn dữ liệu

| Hạng mục | Thay đổi cần thực hiện ở tầng M1 |
| --- | --- |
| **Adapter TypeSafe** | Thêm thao tác hỏi đáp có kiểu bên trong `app/llm/gateway.py`. Gọi `POST https://api.typesafe.ai/v1/systemone` với bản model cố định `jev-1.14.0` trong đợt thử. Xác thực tập ID câu hỏi, kiểu trả lời, ID phương án, xác suất hữu hạn đúng miền giá trị và thông tin model. Dùng REST với HTTP client hiện có hoặc SDK sau khi M1 chốt phụ thuộc. Duy trì thao tác sinh JSON của Gemini cho DTO đề xuất ở mục 3. |
| **Cấu hình theo khả năng** | Tách provider của trích xuất, bật hoặc tắt Gemini đề xuất, và cấu hình provider của các tác vụ còn lại. Cất khóa trong cơ chế secret phía server của nhóm. Cập nhật kiểm tra cấu hình VPS, trạng thái gateway, tác vụ ingestion và smoke test để đọc cấu hình theo tác vụ. Endpoint `/health` dùng kiểm tra cấu hình cục bộ. Smoke test từ VPS mới gọi inference có tính phí. |
| **Cache và phiên bản** | Giữ ba chế độ `real`, `fake`, `replay`. Khóa cache tách provider, thao tác, model cố định, phiên bản câu hỏi và nội dung request chuẩn hóa. Giữ thứ tự phương án nhất quán giữa payload và key vì Jev có thể nhạy với thứ tự. Tạo phiên bản extraction riêng cho các cấu hình đã nghiệm thu, gồm phiên bản có Gemini hỗ trợ nếu được bật. Ingestion đang dùng `current_prompt_version()` để tái sử dụng kết quả cùng nội dung, vì vậy kiểm tra việc chuyển phiên bản, retry và rollback bằng test. |
| **Timeout và quota** | Áp ngân sách thời gian cho cả `extract()` và giới hạn số cuộc gọi cho mỗi bài. Gộp câu hỏi để giảm lượt mạng và token ngữ cảnh lặp. Tách quota TypeSafe và Gemini. Retry có giới hạn với `429`, `529` và lỗi mạng tạm thời, tôn trọng `Retry-After` trong ngân sách. Phân loại `401` và `402` để báo cấu hình hoặc tín dụng. Với payload sai hoặc quá lớn, sửa dữ liệu hay giảm phạm vi trong giới hạn cho phép. |
| **Quan sát** | Tái sử dụng `llm_call_logs` và thống kê vận hành theo provider, giai đoạn, model, phiên bản, cache hit, HTTP attempt, latency và token tính phí. Ghi lý do đề xuất, số ứng viên được thêm và số đề xuất bị loại bằng mã hoặc bộ đếm. Tách số liệu real khỏi replay và đo cả lượt lạnh lẫn cache hit. Hạn chế dữ liệu log ở metadata đã cho phép. |
| **Quyền riêng tư và consistency** | Áp IO-57 và test quan sát payload cho cả hai adapter. Chỉ gửi nội dung công khai đã qua guardrail và thông tin cho phép. Kiểm tra `G056` giữ URL hợp lệ, loại URL chèn vào lời chỉ dẫn. Duy trì ghi `extraction_runs` trong giao dịch của caller và chống trùng khi chạy lại. Khóa phiên bản cho cả lần xử lý bài để đổi cấu hình không làm trộn kết quả giữa các bước. |

Giá công bố của Jev là **0,042 USD trên một triệu token đầu vào**. Kế hoạch lấy chi phí theo tổng `usage.input_tokens` trên một bài, gồm lượt đánh giá lại nếu có. M1 xác nhận hạn mức của tổ chức, số dư và ngân sách Gemini trước thử nghiệm. TypeSafe công bố xử lý dữ liệu tại Mỹ. Chỉ dùng các mẫu công khai đã che thông tin cá nhân khi đo thật từ VPS. [API TypeSafe](https://docs.typesafe.ai/api/system-one) · [Model và giới hạn](https://docs.typesafe.ai/models) · [Mã lỗi](https://docs.typesafe.ai/api/errors) · [Billing](https://help.typesafe.ai/articles/5187202169-how-much-does-jev-cost) · [Dữ liệu](https://help.typesafe.ai/articles/5974925716) · [Gateway M1](../../docs/modules/M01_Platform_and_LLM_Gateway.md)

## 5. Công việc theo thứ tự

| Giai đoạn | Module đối chiếu | Bàn giao và điều kiện qua bước |
| --- | --- | --- |
| **0. Chốt ranh giới và mốc so** | M1 + M2 + M3 | Xác nhận TypeSafe trong stack, danh sách tác vụ gateway, quy định dữ liệu và ownership. M3 cố định bản golden, phần che thông tin, quy định ĐRL đang dùng và tập giữ riêng theo nguồn hoặc mẫu trang. Lưu mốc `v7` và lệnh tái chấm. |
| **1. Kiểm tra bộ tạo ứng viên** | M2 + M3, M9 xử lý ingestion | Dựng ứng viên cho G024, G056, bốn nguồn T2.7, một bài không hoạt động và vài ca HTML. M3 chọn đáp án đúng từ tập ứng viên để đo bao nhiêu giá trị có thể dựng được. Phân biệt dữ kiện bị mất ở ingestion, Python bỏ sót, có ứng viên nhưng sai phạm vi và bản thân nguồn thiếu dữ kiện. |
| **2. Chạy Jev từ đầu đến cuối** | M1 + M2 | M1 cung cấp gateway và smoke test. M2 chạy `classify`, `extract` và normalize qua entry point thật. Gemini hỗ trợ ở trạng thái tắt trong phép đo Jev thuần. Ngày đầu ưu tiên hoàn thành G024 và ca hai mục chỉ hủy một mục, sau khi tài khoản TypeSafe sẵn sàng. Mở rộng khi đã chứng minh gán đúng mục và đúng lịch. |
| **3. Bổ sung đề xuất ứng viên** | M2 + M3 | Tạo prompt có phiên bản và DTO hẹp. Unit test lý do được gọi, lý do bị chặn, quote sai đoạn, nhiều vị trí, lỗi provider, ngân sách và chọn lại bằng Jev. Benchmark ba cấu hình ở mục 6 trước khi quyết định bật. |
| **4. Nghiệm thu liên module** | M2 + M3 + M6 + M9 | Báo cáo 57 mẫu, tập giữ riêng, test HTML và notice từ nguồn cho tới xác nhận hoặc cập nhật đúng catalog. Đo p90 VPS, chi phí, kiểm tra tính nhất quán của tóm tắt với M5 và chống trùng với M6. Cập nhật `RESULTS.md`, fixture và QA-03. |
| **5. Đổi mặc định trên VPS** | M1 + M2 + M9 | Chạy song song để so kết quả mà lượt thử không tạo hoạt động, câu hỏi xác nhận hay sự kiện. Sau khi qua cổng nghiệm thu, bật cho nhóm thử có giám sát rồi chuyển mặc định. Diễn tập lỗi provider, tắt hỗ trợ và quay về phiên bản đã nghiệm thu trước khi chuyển rộng. |
| **6. Hoàn tất chuyển hạ tầng** | M1 + owner ở mục 7 | Chuyển từng tác vụ ngoài M2 ra khỏi Gemini theo giải pháp đã kiểm chứng. Sau thời gian ổn định đã chốt, gỡ đường trích xuất toàn bài của Gemini khỏi mặc định vận hành. Xác minh telemetry chỉ ghi Gemini cho đề xuất ứng viên khi kết thúc mốc toàn hệ thống. |

Chia PR theo owner và phụ thuộc. Có thể làm song song PR gateway M1, PR tạo ứng viên M2 và fixture HTML M9 sau khi chốt ranh giới. Tiếp theo là PR nối Jev với M2, PR đề xuất Gemini, rồi PR nghiệm thu và bật cấu hình. Đợt chuyển Jev áp dụng ngoại lệ về giới hạn dòng. Chia PR theo phạm vi nghiệm thu và phụ thuộc thực tế, có reviewer phù hợp và squash merge sau CI xanh. M3 xác nhận báo cáo và registry khi đổi prompt. [Quy tắc PR](../../docs/planning/02_Team_Responsibilities.md#4-version-control) · [QA-03](../../app/modules/quality/prompt_registry.py)

## 6. Kế hoạch đo và cổng nghiệm thu

### Ba cấu hình cùng đầu vào

| Cấu hình | Đo gì |
| --- | --- |
| **A. Gemini v7** | Chất lượng và chi phí mốc so. Tách báo cáo replay khỏi lượt chạy thật dùng để đo thời gian và token. |
| **B. Jev + Python** | Độ phủ ứng viên, độ chính xác gán trường, số bài dựng trọn đầu ra bằng Jev và Python. Đo riêng phần lỗi do ứng viên thiếu với phần Jev chọn sai. |
| **C. Jev + Python + Gemini đề xuất ứng viên** | So trực tiếp với B trên cùng bài. Ghi số trường sửa được, lỗi mới, số đề xuất có căn cứ, tỷ lệ bài gọi Gemini, token và độ trễ tăng thêm. |

Dùng cùng corpus, ngày tham chiếu, bước lọc, quy định và bộ chấm. Giữ nhãn, ID mẫu và kết quả mốc so ở bộ chấm để request chỉ nhận dữ liệu đầu vào được phép. M3 tái sử dụng đầu ra `ExtractionResult` với `scripts/run_eval.py --from-json`, cập nhật metadata khi chạy provider mới vì nhánh chạy thật hiện ghi model theo cấu hình Gemini. Ghi phiên bản code, model, câu hỏi và bộ ứng viên. Tách các lần chạy cache lạnh và cache ấm. Chỉ dùng tập giữ riêng ở bước xác nhận và bổ sung thông báo có nhiều mục, nhiều buổi, thiếu dữ kiện hoặc nguồn HTML. [Harness hiện tại](../../scripts/run_eval.py#L273)

### Cổng đổi mặc định

- [x] **Jev + Python đạt đủ ngưỡng chất lượng khi tắt Gemini hỗ trợ.** Precision và recall phát hiện ≥90%, title ≥90%, ngày bắt đầu ≥85%, giờ bắt đầu ≥80%, điểm ĐRL ghi rõ ≥90%, hallucination ≤5%, uncertainty recall ≥80%, chuyên cần nhiều buổi ≥75%, injection 100%. Báo cáo đủ mẫu để đo. Đếm thêm hoạt động thiếu và dư, trường có dữ kiện bị rỗng, tỷ lệ gắn cờ sai, số lượt `failed` và `invalid`. Bộ chấm hiện chỉ chấm trường trên các hoạt động ghép được. [Ngưỡng M2](../../docs/modules/M02_AI_Extraction.md#11-acceptance-criteria) · [Cách tính metric](../../app/modules/quality/metrics.py#L376)
- [x] **Các ca quan trọng chạy từ dữ liệu nguồn.** G024 đủ ba hoạt động theo đúng lịch. G056 giữ URL thật và bỏ URL giả. G047 thiếu lịch trong tệp thì giữ thiếu dữ kiện và không kích hoạt Gemini. Bốn nguồn notice đi qua M2 → M9 → M6, gồm hủy rõ, hoãn có lịch, hoãn chưa có lịch và hai mục chỉ một mục bị hủy. Kiểm tra lịch gốc, lịch mới, mục được cập nhật, cờ xác nhận và chạy lại không tạo bản ghi trùng. [Nguồn notice T2.7](../../tests/fixtures/llm/extraction/t2-7-inputs.json) · [DTO bàn giao](T2.7_HANDOFF.md)
- [x] **Đo được chi phí và thời gian xử lý.** Báo cáo p90 cho toàn bộ `extract()`, gồm tạo ứng viên, lượt Jev, lượt đề xuất nếu có và normalize. Kiểm tra mốc p90 ≤20 giây trong điều kiện nghiệm thu M2 và ghi riêng p90 trên VPS. Theo dõi số lượt gọi API, token theo provider, chi phí trên bài hoàn thành và tỷ lệ lỗi. [Kết quả trên VPS](2026-12-07_extraction_v23_vps.md) · [Tiêu chí hiệu năng](../../docs/modules/M02_AI_Extraction.md#11-acceptance-criteria)
- [ ] **Gemini hỗ trợ có lợi ích đo được nếu bật.** C sửa được lỗi mà B chưa giải quyết trên cả golden và tập giữ riêng, đồng thời giữ các cổng chất lượng và ngân sách. Công bố số lỗi mới và từng ca ảnh hưởng notice, ĐRL, URL hoặc riêng tư. Nếu C chưa đạt, chọn B khi B đã qua các cổng độc lập.
- [x] **Tích hợp và vận hành trên môi trường đánh giá đạt.** Unit test, contract và privacy test, tích hợp với Postgres, Ruff và CI 3/3 xanh. Phiên bản prompt mới có fixture, báo cáo và QA-03. Thử lỗi `401`, `402`, `429`, `529`, timeout, chuyển phiên bản đang có bài chờ và thử rollback. [Định nghĩa hoàn thành](../../AGENTS.md#7-definition-of-done-every-pr) · [Runbook VPS](../../docs/notes/deploy-runbook.md)

### Rollback và dữ liệu đã xử lý

Khi phát hiện hồi quy do khâu đề xuất, tắt riêng khâu đó. Khi provider chính hoặc chất lượng notice lệch cổng, dừng mở rộng và để operator quay về release trích xuất đã nghiệm thu theo runbook. Lượt đang chạy dùng cấu hình đã chọn lúc bắt đầu. Chỉ chạy lại các bài bị lỗi hoặc bài nằm trong phạm vi xử lý đã duyệt. Tôn trọng bản ghi đã xác nhận, version của kết quả và luật chống trùng theo nguồn. Việc đổi cấu hình khẩn cấp được ghi nhận như một lần rollback ở cấp vận hành.

## 7. Đường chuyển các tác vụ ngoài M2

Kiểm kê dưới đây tránh việc vô hiệu hóa chìa khóa Gemini trước khi hoàn tất đường thay thế. Jev cung cấp quyết định có kiểu. Các tác vụ cần vector, OCR hoặc sinh văn bản được owner nghiệm thu theo khả năng tương ứng. [Gateway hiện tại](../../docs/03_API_and_Integration_Contracts.md#6-llm-gateway-appllmgatewaypy-m1) · [Giới hạn tạo văn bản của Jev](https://docs.typesafe.ai/model-jaggedness#generation)

| Tác vụ | Phương án chuyển và điều kiện riêng |
| --- | --- |
| **M5 gắn nhãn ĐRL** | Thử câu hỏi Jev trên tập nhãn và thuộc tính hợp lệ. Python tiếp tục áp quy định, điểm và giới hạn. M5/M3 nghiệm thu lại độ chính xác trên golden ĐRL. [Tagger](../../app/modules/drl/tagger.py) |
| **M6 dedup và truy xuất quy định** | M1, M4 và M6 đánh giá fallback quyết định hiện có và một dịch vụ embedding hosted nếu tính năng cần vector. Nếu đổi model embedding, kiểm tra chiều và ghi nhận phiên bản, xây lại vector trong cùng không gian trước khi đổi truy vấn, chạy lại chuẩn dedup và truy xuất. [Embedding Catalog](../../app/modules/catalog/embeddings.py) · [Truy xuất quy định](../../app/modules/drl/retrieval.py) |
| **M6 tóm tắt thay đổi** | Sử dụng mẫu tiếng Việt đã có và kiểm tra các trường hợp sửa lịch, hủy hoặc hoãn. [Tóm tắt Catalog](../../app/modules/catalog/summary.py) |
| **M9 đọc poster và tác vụ tùy chọn** | Xác nhận capability nào đang bật trên VPS. Nếu cần đọc chữ từ poster, dùng đường OCR phù hợp được M1/M9 phê duyệt. Kiểm kê riêng script nháp quy định, smoke test, fixture recorder và các tác vụ AI tùy chọn theo owner. [Đọc poster](../../app/modules/ingestion/poster_images.py) · [Script nháp quy định](../../scripts/draft_regulation.py) |

**Bàn giao đầu tiên** là bảng độ phủ ứng viên theo hoạt động và trường, cùng hai đầu ra Jev thật cho G024 và ca hỗn hợp T2.7. Đây là căn cứ để chốt phạm vi kế tiếp, lượng dữ liệu còn thiếu, phần việc M9 ở ingestion và loại ứng viên Gemini có thể cứu được.


## 8. Tiến độ trên nhánh thử

Bản nghiệm thu trên VPS chạy commit **694f0aa**. Ứng viên Jev thuần là **extraction/v23**. Bản đề xuất **extraction/v24** dùng cho thử nghiệm. Cặp so sánh có quy chế là **extraction/v17** và **extraction/v18**.

| Giai đoạn | Trạng thái trên nhánh thử |
| --- | --- |
| 0. Chốt mốc so | Đã cố định golden 57 mẫu, văn bản đã rà riêng tư và YAML quy chế dùng để đo. Có mốc Gemini v7 chạy thật và kết quả replay đã nghiệm thu trước đó. |
| 1. Tạo ứng viên | Đã giữ bằng chứng theo hoạt động và theo hàng HTML. Kiểm tra trường thiếu nguồn và ĐRL lặp. |
| 2. Nối Jev | Smoke thật thành công. Luồng phân loại và trích xuất đã qua golden, hồi quy hủy/hoãn và các ca kiểm tra phạm vi. |
| 3. Đề xuất từ Gemini | Đã xây dựng và đo cặp cùng bộ đầu vào. Chọn tắt hỗ trợ vì phép so sánh chưa có trường được cải thiện. |
| 4. Nghiệm thu liên module | Trên VPS, v23 cache lạnh đạt 10/10 ngưỡng, khớp 47/47 và p90 4,074 giây. Replay khớp điểm từng mẫu và p90 38 ms. Bốn notice thật và diễn tập rollback đã hoàn tất trong môi trường đánh giá. |
| 5. Đổi mặc định trên VPS | Jev v23 chạy cho toàn bộ tài khoản. G056 đã được thử trên bản production với giao dịch rollback. Lượt đọc telemetry đầu tiên ghi nhận 32 lượt Jev thành công, 140.136 token đầu vào. |
| 6. Chuyển toàn hệ thống | M5 gắn nhãn bằng Jev và M4/M6 dùng phương án Python đã có kết quả đánh giá. Hai cấu hình chờ review và triển khai. M9 cần một bộ OCR đã nghiệm thu cho poster và hàng đợi ảnh. |

Dùng cùng tệp công khai đã rà, cùng quy chế và cơ sở dữ liệu đánh giá cô lập. Giữ đầu vào, nhãn và kết quả JSON đầy đủ ở môi trường thử. Báo cáo trong repo lưu số liệu và mã ca. So riêng p90 cache lạnh và replay. Chỉ dùng --no-database để kiểm tra nhanh khi quy chế ở trạng thái none.

~~~powershell
uv run python scripts/llm_smoke.py --provider jev --check-config
uv run python scripts/llm_smoke.py --provider jev
uv run python scripts/run_eval.py --suite extraction --extraction-engine jev --llm-mode real --public-inputs reviewed-inputs.json --out reports/eval
uv run python scripts/run_eval.py --suite extraction --extraction-engine jev --llm-mode replay --public-inputs reviewed-inputs.json --out reports/eval/jev-replay
uv run python -m pytest tests/unit/extraction tests/unit/llm tests/integration/test_catalog_notice_runtime.py -q
~~~

[Báo cáo đợt thử Jev](2026-12-07_extraction_jev_pilot.md) · [Runbook VPS](../../docs/notes/deploy-runbook.md)

### Hàng đợi tích hợp và rollout

Đối chiếu ngày 07/12/2026, `origin/main` tại `694f0aa` đã có #124, #125, #127, #128 và #129.
Transport Jev, phạm vi nguồn và đăng ký QA-03 đã vào main qua #106, #107
và #112. Hai patch lịch nguồn và timeout đã có commit squash trên main.

| Thứ tự | Công việc |
| --- | --- |
| 1. Lịch nguồn | [#121](https://github.com/1am1am/Agentic-Virtual-Assistant/pull/121) đã đưa patch #108 vào main qua commit `5899380`. |
| 1. Timeout Gemini | [#122](https://github.com/1am1am/Agentic-Virtual-Assistant/pull/122) đã đưa patch #111 vào main qua commit `25e7067`. |
| 2. Trường ứng viên | [#124](https://github.com/1am1am/Agentic-Virtual-Assistant/pull/124) đã đưa patch #109 vào main qua `04106f3`. Kiểm tra 514 ứng viên trên 57 mẫu golden và 11 đầu vào T2.7. |
| 2. Chuẩn hóa cảnh báo | [#125](https://github.com/1am1am/Agentic-Virtual-Assistant/pull/125) đã đưa patch #110 vào main qua `70faff0`. |
| 2. Chọn hoạt động và khoanh ứng viên | [#127](https://github.com/1am1am/Agentic-Virtual-Assistant/pull/127) đã đưa #113 và phần khoanh bằng chứng của #114 vào main qua `1476593`. |
| 3. Nối luồng M2 | [#128](https://github.com/1am1am/Agentic-Virtual-Assistant/pull/128) đã vào main qua `3d14907` với luồng Jev opt-in, đề xuất #116 và kiểm thử hủy/hoãn, đổi provider. Mặc định Gemini v7. |
| 4. Nghiệm thu vận hành | [#129](https://github.com/1am1am/Agentic-Virtual-Assistant/pull/129) đã vào main qua `694f0aa`. Cold, replay, hủy/hoãn và rollback trong môi trường đánh giá đã có [báo cáo VPS](2026-12-07_extraction_v23_vps.md). |

Mọi PR của đợt này trỏ main. Ghép phần có cùng tiêu chí nghiệm thu trong
một PR. Chuẩn bị và kiểm thử trước các phần phụ thuộc trên nhánh tích hợp.
Khi phần phụ thuộc đã có trên origin/main, mở review của phần tiếp theo
và để GitHub Actions chạy song song. Duyệt và squash theo quy tắc nhóm.

Commit `e661a2e` của #124 đạt 814 test với PostgreSQL thử, gồm extraction,
gateway, contract, quyền riêng tư và hủy/hoãn. Kiểm tra ngoại tuyến đối chiếu
tọa độ trích đoạn và phạm vi hoạt động của từng ứng viên.
#124 đã qua Lint, Tests và Secret scan trước khi squash vào main.
[CI #124](https://github.com/1am1am/Agentic-Virtual-Assistant/actions/runs/47854711888)

Commit `aeab39e` của #125 đạt 819 test với PostgreSQL thử. Commit `60e34c4`
của #127 đạt 822 test với PostgreSQL thử, gồm trích xuất, gateway, contract,
quyền riêng tư và hủy/hoãn. Phần dựng kết quả vượt qua 73 test chuyên biệt.
Hai commit ghép lại có cùng nội dung với bản #113–#115 đã kiểm chứng.
Nhánh tích hợp đạt 1.209 test với PostgreSQL thử. Chấm lại phản hồi v23
đã lưu cho đủ 57 mẫu vẫn đạt 10/10 ngưỡng.
CI #127 và CI của commit squash trên main đều đạt 3/3.
[CI #127](https://github.com/1am1am/Agentic-Virtual-Assistant/actions/runs/47860883393) · [CI main](https://github.com/1am1am/Agentic-Virtual-Assistant/actions/runs/47862510049)

Commit `2ca01f7` của #128 có cùng nội dung runtime đã kiểm chứng, đạt
1.016 test với PostgreSQL thử và CI 3/3. Nhánh nghiệm thu vận hành đạt
1.267 test. Chấm lại phản hồi v23 đã lưu khớp điểm của cả 57 mẫu và đạt
10/10 ngưỡng. Lượt kiểm tra với phản hồi HTTP giả lập trên PostgreSQL
ghi đúng token khi cache lạnh, đạt 2/2 cache hit và 0 token ở replay,
đồng thời giữ nguyên số hoạt động, lần trích xuất và tác vụ xác nhận.
[CI #128](https://github.com/1am1am/Agentic-Virtual-Assistant/actions/runs/47863274536) · [CI trên main](https://github.com/1am1am/Agentic-Virtual-Assistant/actions/runs/47865553493)
Đợt kiểm chứng trên nền `7cbb42e` chấm lại JSON đã lưu và khớp điểm từng mẫu,
đạt 10/10 ngưỡng và 47/47 hoạt động. Nhóm test dùng PostgreSQL thử đạt 1.205.
Bộ test toàn repo của đợt đó đạt 5.500, bỏ qua 8 ca phụ thuộc Unix socket
hoặc quyền tạo symlink trên Windows. Các số p90 trong báo cáo v23 thuộc lần
đo API thật trên máy phát triển.

Checkout đánh giá tại `/home/deploy/campusquest-eval/repo` ghim `694f0aa`.
PostgreSQL riêng có pgvector, migration `0007` và quy chế đã duyệt
`HCMUS-DRL-2026-COMBINED`. Đã đo 57 mẫu với Jev thật và đối chiếu replay
khớp từng mẫu. Bốn ca notice chạy qua M2 → M9 → M6 trong DB thử riêng.
Diễn tập rollback trên VPS đi từ Gemini v7 sang Jev v23, mô phỏng HTTP 402
rồi quay về Gemini v7. DB đánh giá đã dừng sau kiểm tra.

Production chọn `EXTRACTION_PROVIDER=jev` với Gemini hỗ trợ tắt. Deployment đã
thử phục hồi backup và giữ sẵn image rollback. Nguồn tự động dùng cùng bản v23.
Tiếp tục đọc usage và lỗi trong tuần đầu theo runbook.
[Báo cáo VPS](2026-12-07_extraction_v23_vps.md) · [Runbook VPS](../../docs/notes/deploy-runbook.md#31-jev-extraction-rollout)

### Giai đoạn 6

- M5 trên cùng 42 ca golden đạt 37/42 ở cả hai provider. Jev có p90 0,582 giây và không thêm nhóm ngoài nhãn. Phiên bản lưu của M5 tách rõ v2 và v3. [Báo cáo ĐRL](../drl_tagger/2026-12-08_drl_jev.md)
- M6 trên 14 cặp golden với bộ chấm theo cách tính ở production đạt 4/5 cặp trùng được phát hiện, 0 cặp khác bị gộp. Với chế độ `lexical`, các cặp khác nguồn có khả năng trùng đi qua M9 để xác nhận. `G019–G020` vẫn bị bỏ sót. Đo bằng `scripts.run_eval --suite dedup --production-dedup-policy`.
- M4 lập chỉ mục và truy vấn từ khóa qua đủ 10/10 câu top-3 khi gateway bị chặn trong test. Cấu hình tìm đoạn quy chế trên VPS hiện đang tắt.
- M9 poster và hàng đợi ảnh dùng cùng bộ chuyển ảnh thành chữ dựa trên Gemini. Cần provider OCR và bộ ảnh đã duyệt để đo trước khi thay đường này. Gemini vẫn được giữ cho ảnh trong đợt chuyển.

## 9. Ngân sách Jev trên web

Export TypeSafe ngày 07/12/2026 ghi hai mốc giờ 16:00 và 17:00 theo giờ Việt Nam. Số liệu gộp từ một API key và bao gồm lưu lượng thử nghiệm.

| Mốc giờ Việt Nam | Lượt API | Token đầu vào | Token đầu ra | Chi phí ước tính |
| --- | ---: | ---: | ---: | ---: |
| 16:00 | 903 | 3.968.523 | 297.915 | 0,166678 USD |
| 17:00 | 382 | 2.196.797 | 135.903 | 0,092265 USD |
| Tổng | 1.285 | 6.165.320 | 433.818 | 0,258943 USD |

Đơn giá kiểm tra ngày 07/12/2026 là **0,042 USD trên một triệu token đầu vào**, với token đầu ra miễn phí. Export có khoảng 4.798 token đầu vào cho một lượt API. Dùng **mỗi bài M2** để dự báo cho website. Benchmark 57 mẫu dùng 102 lượt Jev và 574.851 token đầu vào, gồm các lượt phân loại và gán trường. Chi phí trung bình là **10.085 token hoặc 0,000424 USD mỗi bài cần xử lý từ đầu**. Các lượt đọc cache trong gateway không gọi TypeSafe. [Giá TypeSafe](https://help.typesafe.ai/articles/5187202169-how-much-does-jev-cost) · [Benchmark M2](2026-12-07_extraction_jev_pilot.md#đối-chiếu-với-quy-chế-đang-kích-hoạt)

| Bài cần gọi Jev từ đầu/ngày | Chi phí 30 ngày theo benchmark | Chi phí 30 ngày với 15.000 token/bài | Số ngày với 5 USD theo benchmark |
| --- | ---: | ---: | ---: |
| 50 | 0,64 USD | 0,95 USD | 236,1 |
| 100 | 1,27 USD | 1,89 USD | 118,0 |
| 200 | 2,54 USD | 3,78 USD | 59,0 |
| 300 | 3,81 USD | 5,67 USD | 39,3 |
| 500 | 6,35 USD | 9,45 USD | 23,6 |
| 1.000 | 12,71 USD | 18,90 USD | 11,8 |

Với 5 USD khả dụng, ngân sách tương đương tối đa khoảng 119 triệu token đầu vào, **11.804 bài** ở mức benchmark hoặc **7.936 bài** ở mức giả định 15.000 token/bài. Dành 1 USD dự phòng thì mốc 200 bài mới/ngày nằm trong 4 USD trong 30 ngày ở cả hai kịch bản. Tính cả bài từ tác vụ tự động và bài được xử lý lại sau khi nguồn đổi. Mức 15.000 là giả định để lập ngân sách. CSV hiện có hai khung giờ, nên cần thay giả định này bằng số đo 7 ngày đầu khi rollout.

Trong tuần đầu, đọc tổng token không hit cache mỗi ngày và đối chiếu với TypeSafe Usage. Truy vấn trong runbook đã được chạy trên PostgreSQL thử. Tập kiểm tra có cache hit, lỗi không có token và lượt Gemini, kết quả giữ đúng 3 triệu token Jev chưa cache và 0,126 USD. Ngưỡng theo dõi ban đầu là **3 triệu token/ngày**, tương đương **0,126 USD/ngày**. Theo dõi cả số lỗi và tỷ lệ cache hit. Giới hạn 30 lượt/phút của gateway điều tiết tốc độ. Tín dụng Jev dùng chung trong tổ chức. Kiểm tra chế độ tự nạp nếu tổng ngân sách phải giới hạn ở 5 USD. [Theo dõi usage và phạm vi API key](https://help.typesafe.ai/articles/8310295754-who-can-create-and-manage-api-keys) · [Trả trước và hết tín dụng](https://help.typesafe.ai/articles/5187202169-how-much-does-jev-cost) · [Runbook VPS](../../docs/notes/deploy-runbook.md#32-jev-usage-budget)
