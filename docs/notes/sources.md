# Ghi chú khả thi nguồn thông báo hoạt động HCMUS (T9.4)

| Mục | Giá trị |
|---|---|
| Chủ sở hữu | **M9** (Ingestion & User Verification) |
| Nhiệm vụ | **T9.4** — Sources feasibility note (3 HCMUS URLs) |
| Căn cứ | `docs/modules/M09_Ingestion_and_User_Verification.md` §11, `docs/planning/01_Three_Week_Execution_Plan.md` §5 |
| Ngày kiểm tra | 2026-11-19 |

## 1. Phương pháp thu nạp & Tuân thủ an toàn

Module M09 (`app/modules/ingestion/fetcher.py` và `ssrf.py`) thực hiện tải nội dung trang thông báo công khai khi sinh viên dán URL tại `/submit`:

1. **Chuẩn hóa URL**: Loại bỏ tham số theo dõi (`fbclid`, `utm_*`, `gclid`), chuẩn hóa chữ thường cho scheme/host.
2. **Danh sách không hỗ trợ tự động (`data/config/ingestion.yaml`)**: Chặn trước các nền tảng mạng xã hội đóng hoặc yêu cầu đăng nhập (`facebook.com`, `fb.com`, `zalo.me`, `messenger.com`, `instagram.com`, `tiktok.com`, `discord.com`) và hiển thị ngay form dán văn bản thủ công với lời nhắc tiếng Việt.
3. **Bảo vệ SSRF (`ssrf.py`)**: Chỉ cho phép `http`/`https` trên cổng `80`/`443`; phân giải DNS và chặn toàn bộ dải IP private, loopback, link-local, CGNAT, multicast, reserved (`127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.169.254`, `::1`); kiểm tra lại trên từng bước chuyển hướng (tối đa 3 redirects).
4. **Tuân thủ `robots.txt`**: Kiểm tra `/robots.txt` của origin với User-Agent `"CampusQuestBot/1.0 (university course project)"`.
5. **Trích xuất nội dung chính (`content.py`)**: Sử dụng `trafilatura.extract` (kèm fallback `BeautifulSoup` lọc thẻ `<article>` / `<main>` và loại bỏ `<nav>`, `<header>`, `<footer>`, `<script>`, `<style>`), phát hiện ngày đăng (`reference_date`) và chặn trang login wall hoặc nội dung dưới 100 ký tự.

---

## 2. Kết quả khảo sát 3 nguồn thông báo thực tế của HCMUS

| # | Nguồn / Đơn vị | URL kiểm tra tiêu biểu | `robots.txt` & Điều khoản | Phương thức trích xuất | Kết quả & Đánh giá |
|---|---|---|---|---|---|
| **1** | **Cổng thông tin Trường ĐH KHTN (HCMUS Portal)** | `https://hcmus.edu.vn/sinh-vien/` (Chuyên mục Thông báo Sinh viên & Hoạt động ngoại khóa) | Cho phép truy cập HTTP GET công khai (`Allow: /`); không chặn User-Agent học thuật; dùng HTTPS cổng 443. | `trafilatura` bóc tách trực tiếp thẻ bài viết; `detect_published_date` đọc `<meta property="article:published_time">` và chuỗi `"Ngày đăng: DD/MM/YYYY"`. | **Thành công (>= 500 ký tự)**. Nội dung sạch, giữ nguyên tiêu đề, thời gian, địa điểm (Cơ sở 1 Nguyễn Văn Cừ / Cơ sở 2 Linh Trung) và link đăng ký. |
| **2** | **Sổ tay Sinh viên & Công tác Sinh viên (STSV HCMUS)** | `https://stsv.hcmus.edu.vn/cong-tac-sinh-vien` & `https://stsv.hcmus.edu.vn/quy-che-diem-ren-luyen` | Công khai hoàn toàn, không yêu cầu đăng nhập, HTML tĩnh chuẩn semantic (`<main>`, `<article>`). | `trafilatura` + `BeautifulSoup` fallback trên thẻ `<main>`; phát hiện ngày cập nhật từ dòng `"Cập nhật DD/MM/YYYY"`. | **Thành công (1.100 – 29.000 ký tự)**. Trích xuất đầy đủ thông tin công tác sinh viên, học bổng, hoạt động rèn luyện và quy chế 5 tiêu chí ĐRL. |
| **3** | **Khoa Công nghệ Thông tin (FIT HCMUS — Tin tức & Sự kiện)** | `https://www.fit.hcmus.edu.vn/vn/` (Mục Tin tức - Thông báo sinh viên / Hội thảo học thuật) | Công khai (`http`/`https` cổng 80/443), không có CAPTCHA trên các trang tin tức công khai. | `BeautifulSoup` fallback bóc tách khối nội dung bài viết, loại bỏ menu điều hướng; nhận diện ngày đăng `DD/MM/YYYY`. | **Thành công (>= 350 ký tự)**. Lấy đủ thông tin hội thảo, cuộc thi học thuật, thời gian và điều kiện tham gia. Nếu bài chỉ đính kèm ảnh poster mà phần chữ < 100 ký tự, hệ thống báo rõ và chuyển sang chế độ dán văn bản / tải poster (P1). |

---

## 3. Kết luận phục vụ Demo MVP (Bước 2 kịch bản nghiệm thu)

- **Nguồn dùng trực tiếp cho Demo URL Submission**: Các bài thông báo sự kiện/hội thảo trên `hcmus.edu.vn`, `stsv.hcmus.edu.vn` và `fit.hcmus.edu.vn`.
- **Nguồn Mạng xã hội (Fanpage Đoàn - Hội / CLB trên Facebook)**: Khi sinh viên dán link `facebook.com/...`, hệ thống trả về thông báo hướng dẫn rõ ràng (*"Trang này (Facebook/Zalo/…) không hỗ trợ đọc tự động. Hãy dán nội dung thông báo."*) và mở sẵn tab **Dán nội dung** để sinh viên dán văn bản bài đăng trong 1 thao tác.
