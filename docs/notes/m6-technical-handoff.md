# M6 — Tài liệu kỹ thuật và kiểm thử

Quay lại [bản đồ tài liệu M6](m6-handoff-index.md). Dành cho người triển khai, người review code và AI hỗ trợ họ. Xem [đặc tả gốc của M6](../modules/M06_Activity_Catalog_and_Dedup.md) để tra yêu cầu. Tài liệu này ghi lại kết quả triển khai, đề xuất liên module và bằng chứng test. Khi có khác biệt giữa bản local và đặc tả, đọc [sổ thay đổi](m6-changes-and-integration.md) để xác định điểm đã làm, điểm còn thử và điểm cần nhóm chốt.

Bắt đầu bằng [hợp đồng API và dữ liệu](../03_API_and_Integration_Contracts.md), [quy tắc trao đổi giữa các module](../handoff/Module_IO_Rules.md) và [thiết kế database](../02_Database_Design.md). Sau đó đối chiếu source và test tại commit của checkout đang làm. Giữ đúng quyền sở hữu module. Dùng bằng chứng local để chọn ca cần chạy lại trên bản tích hợp, và ghi rõ có mô phỏng thành phần nào.

## Bàn giao tích hợp cho các module

M6 đã làm bản local cho tám đầu việc, từ lưu hoạt động đến tìm kiếm, gộp trùng, lịch sử và tóm tắt thay đổi. Nhóm có thể xem danh mục và trang chi tiết qua bản xem thử. Khi ráp app chung, M1 và M6 cần kiểm lại đăng nhập, bố cục và các ô lấy dữ liệu từ module khác.

Việc cần ưu tiên là tránh sửa nhầm dữ liệu. Ví dụ, khi người dùng xác nhận đổi cơ sở, phòng và Zoom cũ phải được giữ nếu họ không sửa chúng. M9 và M6 cần kiểm lại trường hợp này trên luồng xác nhận thật. M1, M9 và M6 cũng cần kiểm rằng khi một mục trong bài nộp bị hoàn tác, hệ thống chỉ phát thông báo cho những mục đã lưu thành công.

Các mục A/B dưới đây giúp tìm lại quyết định khi cần. A là chi tiết nội bộ M6. B là đề xuất có thể ảnh hưởng module khác và được đưa ra để nhóm thảo luận. Mốc main tham chiếu là `638183e`, nền cơ sở dữ liệu T1.3 ở `c1048ac` và hợp đồng dữ liệu phiên bản 1.3.0. Kết quả thử trong mục này thuộc bản local theo từng lượt chạy.

Mọi đường dẫn code và lệnh trong mục này tính từ gốc repo. Các liên kết Markdown đi từ chính file tài liệu này để mở được trên GitHub. Tên log hoặc bộ test ngoài repo chỉ dùng để nhận diện bằng chứng khi M6 chia sẻ kèm PR.

### Phạm vi đã làm

| Việc | Bản local đã có gì? | Cần ai kiểm tiếp và kiểm gì? |
|---|---|---|
| T6.1 | Lưu/đọc hoạt động, buổi, nguồn và quyền xem theo model T1.3 | M9 thử gửi một bài qua luồng tiếp nhận thật và kiểm hoạt động được lưu đúng. M7 chốt cách xử lý thiếu giờ kết thúc. |
| T6.2 | Danh sách, chi tiết, tìm/lọc, phân trang và thẻ hoạt động. Lượt ASGI tập trung M6-037 ghi 18 pass với khung mô phỏng. | M1 ráp khung trang và đăng nhập thật. Cùng M6 kiểm màn hình 360 px, thao tác bàn phím và các ô chi tiết. |
| T6.3 | Tạo vector qua adapter, chọn ứng viên, tính điểm và quyết định trùng | M1 thử kết nối dịch vụ AI thật. M3 đánh giá trên các cặp hoạt động đã được xác định là trùng hoặc khác. |
| T6.4 | Gộp theo nhóm trường, lưu lịch sử và tạo sự kiện | M1/M9 kiểm phát sự kiện qua SAVEPOINT, refetch, khác nguồn và hủy/hoãn. |
| T6.5 | Tạo tay, publish, merge, sửa, hủy, reject | M9 kiểm cách chuyển lựa chọn LOCATION, lựa chọn cũ và vòng đời task. |
| T6.6 | Lọc ĐRL qua view T1.3, lịch sử chỉnh sửa | M5/M6 kiểm dữ liệu nhiều phương án ĐRL, nghĩa bộ lọc kết hợp và phân trang. |
| T6.7 | Bộ thử dedup, dữ liệu HCMUS bổ sung, benchmark SQL + Jinja | M3/M6 chạy tập mẫu đại diện, đo false SAME, recall và số lần hỏi. |
| T6.8 | Câu mẫu cho phần cơ bản (P0). Phần viết bằng AI (P1) mặc định tắt. | M1/M6 kiểm wiring, gateway/cache và fallback thật. |

### Giao diện khi ráp với các module khác

M1 phụ trách khung trang, điều hướng, CSS chung và đăng nhập. M6 phụ trách [danh mục](../../app/web/templates/catalog/list.html), [khung chi tiết](../../app/web/templates/catalog/detail.html), [lịch sử](../../app/web/templates/catalog/revisions.html) và [thẻ hoạt động](../../app/web/templates/components/activity_card.html). M5 phụ trách ô điểm rèn luyện, M7 ô gợi ý, M8 theo dõi và trùng lịch, M9 báo lỗi. [Phân công giao diện](../modules/Frontend_and_User_Interface.md)

Bản xem thử dùng bộ định tuyến và danh tính mô phỏng. Khi ráp app, mở hai trang M6 trong khung chung với tài khoản thật. Kiểm bố cục và màu, màn hình 360 px, thao tác bằng bàn phím, trạng thái rỗng và lỗi, các ô tải động, quyền xem trang chi tiết và quyền xem lịch sử. M6 chỉnh phần mình phụ trách. Nếu điểm lệch nằm ở khung trang hoặc kiểu dùng chung thì trao đổi với M1.

### Thay đổi và phương án đề nghị

Các chi tiết nội bộ (A01–A06) gồm cách tính điểm giống nhau, đọc cấu hình, tổ chức hàm, công cụ kiểm thử mô phỏng, cơ sở dữ liệu thử và điều phối công việc. Nếu thay đổi ảnh hưởng cách module khác hiểu đầu ra, ghi vào bảng phối hợp bên dưới dù code nằm trong M6. Tìm tiếng Việt không dấu là thay đổi người dùng nhìn thấy, nên mô tả và minh họa trong PR.

| Mục B | Trạng thái / tác động | Đề nghị để cùng thống nhất |
|---|---|---|
| B01 — nhiều hoạt động chung URL | Chính sách thử riêng. M6 nhận từng hoạt động, M9 biết số lượng toàn bài. M1/M3 liên quan nếu đổi dữ liệu chung/expected. | M9 truyền ngữ cảnh batch qua cách gọi đã thống nhất. Chỉ dùng shortcut khi một hoạt động và đích rõ. Với nhiều mục, xét nhiều tín hiệu. Test cả lần chạy lại. |
| B02 — thiếu embedding | Có hướng tính lại từ tín hiệu còn lại. Có thể đổi số lần M9 phải hỏi; M3 cần đo lại. | Giữ API retry ở M1. Đánh giá policy thiếu vector riêng, tách khỏi kết quả có vector. Cùng chốt tiêu chí tự gộp. |
| B03 — cờ hủy/hoãn | Đề xuất chưa là contract chung. M1/M2/M6/M9/M3 liên quan. | Thống nhất ý nghĩa hai dấu hiệu, phiên bản prompt/cache/fixture và đầu ra cũ. Cờ cũ chưa phân biệt được hủy hay hoãn. |
| B04–B05 — xử lý notice | Cần M9 hiển thị trạng thái chờ và xác nhận đúng đích/hành động. M1 nếu phải đổi dữ liệu chung. | Notice hoãn chỉ cập nhật thông tin lịch đã xác nhận. Chưa có ngày mới thì giữ lịch cũ và giải thích. Không lấy ứng viên mơ hồ làm đích chắc chắn hoặc tạo event giả từ notice. |
| B06 — hủy lặp | M6/M9 kiểm thông báo và lịch sử. M8 cần kiểm hành vi nhận event. | Nhận lại cùng lần hủy mà không phát thông báo lần hai, giữ kiểu trả về hiện tại. Chứng minh bằng test phát event thật. |
| B07 — job chạy lại | Cơ chế dùng khóa và outcome đã lưu được thử với M9 mô phỏng trên PostgreSQL. | M9 xác thực giao dịch thật, kiểm hai worker và các điểm dừng trước/sau commit. Ràng buộc link activity/raw chưa chứng minh toàn bộ job chống trùng. |
| B08 — thử model API | Đề xuất đánh giá, chưa chọn model chạy thật. M1/M3/M6. | Thử Gemini Embedding 001/2 và OpenAI embedding 3 small/large trên cùng bộ nhãn 768 chiều, giữ vector từng model riêng. Tách benchmark khỏi fallback runtime. |
| LOCATION và lựa chọn cũ | Raw conflict đã tái hiện mất phòng/Zoom khi M9 double chuyển mọi khóa thẳng sang edit. Phạm vi gồm M9/M6, M1 nếu phải đổi contract. | Phân biệt trường không được nguồn cung cấp với giá trị xóa có chủ ý. Giữ explicit null cho thao tác người dùng. Đối chiếu giá trị hiện hành và áp edit trong cùng cơ chế giao dịch/khóa nếu chặn lựa chọn cũ. |
| Collection/giờ kết thúc/bộ lọc kết hợp | Còn điểm nối M2, M7 hoặc M5. | M2 kiểm nguồn im lặng so với list rỗng, nhất là tags/sessions khi refetch. M7 thống nhất nghĩa thiếu end. M5/M6 chốt category và basis có phải cùng phương án điểm. Test theo lựa chọn rồi ghi lại vào contract/tài liệu tương ứng. |

### Bằng chứng và lệnh chạy lại

| Lượt chạy lịch sử | Số lượng và phạm vi | Giới hạn |
|---|---|---|
| Review 039 | 7 test tập trung, lượt rộng riêng 1.970 pass contract/unit/quality | Hai lệnh riêng, không cộng. |
| Review 038 | 1.974 pass, 4 ca PostgreSQL opt-in skip | Các ca skip chưa có kết quả ở lượt này. |
| Chuyển nền T1.3 | 1.978 pass, 2 skip ở bộ test cutover. Smoke có 5 nhóm public M6 chạy PostgreSQL scratch. | Mỗi kết quả có log riêng. |
| Đối chiếu Claude Desktop | 181 pass, 4 skip. Có grouped edits, M9 double, UI và probe LOCATION. | Probe pass vì tái hiện lỗi trong điều kiện xác định. |
| Harness TCP PostgreSQL scratch | 10 pass theo log lịch sử của M6. Có retry, outer commit/rollback + SAVEPOINT, ba ca LOCATION, hai ca collection, thiếu end và benchmark 2.000 dòng. | PostgreSQL thật. M1 và M9 được mô phỏng. Bốn ca opt-in gốc là một bộ riêng. |
| Dữ liệu HCMUS | Bộ crawl mở rộng có 12 hoạt động bổ sung, 7 cặp gắn nhãn thử (4 same, 3 different). Con số 6 trong báo cáo bàn giao thuộc tập ứng viên ở mốc trước, không dùng để mô tả bộ crawl. | Chưa đủ để xác nhận mục tiêu 0 false SAME và recall ≥80%. |
| Preview HTTP | Danh sách, tìm/lọc/phân trang, rỗng, hủy, chi tiết, quyền pending mô phỏng. | Cần rerun với auth, layout và các ô thật. |

Trong log harness, DB thật còn canonicalizer, vector one-hot, event buffer và điều phối M9 là mô phỏng. Fixture tắt view ĐRL. Hai ca collection gọi planner thuần dù nằm trong cùng bộ. Benchmark là SQL + Jinja tuần tự trên 2.000 dòng, với bốn kịch bản có p95 3,01–7,55 ms trong log này. Cần đo riêng HTTP và các module thật khi ráp.

| Ca ghi nhận hành vi hiện tại | Cách đọc PASS |
|---|---|
| LOCATION `[raw]` | Xác nhận lỗi tái hiện được: kết quả thành `(LT, None, None)`, mất Phòng A và Zoom. |
| Collection `[refetch]` | Xác nhận planner gộp cùng URL ghi đè tags bằng `[]`. Cần biết nguồn thực sự nói rỗng hay chỉ im lặng trước khi chốt đây là lỗi trên pipeline thật. |
| `recommendation_missing_end_gate` | Xác nhận cổng hiện tại ném `RuntimeError`. M6/M7 cần chốt nghĩa thiếu giờ kết thúc trước khi sửa kỳ vọng. |

Ba ca trên được ghi là phép thử đặc tả hành vi hiện tại. Khi sửa hành vi, viết test kỳ vọng đúng rồi rà lại vai trò của ca tái hiện. Ca LOCATION scoped giữ được phòng/Zoom và một ca giữ Phòng B qua hai giao dịch tuần tự. Hai giao dịch sửa đồng thời cùng trường còn cần test.

Đứng ở thư mục gốc bản code và dùng môi trường Python của dự án. Bộ kiểm sau có trong cây test của bản M6 bàn giao:

```bash
LLM_MODE=fake GOOGLE_CALENDAR_MODE=fake uv run pytest -q -rs \
  tests/integration/catalog/test_catalog_quality.py \
  tests/integration/catalog/test_m9_contract_simulation.py
```

Harness TCP lịch sử nằm ngoài cây test, tên `test_m6_local_postgres_simulation.py`. Muốn chạy đúng lượt đó cần nhận artifact từ M6, giữ đúng phiên bản file import `tests/integration/catalog/test_catalog_postgres.py` và dùng PostgreSQL scratch riêng. Khi tích hợp, dùng bảng dưới để tái tạo các ca với dependency thật và ghi kết quả mới. Các số liệu lịch sử phục vụ đối chiếu.

| Ai nên chạy lại | Ca tối thiểu khi ráp thật |
|---|---|
| M1 + M6 | Router/layout/auth, quyền user khác và fragment, gateway, buffer sự kiện trước/sau commit. |
| M2 + M9 + M6 | Một/nhiều hoạt động chung URL, thiếu vector, notice cũ/mới, list rỗng vs thiếu và retry hai worker. |
| M9 + M6 | Đổi cơ sở giữ phòng/Zoom, xóa có chủ ý, stale choice, chọn đúng đích khi hủy, rollback riêng từng mục. |
| M5/M7/M8 + M6 | View nhiều phương án điểm, không lặp dòng; thiếu end khi gợi ý; badge/tracking và hủy không gửi hai lần. |
| M3 | Fixture đúng contract, Golden dedup, quyền truy cập, kiểm thử xuyên module và báo số pass/fail/skip. |

Mỗi lượt chạy lại ghi commit, môi trường, bộ test, số mẫu, số pass/fail/skip, link log và dependency nào đang giả lập. Dùng ca đã ghi làm điểm bắt đầu và chạy lại trên bản tích hợp.


### Các quyết định kỹ thuật cần nhóm phản hồi

- **LOCATION và lựa chọn cũ.** Đề nghị M9 chuyển dữ liệu từ conflict sang edit theo ngữ cảnh và giữ các trường không được nguồn cung cấp. M6 giữ nghĩa explicit null cho người dùng thật sự muốn xóa. Claude gợi ý lọc None ngay ở đầu ra M6. Cần giữ phương án đó ở mức đề xuất cho đến khi M6/M9 và M1 nếu liên quan contract thống nhất cách biểu diễn thiếu hoặc xóa. IO-43 mô tả JSON và chuỗi hiển thị, chưa định nghĩa lại nghĩa None. Nếu chặn lựa chọn cũ, so giá trị hiện hành và áp edit trong cùng giao dịch/khóa. Kiểm cả qua ConfirmationAnswer và qua hai kết nối đồng thời.
- **Danh sách rỗng.** IO-08 quy định unknown là None, collection rỗng là []. Vấn đề cần kiểm là M2 có còn phân biệt nguồn im lặng với nguồn nói rỗng tường minh khi chuyển sang DTO hay không. Không diễn giải [] luôn là unknown.
- **Sessions khác nguồn và thiếu end.** Các cổng hiện tại là phần cần xử lý trước nghiệm thu luồng liên quan. M6/M9 rà outcome cho xung đột sessions và lớp lỗi hợp lệ theo IO-53. M6/M7 chốt thời điểm kết thúc khi thiếu end.
- **Thứ tự đề nghị.** M1 + M9 + M6 ưu tiên sự kiện/SAVEPOINT, LOCATION và lựa chọn cũ. M2, M5 và M7 có thể xác nhận các quy ước dữ liệu của mình song song. Sau đó chốt phạm vi cờ hủy/hoãn và chạy lại các ca với pipeline thật. Báo kết quả theo từng PR.

### Nhận dạng lượt test

- Harness chạy từ thư mục ghi chú ngoài `tests/`. Hash dưới đây của harness khớp hash ghi trong log. File được nó import có hash ghi nhận ở lượt rà tài liệu này; log cũ chưa lưu hash file import, do đó không coi hash mới là bằng chứng lịch sử. Khi chạy lại, ghi hash cả hai file và mốc code được test.
- `test_m6_local_postgres_simulation.py` — SHA-256 `7cee3760eabfb6135a92670cec47720a25c6c386f2ae8163ca4862d30733428c`.
- `test_catalog_postgres.py` — SHA-256 `e9b9793cca41df483fcda706c47e5254c15f23ac8cd37c136ba8f3f941c29db6`.

- Lượt ASGI dùng log `M6-037-codex-review-3/pytest-direct-focused.log`, kết quả 18 pass. Bản đối chiếu cũ được giữ làm lịch sử. Chưa chạy lại toàn bộ suite trên đúng diff dự kiến gửi PR trong lượt sửa tài liệu này. Làm phép kiểm đó khi phạm vi PR đã được chọn, kèm coverage, skip và log.

### File và ca kiểm tra theo module

| Nếu đang làm | Mở từ gốc checkout | Cách xác nhận đã xử lý đúng |
|---|---|---|
| M1 | `app/core/events.py`, `app/main.py`, `app/web/templates/base.html`, `docs/03_API_and_Integration_Contracts.md` | Khi A/C thành công và B rollback sau khi xếp event, outer commit chỉ gửi A/C; outer rollback gửi 0. Ráp template M6 vào layout và auth thật, kiểm ở 360 px. |
| M2 | `app/contracts/extraction.py`, `app/modules/extraction/`, `prompts/extraction/` | So đầu ra của bài im lặng với bài nói rõ danh sách rỗng. Kiểm bài nhiều sự kiện khác với một sự kiện nhiều buổi. Nếu tách cờ, test cả dữ liệu cũ dùng chung cờ với dữ liệu mới. |
| M3 | [test tích hợp catalogue](../../tests/integration/catalog/), [test đơn vị catalogue](../../tests/unit/catalog/) | Tách ca tái hiện với ca nghiệm thu. Dùng bộ nhãn đại diện và kiểm false SAME/recall. Ghi pass/fail/skip và thành phần mô phỏng của từng lượt. |
| M5 | [Model ĐRL](../../app/models/drl_eval.py), [model M6](../../app/models/catalog.py), [thiết kế DB](../02_Database_Design.md), [search.py](../../app/modules/catalog/search.py) | Cho một hoạt động nhiều phương án ĐRL. Lọc và đếm phải giữ một dòng hoạt động, phân trang đúng. Chốt category + basis cùng phương án hay độc lập. |
| M7 | `app/modules/catalog/service.py` hàm `list_recommendable_activities`, [API M7](../03_API_and_Integration_Contracts.md) | Chốt và test đầu vào thiếu `end_at` trước khi nối trang gợi ý. |
| M8 | `app/contracts/events.py`, các ô theo dõi/trùng lịch trong template chi tiết | Hủy đúng hoạt động chỉ cập nhật nhắc nhở một lần. Test với subscriber thật khi có. |
| M9 | `app/modules/ingestion/`, `app/modules/verification/`, `app/contracts/verification.py`, [upsert.py](../../app/modules/catalog/upsert.py) và [service.py](../../app/modules/catalog/service.py) | Đổi cơ sở vẫn giữ phòng/Zoom trừ trường được yêu cầu xóa rõ. Kiểm lựa chọn cũ và áp sửa cùng giao dịch. Thử hai worker cùng bài và notice mơ hồ không hủy nhầm. |


### Kiểm hồi quy giao diện sau bàn giao

- Preview ghi nhận khoảng ngày đảo trả 422, ô ngày trống trả 200, trang lịch sử và dạng fragment trả 200, pending và ID không tồn tại trả 404. Router, bộ nhận query và danh tính preview là phần mô phỏng. Bộ hồi quy gồm test catalogue pages, revision history và pages flow, 127 pass trong lượt tương ứng.
- Đợt tìm kiếm tiếng Việt ghi 99 pass ở nhóm search/read/candidate. Preview xác nhận tìm có dấu, không dấu, chữ hoa, tóm tắt không dấu và trạng thái không có kết quả. Xem [test tìm kiếm](../../tests/unit/catalog/test_search_service.py) và [test trang catalogue](../../tests/integration/catalog/test_catalog_pages_flow.py).
- Khi chạy lại, ghi số pass/fail/skip theo đúng lệnh và mốc code. Các lượt trên không cộng với ASGI 18 hay harness TCP 10. Khi có router và auth thật, kiểm lại riêng các route hiệu lực, quyền và phần hiển thị.
