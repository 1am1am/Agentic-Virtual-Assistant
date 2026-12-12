# Vận hành bot Discord CampusQuest

Bot dùng cùng FastAPI, PostgreSQL và APScheduler với CampusQuest. Chạy một worker. Các cờ Discord mặc định tắt. Staging và production dùng Discord application, guild, PostgreSQL và thông tin xác thực riêng.

## 1. CampusQuest Test

| Mục | Giá trị staging |
| --- | --- |
| Máy chủ | CampusQuest Test · `1578423697734115419` |
| Kênh thông báo | `#hoat-dong` · `1578424426951741490` |
| Kênh slash command | `#tra-cuu` · `1578424435382292624` |
| Vận hành | `#bot-ops`, chỉ vai trò vận hành và chủ máy chủ |
| Tính năng mặc định | Tắt cho đến khi người vận hành bật từng bước |
| Người dùng kiểm thử | Tài khoản và dữ liệu giả lập |

Tạo application staging riêng trong Developer Portal. Bật Guild Install với các scope `bot` và `applications.commands`. Giữ privileged intents tắt. Trong `#hoat-dong`, cấp bot View Channel, Send Messages và Embed Links. Cấp thêm Read Message History nếu dùng chức năng xác minh một card cũ qua lệnh reconcile. Giữ Administrator, Manage Roles và Manage Messages tắt. Dùng Integration Settings giới hạn lệnh vào `#tra-cuu`. Xác minh quyền trong chế độ thành viên thường. [Hướng dẫn Discord](https://docs.discord.com/developers/quick-start/getting-started) · [Quyền ứng dụng](https://docs.discord.com/developers/interactions/application-commands#permissions)

## 2. Cấu hình môi trường

| Cấu hình | Dùng cho |
| --- | --- |
| `PUBLIC_BASE_URL` | Origin HTTPS của web staging hoặc production |
| `FEATURE_DISCORD_ENABLED` | Nhận interaction đã ký và cho phép tra cứu |
| `DISCORD_APP_ID`, `DISCORD_GUILD_ID`, `DISCORD_PUBLIC_KEY` | Ứng dụng, guild và khóa công khai Discord |
| `DISCORD_COMMAND_CHANNEL_ID`, `DISCORD_FEED_CHANNEL_ID` | Hai kênh đúng của môi trường |
| `DISCORD_BOT_TOKEN` | Đăng ký lệnh và gửi tin qua Discord REST. Cài từ kho bí mật máy chủ |
| `DISCORD_FEED_ACTIVATED_AT` | Mốc ISO 8601 có múi giờ. Để trống để tắt feed. Chỉ nhận các sự kiện công bố từ mốc này |
| `DISCORD_CLIENT_SECRET` | OAuth liên kết. Cài từ kho bí mật máy chủ |
| `DISCORD_OAUTH_REDIRECT_URI` | Origin HTTPS nối với `/settings/discord/callback`. Khai báo URL trùng khớp trong Developer Portal |
| `FEATURE_DISCORD_DMS_ENABLED` | Bật DM thử và cho phép người đã thử thành công chọn từng nhóm DM |
| `FEATURE_DISCORD_DIGEST_ENABLED` | Dành cho D6. Giữ tắt trong MVP |

Proxy chỉ đưa `POST /integrations/discord/interactions` đến endpoint nhận Discord và giữ nguyên request body cùng hai header `X-Signature-Ed25519`, `X-Signature-Timestamp`. Giữ các luật chặn route nội bộ hiện có. Bỏ toàn bộ query string của `/settings/discord/callback` khỏi access log proxy. Web cần vẫn nhận query gốc từ Discord để thực hiện OAuth. Uvicorn qua cấu hình logging của ứng dụng bỏ query này khi ghi access log. Khi kiểm thử, xác nhận reverse proxy, web và HTTP client đều không xuất `code`, `state` hoặc thông tin xác thực. [Discord Interactions](https://docs.discord.com/developers/interactions/receiving-and-responding) · [Discord OAuth2](https://docs.discord.com/developers/topics/oauth2)

Với Caddy từ 2.8, khi site đã dùng access log, thêm `log_skip /settings/discord/callback` vào site block CampusQuest để bỏ riêng request callback khỏi access log của Caddy. Giữ log phản hồi đã lọc ở ứng dụng. [Tài liệu log_skip](https://caddyserver.com/docs/caddyfile/directives/log_skip)

Chạy migration bằng quy trình staging của M1 trước khi bật. Sau khi HTTPS chạy ổn, nhập URL endpoint vào Developer Portal để Discord gửi PING xác minh. Thêm redirect URI nếu bật liên kết. URL web production và URL web staging phải dùng đúng app/guild tương ứng.

## 3. Đăng ký lệnh và kiểm thử staging

Chạy từ thư mục gốc repo. Hai lệnh đầu chỉ in cấu hình lệnh, dùng được khi Discord chưa kết nối.

```sh
uv run --locked python -m scripts.discord_commands
uv run --locked python -m scripts.discord_commands --include-linking
uv run --locked python -m scripts.discord_commands --apply --guild 1578423697734115419
uv run --locked python -m scripts.discord_commands --apply --guild 1578423697734115419 --include-linking
```

Dùng lệnh thứ ba sau khi đường tra cứu sẵn sàng. Dùng lệnh thứ tư sau khi đã cấu hình OAuth và cài app. Script cập nhật từng lệnh dựa trên tên trong một guild. Trong container app đã deploy, dùng `python -m scripts.discord_commands` với cùng tham số để dùng môi trường ảo và biến cấu hình có sẵn.

1. **S01.** Dùng một thành viên chưa đăng nhập CampusQuest để tra cứu, lọc theo chủ đề và hạng mục, chuyển trang. Một thành viên khác kiểm tra phản hồi riêng tư và kênh `#bot-ops` ẩn.
2. **S02.** Qua luồng web, công bố một hoạt động, sửa lịch, hoãn chưa có lịch và hủy. Xác nhận cùng một card được cập nhật. Kiểm tra hoạt động đã có trước mốc bật feed không xuất hiện tự động.
3. **S03.** Liên kết hai tài khoản test, một tài khoản chặn DM. Gửi tin thử, xác minh trạng thái và điều kiện bật từng nhóm.
4. **S04.** Cho người dùng đã đồng ý theo dõi hoạt động, sau đó sửa lịch/hủy trên web. Kiểm tra người đủ điều kiện nhận DM, người chặn vẫn thấy thông báo trên web và người không liên quan không nhận gì.
5. **S05.** Kiểm tra nhắc hạn, nhắc giờ theo buổi, hủy hoặc dời lịch trước lúc gửi và tắt nhận tin khi job đang chờ. M4 kiểm tra hạn đăng ký hoặc giờ bắt đầu theo lịch hiện tại mỗi phút. Scheduler Discord quét mỗi 10 giây.
6. **S06.** Tắt cờ DM, sau đó tắt Discord trên staging. Xác nhận web vẫn hoạt động. Kiểm tra việc khôi phục feed một hoạt động và nhật ký đã lọc thông tin nhạy cảm.

Ghi SHA, phiên bản migration, ngày giờ, kết quả, tài khoản giả lập và ảnh đã che thông tin. S07 đi cùng phần digest sau MVP. [Plan và tiêu chí kiểm thử](06_Discord_Bot_Development_Plan.md#62-staging-scenarios-before-merge)

## 4. Xử lý gián đoạn

Để tắt gửi cá nhân, đặt `FEATURE_DISCORD_DMS_ENABLED=false` và khởi động lại ứng dụng. Tắt toàn bộ bằng `FEATURE_DISCORD_ENABLED=false`. Giữ nguyên các bảng khi rollback ứng dụng. Tác vụ công bố ghi hàng chờ feed cùng giao dịch với hoạt động. Khoảng mỗi 15 phút, bot kiểm tra bài đã đăng và các hoạt động công khai được công bố kể từ mốc bật feed. Bài Discord bị xóa có trạng thái `needs_review / missing_message`, còn hoạt động thiếu bản ghi feed có trạng thái `needs_review / missing_mapping`. Dùng lệnh đối soát ở dưới sau khi xác minh kênh. [Discord Create Message](https://docs.discord.com/developers/resources/message#create-message)

```sh
uv run --locked python -m scripts.discord_reconcile <activity-uuid>
uv run --locked python -m scripts.discord_reconcile <activity-uuid> --apply --guild <guild-id> --existing-message <message-id>
uv run --locked python -m scripts.discord_reconcile <activity-uuid> --apply --guild <guild-id> --verified-absent
```

Chạy lệnh chỉ đọc trước. Dùng `--existing-message` nếu tìm thấy card: script xác minh tác giả, kênh và link hoạt động. Dùng `--verified-absent` sau khi kiểm tra trực tiếp kênh và xác nhận card vắng mặt. Script chỉ xử lý một hoạt động đang công khai. Với hoạt động đã hủy, chỉ dùng tùy chọn gắn lại card có sẵn để cập nhật trạng thái hủy.

Nếu Discord từ chối token, worker dừng gọi bot API cho đến khi tiến trình được khởi động lại với cấu hình đã sửa. Khi Discord trả 429, worker tạm ngừng yêu cầu theo `Retry-After`. Khi DM bị chặn hoặc sinh viên rời guild, trạng thái sẽ yêu cầu thử lại. M4 vẫn phục vụ thông báo trên web. Các lượt gửi cá nhân được dọn sau 30 ngày tính từ lúc hết hiệu lực. Hủy liên kết hoặc xóa tài khoản dọn các bản ghi gắn với liên kết.

## 5. Kiểm thử ở repo

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -q tests/unit/discord tests/integration/discord
uv run --locked pytest --cov=app --cov-report=term-missing
```

Các test Discord dùng PostgreSQL local và transport giả lập. Dùng một database tạm riêng để thử `0003 → 0005 → 0003 → 0005`. Nghiệm thu Discord thật phụ thuộc URL HTTPS staging và Discord app đã cài. Giữ cờ gửi tự động tắt trên production đến khi S01–S06 đạt.
