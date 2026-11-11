# CampusQuest — ghi nhận kiểm tra cục bộ

Ngày kiểm tra: 12/11/2026 (Asia/Ho_Chi_Minh). Các quan sát dưới đây không thay thế benchmark dữ liệu thực tế có nhãn.

## Đợt kiểm tra Ollama ban đầu

### Máy và runtime

- Ryzen 7 7735HS, RAM khoảng 16 GB, RTX 3050 Laptop 6 GB VRAM.
- Ollama tại `~/.local/opt/ollama/bin/ollama`; qwen2.5:1.5b được giữ lại.
- Đã tải và chạy qwen3:4b-instruct Q4_K_M, file khoảng 2,50 GB, digest `0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0`.
- `/api/ps` ở context 16.384 báo `size_vram=4903781006` bytes; nvidia-smi tại thời điểm quan sát báo tổng GPU dùng 4804 MiB. Mức dùng thay đổi theo phiên.
- Server `127.0.0.1:8765` và Ollama `127.0.0.1:11434` chạy trong transient user service `campusquest.service`. Chưa cấu hình tự chạy khi đăng nhập.

## Kiểm tra tự động

`python3 scripts/verify.py` hoàn tất: **68 Python tests, 28 Node tests, 16/16 ca hồi quy quy tắc**. Log cục bộ ở `artifacts/final-verification.log`, không đưa lên Git. Các ca Agent dùng proposal giả lập để kiểm chứng hợp đồng, không phải điểm độ chính xác model. API tra cứu cũ được kiểm tra trả 404.

## Nguồn và giao diện

Lần đồng bộ quan sát được 22 bài từ ba website CTSV, Đoàn – Hội, HCMUS; cả ba adapter trả synced. Đây là snapshot, số lượng và nội dung sẽ đổi. Có 9 bài nhắc ĐRL; nhãn không xác nhận sẽ được cộng điểm. Lọc không có nghĩa mọi bài còn hạn.

Luồng browser thật đã tạo bản nháp từ model, bổ sung các trường AI bỏ sót, xác nhận nguồn/lịch và hiển thị không trùng với lịch trống đã xác nhận; sau khi thêm lịch mẫu 09:00–10:00 thì hiển thị đúng khoảng trùng đó. Lịch mẫu và bookmark kiểm thử đã được dọn. Đã xem giao diện desktop và viewport mobile 390×844; không thấy tràn ngang trong phép đo DOM. Thử nút tim, mục theo dõi, tải lại, lọc ĐRL và đọc bài trong dialog. Theo dõi lưu cục bộ. Composer nhận văn bản, link hoặc cả hai; toàn văn kèm nguồn được giữ nguyên ở TEXT, link đăng ký không tự bị mở như bài nguồn. Phần tra cứu tài liệu học phần đã được gỡ khỏi UI, API, module và bộ test liên quan.

Bộ đọc một bài CTSV lấy được toàn văn workshop từ public API (2152 ký tự trong lần thử). URL loopback bị INPUT_ERROR, caption Facebook trả FETCH_FAILED và đề nghị dán toàn văn. Bộ đọc hiện chưa là browser agent đầy đủ theo S2.

## Thử model thật và giới hạn quan trọng

Không thể kết luận 4B ổn chỉ từ việc model chạy được. Các lần smoke của Agent v2 cho thấy:

- Một đoạn talkshow một dòng trả đúng tên và hai mốc giờ, nhưng bỏ sót địa điểm có ghi rõ; khoảng 26,8 giây.
- Đoạn nhiều dòng đơn giản có lần trả Proposal sai cấu trúc/session id, bị từ chối sau hai lần; các thử đã quan sát khoảng 34–53 giây.
- Sau thay sampling theo hướng dẫn Qwen, một lần trả bản nháp hợp lệ về cấu trúc trong khoảng 19,6 giây, nhưng giờ/địa điểm chưa kiểm chứng được nên bị để null và yêu cầu sửa. Đây là từ chối có kiểm soát, không phải trích xuất chính xác.

Sampling mới dùng temperature 0.7, top_p 0.8, top_k 20, min_p 0, seed 42; xem [hướng dẫn Qwen](https://github.com/QwenLM/Qwen3/blob/main/docs/source/getting_started/quickstart.md). Mỗi gọi có timeout 45 giây, tối đa một lần sửa cấu trúc với lỗi và đầu ra trước; không fallback quy tắc trong luồng mới. Không công bố những thử này thành tỷ lệ đúng vì mẫu nhỏ và prompt được điều chỉnh trong quá trình thử.

4B hiện là cấu hình chạy thử phù hợp dung lượng máy, **chưa đủ bằng chứng về độ tin cậy để thương mại hóa**. Cần so sánh model lớn hơn trên cùng corpus và ngân sách thời gian, cùng đo độ trễ/VRAM, trước khi chọn bản chính thức. Không tự nhận đã chạy đủ 14 bài nguồn/71 tình huống thiết kế trên Miro. Script `evaluate_live_ai.py` chỉ thử pipeline title/location cũ, không đánh giá Agent v2.


## Bản Gemini và giao diện thời gian

- Flash-Lite qua server thực đã trích xuất tên, khoảng giờ và địa điểm của sự kiện ICACS từ lịch HCMUS trong khoảng 3,1 giây. Lần nhập lại cùng nội dung trả kết quả từ RAM khoảng 1 ms. Lần thử trước cũng tạo được bản nháp qua tuyến Antigravity.
- Bài workshop CTSV cho thấy lỗi đối chiếu dấu tiếng Việt NFC/NFD. Bộ kiểm chứng sau sửa nhận được tên, giờ bắt đầu và địa điểm từ đầu ra thử. Giờ kết thúc để trống vì bài không nêu.
- Đồng bộ thấy 22 bài từ ba nguồn và 15 bài có thời gian hiển thị từ lịch hoặc dòng trong bài. Số lượng thay đổi theo nguồn.
- Kiểm thử tự động đã qua 81 Python, 30 Node và 16 ca hồi quy. Luồng hết quota, cache và cổng Render được kiểm tra tự động. Chưa có địa chỉ Render đã triển khai.
