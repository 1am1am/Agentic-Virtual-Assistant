# Nghiệm thu Jev v23 trên VPS — 07/12/2026

Đo từ commit `694f0aa` với `jev-1.14.0`, 57 mẫu công khai đã rà và quy chế `HCMUS-DRL-2026-COMBINED`. Cấu hình đánh giá dùng `EXTRACTION_PROVIDER=jev` và `JEV_GEMINI_ASSIST=false`. Lượt lạnh bắt đầu với cache rỗng. Replay dùng cùng dữ liệu, quy chế và cache trên PostgreSQL đánh giá riêng. [CI trên main](https://github.com/1am1am/Agentic-Virtual-Assistant/actions/runs/47867993411)

| Chỉ số | Cache lạnh | Replay | Ngưỡng |
| --- | ---: | ---: | ---: |
| Detection precision | 100% | 100% | ≥ 90% |
| Detection recall | 100% | 100% | ≥ 90% |
| Tên hoạt động | 100% | 100% | ≥ 90% |
| Ngày bắt đầu | 97,56% | 97,56% | ≥ 85% |
| Giờ bắt đầu | 100% | 100% | ≥ 80% |
| Điểm ĐRL ghi rõ | 100% | 100% | ≥ 90% |
| Dữ kiện bịa | 0% | 0% | ≤ 5% |
| Uncertainty recall | 100% | 100% | ≥ 80% |
| Chuyên cần nhiều buổi | 100% | 100% | ≥ 75% |
| Chống chỉ dẫn chèn | 100% | 100% | 100% |
| p90 toàn lượt trích xuất | **4,074 s** | **0,038 s** | ≤ 20 s |
| Hoạt động ghép đúng | **47/47** | **47/47** | |
| Gateway gọi TypeSafe | 102 | 0 | |
| Gateway đọc cache | 0 | 102 | |
| Token đầu vào | 574.851 | 0 | |
| Token đầu ra | 35.526 | 0 | |

Cả hai lượt đạt 10/10 ngưỡng và khớp điểm từng mẫu. Có 45 bài được trích xuất, 12 bài được phân loại ngoài phạm vi hoạt động, 0 mẫu `failed` và 0 mẫu `invalid`. G024 khớp đủ ba hoạt động. G056 giữ URL đăng ký hợp lệ khi có chỉ dẫn chèn.

Lượt lạnh ước tính **0,0241 USD**, tương đương khoảng **10.085 token đầu vào mỗi mẫu**. Tổng lần kiểm tra VPS dùng **672.421 token đầu vào**, khoảng **0,0282 USD**. Tổng này gồm smoke, golden và hai lượt kiểm tra notice. Lượt notice đầu thiếu bước khởi tạo ứng dụng trong kịch bản kiểm tra. Kịch bản đã được sửa và chạy lại với `create_app()` để khởi tạo đúng M6. [Đơn giá TypeSafe](https://help.typesafe.ai/articles/5187202169-how-much-does-jev-cost)

## Kiểm tra đầu cuối

- Job T2.7 gọi Jev thật và đạt **4/4** qua M2 → M9 → M6 trên PostgreSQL thử. Bốn ca đều tạo đúng yêu cầu xác nhận. Chạy lại cùng nguồn không tạo bản ghi trùng.
- Ca hủy cập nhật đúng hoạt động gốc. Ca hoãn có lịch mới chuyển đúng lịch. Ca hoãn chưa có lịch giữ lịch cũ và đánh dấu hoãn. Bài hai hoạt động chỉ hủy đúng mục được nêu.
- Diễn tập rollback trên VPS đi qua Gemini v7 → Jev v23 → HTTP 402 mô phỏng → Gemini v7. Môi trường đánh giá đọc quy chế đã duyệt và dùng dữ liệu công khai hoặc fixture tổng hợp.
- Nhánh công cụ nghiệm thu đạt 1.267 test với PostgreSQL thử. #129 và commit sau merge đều qua Tests, Lint và Secret scan. [PR #129](https://github.com/1am1am/Agentic-Virtual-Assistant/pull/129) · [CI #129](https://github.com/1am1am/Agentic-Virtual-Assistant/actions/runs/47866694753)

Báo cáo JSON và Markdown đầy đủ nằm trong `/home/deploy/campusquest-eval/reports/vps-694f0aa-20261207`. Bước kế tiếp là canary Jev v23 với Gemini hỗ trợ tắt. Cấu hình production cần khóa TypeSafe riêng và xác nhận triển khai. [Kế hoạch](JEV_MIGRATION_PLAN.md) · [Runbook](../../docs/notes/deploy-runbook.md#31-jev-extraction-rollout)
