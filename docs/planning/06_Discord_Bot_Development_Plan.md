# Planning 06 — CampusQuest Discord Bot Development

| Field | Value |
| --- | --- |
| Status | Discord MVP implementation in progress. See the [deployment and staging runbook](07_Discord_Runbook.md). |
| Baseline inspected | GitHub main at `09809f5` on 04/12/2026 |
| Implementation owner | One developer. Existing module owners review the boundaries they own |
| Runtime | Existing FastAPI app, PostgreSQL and APScheduler on the CampusQuest VPS |
| First demo | A Discord member without a CampusQuest account finds a newly published activity and filters the catalog |
| Linked demo | A linked student who chose to receive DMs gets a schedule change for an activity they planned. A second student with DMs blocked still receives the web notification |

## 1. Product scope

Use one Discord application installed in the CampusQuest server. A member with permission to use commands can browse and filter published activities without a CampusQuest account. CampusQuest authenticates and links a user only for personal features. Linking and choosing to receive DMs are separate actions.

| Priority | Deliverable | Release checkpoint |
| --- | --- | --- |
| MVP 1 | `#hoat-dong` publication feed and `/hoat-dong` search with filters, detail links and private responses | Can be demonstrated with one activity published after activation and a member without a CampusQuest account |
| MVP 2 | Authenticated Discord linking, per-group consent, test DM, linked status, disable/unlink, DMs for confirmed schedule changes and cancellations | Can be demonstrated with an opted-in recipient, a blocked recipient and an unaffected third account |
| MVP 3 | Registration deadline and start reminders from the existing Tracker schedule | Can be demonstrated with a fixed clock and expiry/reschedule handling |
| Follow-up | An optional digest of personal activity recommendations from the existing recommendation service | Ship separately once MVP 1–3 are stable, with its own consent and release gate |

Keep the server and message format stable as features ship. A student can continue using search after disconnecting. The web app remains the destination for personal ĐRL, Google Calendar, participation changes, approval and corrections. User Install outside the CampusQuest server, open-ended chat, Zalo, multi-server configuration and proactive marketing are outside this release.

## 2. Discord server to build

Create a staging server first, named **CampusQuest Test**. Use the same category, channels and roles for **CampusQuest HCMUS**. Give each environment a separate Discord app, guild/channel IDs, OAuth credentials and CampusQuest test or production database. Use staging for dummy accounts and activities.

| Category | Text channel | Purpose and posting policy |
| --- | --- | --- |
| **Bắt đầu** | `#bat-dau` | Staff pin a short guide with `/hoat-dong`, a link to the web and an explanation of optional DMs |
| **Bắt đầu** | `#quy-dinh` | Staff post rules, privacy expectations and how to ask for private help |
| **Hoạt động** | `#hoat-dong` | The bot publishes and edits activity cards. Members view the feed. Keep this channel read-only for members |
| **Hoạt động** | `#tra-cuu` | Members use slash commands and select menus. Search results and setup replies appear only to the user |
| **Hoạt động** | `#thao-luan` | Members discuss activities and ask general questions |
| **Hỗ trợ** | `#tro-giup` | Usage questions and FAQs. Staff direct account-specific cases to the private support route advertised in `#bat-dau` |
| **Hỗ trợ** | `#gop-y` | Product feedback with public examples or redacted screenshots |
| **Vận hành** | `#bot-ops` | Private to operators. Setup checklist, release status and incident notes with sanitized identifiers |

| Role | Access |
| --- | --- |
| `@everyone` | Read onboarding and the feed, use application commands in `#tra-cuu`, participate in the designated discussion and support channels. Keep public channel access limited to the intended server audience |
| `Điều phối viên` | Manage pins, support and moderation. Discord moderation roles are independent of CampusQuest RBAC |
| `Vận hành bot` | Read `#bot-ops`, maintain Discord app/server configuration and coordinate rollback with M1. Keep a second operator for ownership continuity where possible |
| Bot role | View the intended channels, send and edit its own messages, and embed links in `#hoat-dong`. Grant only permissions needed by the features tested. Keep Administrator, Manage Roles and Manage Messages disabled |

Install the app with **Guild Install**, `bot` and `applications.commands`. Register guild-scoped commands against the configured guild, using a documented register command or script with a dry-run preview. Scope editing to the target app and guild. Enable commands in `#tra-cuu` in Discord's integration settings and verify the restriction in the application too. Disable privileged intents and use HTTP interactions. Run a member-role check and verify the staff category is hidden from members before inviting students. [App installation](https://docs.discord.com/developers/quick-start/getting-started#choosing-installation-contexts) · [Discord permissions](https://docs.discord.com/developers/topics/permissions) · [Application commands](https://docs.discord.com/developers/interactions/application-commands)

## 3. Commands and visible behavior

All member commands start in `#tra-cuu`. DM is the destination for proactive delivery. The app accepts supported slash commands or components, and all setup responses are ephemeral in the guild.

| Feature | Member experience | Source of truth |
| --- | --- | --- |
| **Publication feed** | One card per newly published activity in `#hoat-dong`. Show title, start/date, venue or format, registration deadline when known and **Xem trên CampusQuest**. Edit the same card after a schedule change or cancellation and put **Đã đổi lịch** or **Đã hủy** first | M6 `ActivityPublished`, `ActivityChanged` and `ActivityCancelled`, plus a freshly read public Catalog record |
| **`/hoat-dong`** | No arguments required. Default to the next seven Vietnam calendar days, including today and activities currently in progress if Catalog marks them as upcoming. Show up to five results per page, soonest first, with previous/next buttons. Use a select menu or typed choices where useful | M6 `search_activities()` and `ActivitySearchQuery` |
| **Search options** | `tu-khoa`, `thoi-gian` (7 days, 30 days), `co-so`, `hinh-thuc`, `chu-de`, `hang-muc` and `con-dang-ky`. Distinguish a topic tag such as volunteering from a regulation category such as C2. Use canonical codes as values and Vietnamese labels as display text | Catalog validation and shared reference data |
| **`/lien-ket`** | A private response opens **Liên kết Discord** on the CampusQuest web app. The student signs in or registers, returns to the same page and confirms their identity through Discord OAuth. The link itself makes no account change | Authenticated web settings and Discord identity |
| **`/nhan-tin trang-thai`** | Show whether this Discord identity is linked, enabled groups, and the result of the latest test DM. Offer the settings link when needed | Discord link and delivery status |
| **`/nhan-tin bat`** | Open the authenticated settings page to opt into **Đổi lịch và hủy**, **Nhắc hạn và giờ bắt đầu**, or **Gợi ý hoạt động** as each group becomes available. Start each group off by default | Explicit, per-group web consent |
| **`/nhan-tin thu`** | The linked member requests a single test message through the delivery path used for real DMs, subject to a cooldown. Return an ephemeral acknowledgement, then record the actual result | Discord message send result |
| **`/nhan-tin tat`** | A confirmation button or the authenticated settings page turns off all Discord DMs. Individual groups can be turned off from the settings page. Unlink is a separate confirmed web action | Linked member's own settings |

Show dates and times in `Asia/Ho_Chi_Minh` and use **Chưa rõ giờ** for date-only activities. Use **Chưa công bố thời gian mới** for a postponement with no new time. Use **Đã hết hạn đăng ký** where applicable. A missing deadline remains missing and never produces a reminder. Empty results show **Chưa có hoạt động phù hợp** and let the member change the filter. Labels and consent text stay in Vietnamese.

Filter the feed and search to published rows. A cancelled activity can appear only as an update of its existing public card or as a permitted personal notice. A Catalog result keeps only the fields intended for Discord. The web link is built from the configured CampusQuest origin and the canonical activity ID. Currently the web details route may require sign-in, so the bot card itself answers the basic public questions.

Use a short-lived, tamper-resistant pagination state with the Discord user, guild and selected canonical filters bound to it. An expired or foreign button replies privately with **Bộ lọc đã hết hạn. Hãy chạy lại /hoat-dong.** A compact opaque ID with a bounded in-process cache is sufficient for this read-only state on one worker. Restart invalidates it cleanly.

## 4. Implementation design

### 4.1 One runtime and ownership boundaries

Use the existing synchronous FastAPI app, PostgreSQL and the single-worker APScheduler deployment. Use Discord HTTP interactions and Discord REST API v10. `httpx` and `cryptography` are already runtime dependencies at the inspected baseline. Keep transport code separate from search, linking, rendering and delivery decisions so tests can fake the provider and future channels can reuse source services.

| Proposed area | Responsibility |
| --- | --- |
| `app/modules/discord/service.py` | Orchestrate read-only search, link settings and notification dispatch through existing module services |
| `app/modules/discord/web.py` and `security.py` | Receive signed interactions, enforce guild/channel scope, serve signed-in settings and handle OAuth |
| `app/modules/discord/client.py` and `rendering.py` | Fixed Discord endpoints, timeout/error mapping, deterministic Vietnamese payloads and safe content |
| `app/modules/discord/delivery.py` and Discord-owned models | Durable delivery records, message mapping, retry policy and reconciliation |
| M1 composition and deploy files | Register feature-gated routes and jobs, authorize one signed ingress route at Caddy, wire settings and the new migration |
| M6 Catalog | Reuse public service reads and existing events. Keep private Catalog rows inside Catalog |
| M4 Notifications and M8 Tracker/Profile | Reuse the web notification, its recipients, session timing and cancellation rules. Review/add the narrow reads in §4.5 as necessary |
| M7 Recommendations | Reuse the signed-in student's ranked activity results for the later digest |

M1 assigns the task ID and approves integration scope, route ownership, new tables and migrations before schema work. The project keeps contracts frozen. If a new shared DTO or public service signature changes the documented contract, publish an approved change request before merging that change. M1 handles migration PR merge according to team rules. Stage PRs in dependency order so approval boundaries stay small. See [AGENTS](../../AGENTS.md), [Module I/O rules](../handoff/Module_IO_Rules.md), [team responsibilities](02_Team_Responsibilities.md) and [production roadmap](https://github.com/1am1am/Agentic-Virtual-Assistant/blob/09809f5/docs/planning/05_Production_Roadmap_Plan.md).

### 4.2 HTTP interactions and data exposure

- Add one signed HTTPS POST such as `/integrations/discord/interactions`. Caddy continues to block `/internal/*` and `/dev/*`. Session/CSRF rules continue to protect browser routes. The interactions route verifies the Discord signature on the exact bytes `timestamp + raw_body` before parsing JSON, including PING.
- Return `401` for bad or missing signature. Reject stale timestamps and oversized bodies with configured bounds. Reply `PONG` to signed PING without a DB read. Validate application's ID and, for actionable commands, configured guild and permitted channel. Authorization and account identity come from the signed payload and authenticated web session.
- Return or acknowledge interactive requests within Discord's 3-second limit. Use an ephemeral deferred response if needed and keep the interaction token in memory only. Bound catalog reads and handle expired response tokens gracefully. A repeated mutation interaction ID must lead to the same result, especially **Test DM** and **Disable**.
- Limit queries and response sizes with canonical allowlisted filters, a fixed page size and bounded input. Escape untrusted Markdown, normalize or omit raw links, and disable notifications from interpolated mentions with `allowed_mentions.parse=[]`. Keep link targets to CampusQuest. Strip submitter IDs, personal profile, scores, Google data, raw extracts, notices under review and tokens from renders and logs.
- Use three server-side flags defaulting to off. Proposed names are `FEATURE_DISCORD_ENABLED`, `FEATURE_DISCORD_DMS_ENABLED` and `FEATURE_DISCORD_DIGEST_ENABLED`. The main flag controls ingestion and browsing, the second enables outbound DMs, and the third also gates the weekly digest. With integration disabled, routes and scheduled sends stay off. If bot settings are incomplete, the bot stays unavailable and the core web app continues serving.

[Interaction signatures and PING](https://docs.discord.com/developers/interactions/overview#preparing-for-interactions) · [Response deadlines](https://docs.discord.com/developers/interactions/receiving-and-responding#interaction-callback) · [Message formatting and mentions](https://docs.discord.com/developers/resources/message#create-message)

### 4.3 Identity, consent and data retention

1. The bot's connect button goes to a fixed web URL. Start OAuth from a signed-in, CSRF-protected POST. Use Discord OAuth2 Authorization Code with only `identify`. Generate a random, short-lived one-time state, bind it to the CampusQuest user, current session and exact callback, and consume it atomically before exchanging the code. Verify Discord's issuer value to match `https://discord.com` when returned. Provider denial, expiry, a changed session or replay leave the account unchanged.
2. Read the Discord ID via `/users/@me` inside that exchange. Discard access and refresh tokens after identification. Persist the internal CampusQuest user ID and the canonical Discord user ID only for identity, plus connection/consent/test timestamps and delivery state. Enforce uniqueness on both sides. Display the identity returned by Discord for confirmation on the web before saving, and never replace an existing different link implicitly. If the flow requires a confirm step, keep only the verified ID and its session-bound, expiring confirmation reference.
3. Default consent for each group to off. Use each group's activation time as the earliest eligible notification time. Use a successful test DM before enabling automatic delivery to that link. Failed tests show **Chưa gửi được DM** and leave the CampusQuest notifications available. Allow explicit retest after the person adjusts Discord settings or joins the shared server.
4. Check the link, current consent and notification eligibility just before dispatch. Disable/unlink immediately prevents new sends and invalidates queued work. An outbound request that has already reached Discord may finish while preferences change. Report that limit accurately in the settings and test cancellation of queued work. Disable leaves the link available for later opt-in. Unlink removes the mapping and pending identity references. Account deletion uses cascading owned rows or the existing account-deletion hook approved by M1. Test deletion with an active and a pending link.
5. Proposed data retention for review by M1 is ten minutes for a pending OAuth request and 30 days for personal delivery diagnostics. Purge identifiers on unlink or account deletion and keep aggregate counters only when needed for operations. Keep public activity-to-message mapping while the feed card is in use. Describe linking, preferences, actual deletion behavior and support contact on the web privacy page or a linked settings notice.
6. Keep the app's bot token and client secret in the existing server secret mechanism. The app public key is for signature verification. Redact callback query strings (including `code` and `state`) in Caddy, Uvicorn and error logs. Avoid logging bodies, tokens, recipient IDs and authorization headers. Staging credentials stay distinct from production.

[Discord OAuth2 and state](https://docs.discord.com/developers/topics/oauth2#state-and-security) · [Discord user identity](https://docs.discord.com/developers/resources/user#get-current-user) · [Discord developer policy](https://support-dev.discord.com/hc/en-us/articles/8563934450327-Discord-Developer-Policy)

### 4.4 Public post delivery and recovery

- The post-commit handler records a bounded Discord delivery job in a new DB session. Keep the handler fast and keep HTTP off the Catalog commit path. Use `ActivityPublished` for creates. Apply `ActivityChanged` and `ActivityCancelled` only to current or pending mirrored activity IDs. Refresh the projection from Catalog when sending. Edits use the known Discord message ID. If a newer revision already reached Discord, skip the older update.
- Use a single outbound scheduler job at first with bounded batches, no overlapping runs and configured HTTP timeouts. Atomically claim due attempts in a short transaction, perform HTTP separately, then record outcome. Recover expired claims. Use one key per public activity for create and one key per revision for edits. Use exact channel and application IDs from settings.
- Persist a stable per-create Discord nonce of at most 25 characters and send it with `enforce_nonce=true`. Discord's protection covers a short recent window. After a response is lost, retry with the same nonce inside a conservative window. If the outcome remains unknown after that window, mark it `needs_review`. The operator verifies the channel and either attaches the existing message ID or requeues the exact activity. Repeated delivery or restart must never blindly create duplicates.
- The current event bus dispatches in-process after commit. A crash before the handler persists its job can miss an enqueue. Provide a dry-run reconciliation command to check a known activity ID against Catalog and its message mapping, then explicitly repair it. Include a release drill that recovers this gap. An authoritative durable publication feed or transactional outbox can replace the manual recovery if the team later requires automatic replay of every publication.
- Start the feed from a recorded activation timestamp and publish only new events thereafter. Keep initial backfill manual, reviewed and bounded. A deleted Discord card triggers review before recreation. If a mirrored activity becomes private or is removed, replace the card with a generic unavailable message or remove the bot's own card according to the approved moderation rule. The private record never supplies content.

[Discord Create Message and nonce](https://docs.discord.com/developers/resources/message#create-message) · [CampusQuest event bus](../../app/core/events.py)

### 4.5 Personal delivery and recommendations

- Use delivered, non-cancelled M4 web notifications for the linked CampusQuest user as the durable source. Keep `delivered_at`, unread state and bell behavior owned by M4. Use `list_notifications()` to validate the prototype. For the live dispatcher, agree with M4 on a bounded paginated read of delivered notifications since a configured, bounded lookback, using `(delivered_at, notification_id)` for stable pagination and enforcing user scoping. The bot must not rely on the default list's latest 30 or on unread state. Advance a scan cursor only alongside persisted Discord delivery rows, or rescan the bounded time window with unique keys. Scan only users with a linked, reachable and consenting channel.
- For changes and cancellations, preserve the Tracker recipients (planned or registered, including the existing actor exclusion where applicable). M8 currently writes both cases as `ACTIVITY_CHANGED`. Match `payload.revision_id` to the same activity's M6 revision and use the typed cancellation reason or schedule-field change. A rejected or pending proposal, unrelated metadata edit or unknown revision stays out of DM. If a notification is superseded before sending, send the latest applicable result or leave the earlier row in-app only.
- Use `REMINDER_DEADLINE` and `REMINDER_START` records as scheduled by M8 and delivered by M4. Recheck current activity status, effective deadline or selected session and the relevant participation state just before delivery. If the public DTO or M4 record alone cannot prove that a reminder is still current, request a narrow validity read from M8. Expire deadline reminders at the deadline and start reminders at the relevant start. Use a proposed 24-hour expiry for ordinary change notices, subject to M1 review. A cancellation should suppress every queued reminder for the affected activity and user.
- Before outbound DM, confirm membership of the configured guild using Discord Get Guild Member for that recipient. A confirmed departure blocks further automatic delivery until the user is eligible and successfully retests. Build a per-recipient key from notification ID, Discord link and delivery kind. Test DM keys use the interaction ID and a rate/cooldown policy. Handle Discord's permanent recipient/permission failures without repeated retries. Record temporary failures with scheduled retry, follow `Retry-After` for HTTP 429 and keep an attempt cap for transient errors. Never retry an ambiguous create past the safe nonce window automatically.
- Keep recommendation digests separate from urgent updates. Propose one summary per week with at most three still-upcoming published items from M7 `get_recommendations()`. Use the web rank order and only outward-safe fields. Send only to separately opted-in users, at one configured Vietnam-local time away from nighttime, with a unique key per link and week. A silent or empty week creates no DM. Use the web for personal reasons, scores and calendar context.

| Logical state | What to persist |
| --- | --- |
| Discord link | Unique internal user ID, unique Discord user ID, linked time, per-group consent activation times, latest test state and time |
| OAuth request | Hash of state, internal user and session binding, expiry and one-use status. For any pending confirmation, keep only a short-lived verified ID and a reference |
| Channel message map | Activity ID, fixed guild/channel, message ID, most recent applied revision or rendering fingerprint |
| Delivery job | Unique key, operation kind, source reference, optional owning user/link, state, attempts, next retry/expiry, stable nonce where applicable and safe outcome code. Rebuild content at send time |

No Discord job payload needs emails, calendar intervals, raw announcements, user tokens or personal scores. Index due jobs and use uniqueness for retry safety. Review the exact foreign keys and cleanup with M1 before creating new Discord-owned tables.

[CampusQuest Tracker recipients](../../app/modules/tracker/handlers.py) · [M4 notification reads](../../app/modules/notifications/service.py) · [Tracker reminder timing](../../app/modules/tracker/reminders.py) · [Discord rate limits](https://docs.discord.com/developers/topics/rate-limits#exceeding-a-rate-limit) · [Discord Get Guild Member](https://docs.discord.com/developers/resources/guild#get-guild-member)

### 4.6 Environment configuration to document

Record configuration names and environment ownership in the runbook. Use `DISCORD_APP_ID`, `DISCORD_GUILD_ID`, `DISCORD_FEED_CHANNEL_ID`, `DISCORD_COMMAND_CHANNEL_ID`, `DISCORD_PUBLIC_KEY`, `DISCORD_BOT_TOKEN`, `DISCORD_CLIENT_SECRET` and an exact `DISCORD_OAUTH_REDIRECT_URI` as proposed names. Reuse `PUBLIC_BASE_URL` for CampusQuest links. Use the OAuth client for the same Discord app and keep the token and client-secret values server-side. The deployment owner controls the staging and production flag sets and records the feed activation time.

## 5. Solo implementation sequence

These are work packages, not fixed dates. One developer completes and tests each package before picking up the next. Owner reviews can happen in parallel with isolated work. Each package must leave the web app usable and unused Discord features off. Start implementation on a fresh branch from the current `origin/main`.

| Order | Work package and files | Acceptance before moving on |
| --- | --- | --- |
| **D0 · Set up and record scope** | Create the staging server/app in the Developer Portal, write the role/channel checklist, and agree with M1 on the task ID, feature flags, owner reviews and approved HTTPS staging endpoint. Check privacy wording, rollback responsibility and the Catalog/M4/M8 read boundaries. Collect no live student data in staging | An operator has access, a student account has the expected Discord role permissions, and a settings-only change cannot cause production messages |
| **D1 · Search from Discord** | Add the signed interaction route, narrowly scoped settings, test transport and localized renderer. Register `/hoat-dong` in the staging guild and wire Catalog read-only filters and pagination | Signed PING works. A user with Discord membership and no CampusQuest account filters published activities. Wrong guild, stale/foreign buttons and private activities are covered |
| **D2 · Publish and edit activity cards** | Add the Discord-owned migration, message mapping, event subscribers and durable dispatcher. Wire the job into APScheduler. Add an operator dry-run and reconcile-one command. Confirm one-time channel activation and no automatic backlog posting | Publish a fixture via the real web workflow, observe one post, edit its existing card for a schedule change, mark it cancelled. Replay, restart, simulated outage and manual recovery pass. **First demo can ship here** |
| **D3 · Link and manage preferences** | Implement authenticated web OAuth start/callback/confirm, settings and account deletion handling. Add `/lien-ket` and `/nhan-tin`. Persist and verify a test DM using the dispatcher. Keep automatic DM production sending disabled | Two accounts prove ownership isolation, stale state and cross-account relinking are rejected, denied test DM is reported, and disabling or unlinking stops queued attempts |
| **D4 · Send schedule change and cancellation DMs** | Use M4 delivered rows and M6 revision reads with approved, bounded queries. Enable only the changes/cancellations group in staging and document current polling timings | The web notification appears for each eligible student. The DM reaches the consenting and reachable student. Older revisions, unrelated changes and duplicate jobs stay out of the recipient's inbox |
| **D5 · Send registration and start reminders** | Add the reminders group and use existing due notifications and current-participation validation. Exercise clock changes and expiration without waiting in real time | Deadline, selected multi-session, reschedule, cancellation and past-due tests pass. **Linked demo and reminders can ship here** |
| **D6 · Add the digest** | After MVP, add separate consent, a weekly scheduler path and an M7 recommendation projection. Select three public activity summaries, with links back to the web | One summary per consenting link per Vietnam-local week. Empty and opted-out cases produce none. Costs, privacy and retry behavior meet the same gates |

Keep changes small enough for practical review. D1 can merge disabled while the dispatcher is being built. Bank command names and UI copy early, but register each command in a live guild only when its behavior is ready. Keep the PR author, operator and release owner informed through the existing team workflow. Use the repository commit format with the task ID M1 assigns.

## 6. Test plan

### 6.1 Automated tests and expected results

Use the repo's pytest, an isolated PostgreSQL database with verified migrations, a frozen clock and a fake Discord HTTP transport. Assert both provider call count/payload and persisted state for delivery scenarios. CI uses `LLM_MODE=fake` and `GOOGLE_CALENDAR_MODE=fake`, with all Discord network calls disabled. Use generated signing keys and fictitious accounts for tests. A genuine Discord staging smoke is a separate check.

| ID | Layer | Scenario | Expected result |
| --- | --- | --- | --- |
| SEC-01 | Route | Correctly signed PING, valid JSON and configured app | Fast PONG, zero DB reads and zero outbound calls |
| SEC-02 | Route | Invalid/missing signature, altered bytes, stale timestamp, large body or malformed JSON | Generic failure with the approved status for the case. No parsing before signature verification, no operations or sensitive output |
| SEC-03 | Authorization | Signed command from wrong application, guild or channel | No search data exposure, user mapping or writes. Allowed guild/channel behavior is exercised separately |
| SEC-04 | Privacy | Pending/draft/rejected activity created by a different user and a previously public activity made private | Public queries exclude it, feed does not disclose private fields, a mirrored card is withdrawn safely |
| SEC-05 | Rendering | Title contains Markdown links, backticks, newlines, mentions or unexpectedly long Vietnamese text | Literal safe text, no mentions triggered, bounded payload and only validated CampusQuest links |
| SEC-06 | Privacy | Capture logs for OAuth, malformed payload, Discord provider exception and 401/429 | Logs contain safe status and attempt references. No authorization codes, state, tokens, cookies, raw bodies or recipient IDs |
| SEC-07 | Configuration | Main bot flag off, missing enabled settings, staging guild used with production settings | No live sends, safe failure with a useful diagnostic, and web health still works |
| SRCH-01 | Integration | Member with no CampusQuest account requests upcoming activities | Up to five published results in stable chronological order and link details intact |
| SRCH-02 | Integration | Combine time range, topic and category, campus, format, keyword and remaining registration | DTO filters match Catalog, and topic choices are distinct from ĐRL categories |
| SRCH-03 | Unit/integration | Empty results, invalid filter, date-only, unknown or missing deadline, closed registration and Vietnam midnight boundary | Vietnamese empty/validation response, no synthetic midnight, accurate deadline status, no date drift |
| SRCH-04 | Route | Next/previous on the last and first pages, replay an older button, use someone else's button, or restart with a previously issued button | No extra page or cross-user result. Expired state invites the member to rerun `/hoat-dong` |
| SRCH-05 | Route | Slow bounded search or expired interaction response token | Initial response is acknowledged within the Discord window. The expired token ends the interaction safely. A new command still works and the core app stays healthy |
| PUB-01 | Integration | Draft or rolled-back approval, followed by a committed publication | No post before commit. One card for the committed activity |
| PUB-02 | Integration | Same publication event twice or a dispatcher restart after success | One mapping and one Discord message |
| PUB-03 | Integration | Schedule changed, gathering postponed without a replacement time, then cancelled | Edit the existing message, show the correct state and safe time label, with no duplicate create |
| PUB-04 | Integration | Two changes arrive out of order, or cancellation arrives before initial dispatch | Older content cannot overwrite newer content. A newly queued but already cancelled activity does not get a first public post |
| PUB-05 | Integration | Crash after claim, timeout after Discord accepts create, retry within the nonce window | Lease recovers, same nonce used, one message mapping recovered |
| PUB-06 | Integration + drill | Unknown send outcome beyond nonce protection, lost post-commit enqueue or deleted Discord message | Needs review visible when applicable. Targeted dry run and recovery can reconcile without a duplicate, and recovery requires a public record |
| PUB-07 | Integration | Enable feed with an existing catalog and remove target channel permission | Existing catalog is not bulk posted. A permission problem is visible to operators, no reroute to another channel |
| LINK-01 | Route/DB | Signed-in valid OAuth, denial, unauthenticated callback, state/session mismatch, expired state and repeat callback | One reviewed mapping on success. Other paths leave mappings unchanged |
| LINK-02 | Integration | Two CampusQuest accounts link the same Discord ID, one user requests a different link, or a foreign user attempts a settings write | Unique constraints and ownership checks reject unsafe linking or mutation. An explicit disconnect/reconnect is required for replacement |
| LINK-03 | Integration | Confirm link and inspect settings, enable one group, run a test twice with the same interaction ID | All groups initially off, only selected group enabled, one test request is registered |
| LINK-04 | Integration | Disable a group, disable all, unlink and delete account while jobs are queued | Sender revalidates state before dispatch, stale jobs stop, owned mappings and user-identifiable diagnostic records are removed as specified |
| LINK-05 | Integration | Read and acknowledge a notification in the web, then collect for Discord | Eligible Discord handling is independent of read/unread, and it leaves web state untouched |
| DM-01 | Integration | Planned/registered eligible user, unrelated linked user and user enabled after the event | Only the eligible already consenting recipient can receive the update |
| DM-02 | Integration | Confirmed schedule change, cancellation stored as `ACTIVITY_CHANGED`, unknown revision and unrelated title edit | Typed changes map to their Vietnamese notices. Ambiguous or out-of-scope changes stay in-app |
| DM-03 | Integration | User blocks bot DMs or leaves the mutual server. User later explicitly retests with privacy corrected | Delivery records blocked state and stops automatic retries. The web notification remains available. A successful retest restores eligibility for future notifications |
| DM-04 | Integration | HTTP 429 with retry hint, transient provider failure, revoked app token, repeated notification scans | Respect provider wait, cap attempts, suspend unauthorized sends and persist one job per source |
| DM-05 | Integration | More than 30 notifications, repeated timestamps, app restarts between pages and partial inserts | Bounded stable pagination, no unintended replay before consent, no eligible row lost inside the defined age window |
| REM-01 | Integration | Deadline reaches due time for interested/planned users, then reaches deadline | One valid reminder per configured existing slot. A missed reminder after deadline is skipped |
| REM-02 | Integration | Multi-session activity with a selected session, missing start time and cancellation of another activity | Send only the valid existing reminder for the selected session. The missing time stays unknown and the cancelled activity's pending DMs expire |
| REM-03 | Integration | New schedule supersedes a due reminder, then old job resumes after an outage | Send eligibility uses current data. The old reminder is suppressed and the new schedule remains eligible |
| DIG-01 | Integration | Consenting user with ranked data, opted-out user and empty recommendations | At most three current published results in one digest, and zero sends for the other two cases |
| DIG-02 | Integration | Retry, two scheduler ticks and Vietnam week rollover | One accepted digest per eligible link per local week. Replaying old runs leaves the current week intact |
| REG-01 | Regression | Enable/disable integration with web auth, Catalog, Tracker, notifications, Calendar and `/health` | Existing routes, login policy, scheduler and notification semantics pass regression checks. No external bot outage turns a committed web change into a web 5xx |

### 6.2 Staging scenarios before merge

Use two member accounts and one moderator. Give one of the member accounts a CampusQuest test login for linking and leave the other without one until scenario S03. Use freshly created fixture activities with safe titles. Record the commit, date, guild/environment, expected and observed results, relevant attempt IDs, and redacted screenshots. Staging uses the same HTTPS proxy and access rules as production.

| ID | Walkthrough | Pass criteria |
| --- | --- | --- |
| S01 | Student without a CampusQuest login joins, reads `#bat-dau`, runs `/hoat-dong`, filters and presses next. Another account looks at `#tra-cuu` | First user gets useful results, response is private, account creation optional and moderator-only channels absent from both members |
| S02 | Staff approves/publishes an activity, then edits its time and cancels it through allowed web actions | One public feed message. It reflects the new time and final cancellation in place. The draft never appears |
| S03 | Link two test accounts, keep one DM blocked or choose the restrictive privacy setting, then request a test from both | Both see accurate status. Only the reachable tester receives the actual test DM. Use known consent and Discord settings for the two accounts |
| S04 | Link and enable only change/cancel messages. Plan an activity, then change its schedule and cancel it. Use a bounded job trigger in staging or wait for the configured poll | The opted-in eligible tester gets the expected notices. The blocked or disconnected tester has them in-app. An unrelated account receives no DM |
| S05 | Prepare deadline and selected-session start reminders, change the schedule, disable consent while a job is queued and restart the app | Reminders follow the current schedule. No stale reminder or notification after revocation. Web notification behavior is intact |
| S06 | Send logs through the review checklist, stop Discord operations with flags on staging and re-enable after recovery | No readable secrets or student data in evidence. Flag stop contains the outage and web remains live. Repair and restart behavior match the runbook |
| S07 | After D6, enable the digest on one test account, trigger the local weekly period twice | One short digest with active items and web links. Score breakdown, calendar details and personal profile data stay on the web |

Operational milestones for the first demo are a healthy CampusQuest test deployment, a connected staging Discord bot, one realistic public activity and one member without a CampusQuest account. Linked DM goes live only after the linked scenarios pass. Digest scenarios apply when that follow-up is included.

## 7. PR, rollout and rollback

Before opening each implementation PR, run from the branch root with the repo's local test PostgreSQL service. These paths are proposed and become runnable as their packages land.

```bash
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -q tests/unit/discord tests/integration/discord
uv run --locked pytest --cov=app --cov-report=term-missing
```

For schema work, show migration up/down on a disposable PostgreSQL instance and compatibility while the Discord feature is off. Never test a downgrade against the live database. Keep secrets out of Git and evidence. List completed automated test IDs, staging test IDs and any deferred items in the PR. Attach redacted evidence of the guild feed, member search, settings and a test DM when those are included.

- [ ] User-facing Vietnamese text, security checks, module boundaries, retention behavior and release acceptance reviewed.
- [ ] M1 approval and affected module reviews recorded. Link any CR and schema review. Match migrations to the actual latest main head.
- [ ] Relevant automated and staging scenarios pass at the PR head. Confirm PR has no conflicts with main.
- [ ] CI **Lint, Tests, Secret scan** all pass on the final commit. Use the repository's PR and squash-merge procedure. M1 merges migration PRs.
- [ ] After merge, deploy gated settings to the staging environment first or verify the pre-release commit there if staging tracks PRs. In production, enable the read-only search and public feed first, then DM only after the production configuration and operator smoke pass. Enable digest only after its separate release check.
- [ ] Record the guild/channel configuration, activation time, last successful smoke, rollback commit and owner in the operational runbook.

On incident, turn off DM/digest first for a private delivery problem or disable Discord entirely for a transport/security problem. Preserve web traffic. Stop and diagnose repeated auth or channel errors, rotate compromised credentials through the operator workflow, and inspect ambiguous sends by sanitized attempt ID. Resume with a single staging message or a consenting test account before wider activation. Leave additive data structures in place during an emergency application rollback if the previous app version ignores them. Restore or downgrade only with a tested, M1-reviewed database procedure.

## 8. Decisions to record before the corresponding stage

| When | Decision or evidence | Responsible |
| --- | --- | --- |
| D0 | Staging/prod guild and channel IDs, test participants, app ownership, assigned task ID, deployment owner, HTTPS path and config ownership | Implementer with M1 and Discord operator |
| D2 | M1 approval for Discord tables, permitted Catalog event reads, feed activation timestamp and policy for withdrawing a formerly public card | M1 and M6 |
| D3 | Confirmation flow, deletion/retention policy, privacy disclosure, integration feature flags and intended test-DM cooldown | M1 and relevant profile owner |
| D4–D5 | Paginated M4 delivery query, M8 current eligibility read, and which web notification classes may be mirrored | M4 and M8 with implementer |
| D6 | Digest time, maximum items, available catalog fields and staging evidence with synthetic recommendation input | M7 with implementer |

Release completion means the server can be used by an unlinked member, linked delivery works and can be shut off independently, and the regression checks remain green. The manual public-feed recovery in §4.4 is an explicit MVP trade-off for a single implementer. If unattended recovery of every committed publication becomes a release requirement, revise D2 with M1 before launch.
