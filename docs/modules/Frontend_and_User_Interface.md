# Frontend and User Interface (shared conventions)

| Item | Value |
|---|---|
| Owner of conventions, base layout and shared components | **M1** |
| Status | Base layout, error page, shared macros, filters and auth pages implemented in T1.7 (2026-11-25). Guide for page owners: `docs/notes/t1-7-style-guide.md` |
| Owners of pages | The module owner listed per page (§3) |
| Requirements | Spec §6.7 usability, security (XSS/CSRF); all page-related requirements |
| Stack | Jinja2, HTMX (vendored, pinned), Pico.css (chosen Day 1, never mixed with another framework), no JavaScript build step |

**Project context.** CampusQuest Assistant is a server-rendered Python web app (FastAPI + Jinja2 + HTMX) running on localhost for HCMUS students to submit announcements, confirm uncertain AI output, see ĐRL (Điểm Rèn Luyện) estimates, connect Google Calendar, get recommendations and track participation. Nine members build pages for their own modules; this document keeps the UI consistent and safe. There is no admin/moderator area and no chat page.

## 1. Purpose
One consistent, responsive, Vietnamese UI built by nine people without a frontend specialist.

## 2. Scope and responsibilities
- M1: `base.html` (navbar: Gợi ý, Hoạt động, Gửi thông báo, Theo dõi, ĐRL của tôi, Lịch; bell partial; open-tasks badge; user menu; flash; footer with regulation version and test banner), CSS, HTMX + CSRF, shared components, error pages, the style guide (`docs/notes/t1-7-style-guide.md`; a `/_styleguide` route is not in doc 03 §8, so it is deferred until a contract change, see `docs/notes/decisions.md`).
- Page owners: templates under `app/web/templates/<module>/`, their partials and routes.

## 3. Page inventory

| Page | Path | Owner | Key elements |
|---|---|---|---|
| Home | `/` | M7 | Logged out: value proposition + login. Logged in: "Bạn có N hoạt động cần kiểm tra" (M9 partial), top 5 recommendations, progress mini-bar, upcoming tracked activities. Until M7 delivers it, M1 serves a TEMPORARY `/` (`home_stopgap` in `app/main.py`): a not-onboarded user goes to `/onboarding`, everybody else sees a short page (decisions.md, 2026-11-26) |
| Login / Register | `/login`, `/register` | M1 | Login goes to `next` or `/`; register goes to `next` or `/onboarding` (a new account is never onboarded) |
| Onboarding | `/onboarding` | M8 (+ M5 step 2, M7 calendar button in step 3) | 3 skippable steps, progress indicator |
| Submit | `/submit` | M9 | Tabs: Dán nội dung / Đường dẫn / Ảnh poster (P1) |
| Submission status | `/submissions/{id}` | M9 | Polling partial; outcome cards with "Kiểm tra thông tin" buttons |
| New announcements | `/sources` | M9 | Newest article links of the public HCMUS pages. One cream tray per source (name, "Mở trang nguồn", check time); one white card per link nobody has sent yet (title clamped to 3 lines, the reason when the app read it but did not publish it, compact "Gửi thông báo này" button that posts to `/submit/url`); links already sent or auto-published sit in a compact "Đã xử lý" list. Styles in `static/css/sources.css`. Not in the nav bar: linked from `/submit` ("Xem thông báo mới từ trang của Trường và Khoa") and from the admin index (T1.16, 2026-12-07) |
| **Confirmation** | `/confirm/{activity_id}` | M9 | Original text left, fields right; highlighted uncertain fields with reasons; duplicate comparison; actions Đúng / Sửa / Không phải hoạt động / Cùng hoạt động / Khác hoạt động |
| My tasks | `/tasks` | M9 | Open verification and report tasks with expiry date |
| Report resolution | `/reports/{task_id}` | M9 | Reported field, suggestions with counts, accept (edit form) / keep |
| Catalog | `/activities` | M6 | Filters (collapsible on mobile), cards, pagination |
| Activity detail | `/activities/{id}` | M6 shell | Facts with field source labels, sessions, sources, report banner + buttons (M9), ĐRL panel (M5/M4), "Dành cho bạn" (M7), conflict badge + Track button (M8), revision history (M6) |
| Recommendations | `/recommendations` | M7 | Filters, ranked items with reasons, warnings, conflict badges, hide / not interested; banner to connect Google Calendar |
| Calendar month | `/calendar` | M7 | Month grid with four layers (tracked, recommended, busy, all published), previous/next month, day list and activity modals |
| Calendar settings | `/calendar/settings` | M7 | Status, connect/reconnect/disconnect, calendar selection (if allowed), "Cập nhật lịch", list of imported busy blocks (times only) |
| Tracker | `/tracker` | M8 | Grouped by status, allowed actions only, session picker, "Thêm vào Google Calendar" (M7 partial), official result form |
| Dashboard | `/dashboard` | M5 | Per-category bars: confirmed / current / expected / potential / target; score entry table |
| Profile | `/profile` | M8 | Profile form, weekly busy grid, one-off slots, timetable paste (P1) |
| Notifications | `/notifications` | M4 | List with links, mark read / mark all read |
| Regulation | `/regulation` | M4 | Categories, maxima, rules, citations; test banner |
| LLM call log | `/dev/llm-logs` | M1 | Development/demo only (flag); purposes, prompt versions, latency, no content |

## 4. Shared components (`app/web/templates/components/`)

| Component | Macro / include | Owner |
|---|---|---|
| `activity_card.html` | `activity_card(activity, extras: ActivityCardExtras \| None = None)` | M6 |
| `field_source_label.html` | `field_source(source)` → "AI trích xuất" / "Người dùng xác nhận" | M6 |
| `activity_form.html` | full activity edit form with highlight support (confirmation, manual form, edits) | M9 |
| `feedback_panel.html` | `hx-get="/partials/feedback/{id}"` | M9 |
| `open_tasks.html` | `hx-get="/partials/open-tasks"` | M9 |
| `badge.html` | `basis_badge(basis)`, `status_badge(status)`, `confidence_badge(level)`, `uncertain_badge(reason_vi=none)` | M1 |
| `conflict_badge.html` | `conflict_badge(conflict)` | M8 |
| `drl_panel.html` | `hx-get="/partials/drl-panel/{id}"` | M5 + M4 |
| `for_me_box.html` | `hx-get="/partials/for-me/{id}"` | M7 |
| `add_to_calendar.html` | `hx-get="/partials/add-to-calendar/{pid}"` | M7 |
| `track_button.html` | `hx-get="/partials/track-button/{id}"` | M8 |
| `bell.html` | `hx-get="/partials/bell" hx-trigger="load, every 60s"` | M4 |
| `empty_state.html`, `pagination.html`, `flash.html`, `form_errors.html` | `empty_state(title, hint, action_label, action_href)`, `pagination(page, base_path, params)`, `flash(messages)`, `form_errors(details, message_vi, labels)` | M1 |

## 5. Conventions

**Fixed Vietnamese labels:**

| Concept | Label | Style |
|---|---|---|
| Explicit ĐRL | "Từ thông báo" | solid badge + ✓ |
| Estimated | "Ước tính" + tooltip "Chưa được xác nhận chính thức" | outlined badge |
| Unknown | "Chưa rõ" | grey badge |
| Official score | "Đã xác nhận" | solid badge + text |
| Self-reported | "Tự khai" | neutral |
| AI value | "AI trích xuất" | small grey text |
| User-confirmed value | "Người dùng xác nhận" | small text + ✓ |
| Uncertain field | "Cần kiểm tra" + reason | highlighted box (border + icon, not color only) |
| Reported | "Có người báo thông tin chưa chính xác" | warning banner |
| Confidence | "Độ tin cậy: Cao / Trung bình / Thấp" | text |
| Conflict | "Trùng lịch" / "Trùng một phần" / "Chưa rõ thời gian" / "Không trùng lịch" + source ("Lịch học", "Lịch bận", "Lịch Google", "Hoạt động khác"), detail after a colon ("Lịch học: CTDL") | text + icon |
| Calendar | "Kết nối Google Calendar" / "Cập nhật lịch" / "Ngắt kết nối" / "Thêm vào Google Calendar" | buttons |

Dates: `Thứ Bảy, 21/11/2026 · 07:30–11:00` via `|vn_datetime` (`vn_datetime(start, end, has_time=…, year_inferred=…)`); date-only → no time; inferred year → "(năm suy đoán)". `|vn_date` formats a date, `|vn_time` prints only the local clock time `HH:MM` (to finish a range a page writes itself), `|weekday_label` names a weekday number (0 = Monday … 6 = Sunday), `|points` prints ĐRL points with a decimal comma and "Chưa rõ" when unknown. Every other filter returns an empty text for `None` and the code itself for an unknown code.

**Labels added by T1.7 (proposals by M1 until the team confirms them; §5 above stays the authority):**

| Where | Label |
|---|---|
| Overall basis `mixed` | "Hỗn hợp" (tooltip "Một phần từ thông báo, một phần ước tính") |
| Activity status | "Đã công bố", "Đã hủy", "Bản nháp", "Chờ xác nhận", "Đã từ chối" (same texts as `catalog/detail.html`) |
| Score source `system_estimated` | "Ước tính" (same tooltip as estimated) |
| Unknown status, basis or source | "Chưa rõ" (a raw code is never shown) |
| User menu | "Tài khoản", "Hồ sơ", "Hoạt động cần kiểm tra", "Thông báo", "Quy định ĐRL", "Đăng xuất" |
| Footer | "CampusQuest Assistant · HCMUS", "Quy định ĐRL đang áp dụng: <name> (<code>)", "Chưa có quy định ĐRL đang áp dụng." |
| TEST regulation banner | "Dữ liệu quy định thử nghiệm" (wording from M04) |
| Flash prefixes (read by screen readers) | "Thành công", "Thông tin", "Cảnh báo", "Lỗi" |
| Pagination | "Phân trang", "‹ Trước", "Sau ›", "Trang N" |
| Temporary home page (`home_stopgap.html`, deleted when M7 delivers `/`) | "Trang chủ", "Trang chủ đầy đủ (gợi ý hoạt động, hoạt động sắp tới) đang được hoàn thiện. Trong lúc đó, bạn có thể dùng menu phía trên hoặc các liên kết sau.", "ĐRL của tôi", "Theo dõi", "Hồ sơ" |
| Network errors | "Không kết nối được máy chủ. Hãy thử lại.", "Máy chủ phản hồi quá chậm. Hãy thử lại." |
| Misc | "Bỏ qua điều hướng" (skip link), "Thử lại" (retry), "Vui lòng kiểm tra lại các thông tin sau:" (form error headline), "Về trang chủ" |
| `/sources` (T1.16, proposals by M1) | "Thông báo mới từ trang của Trường và Khoa" (h1), "Mở trang nguồn", "Kiểm tra lúc <thời điểm>", "Gửi thông báo này" (card button), "Đã xử lý" (list title), "Đã tự đăng" (links to the activity), "Đã có người gửi", "Tất cả bài mới của nguồn này đã được xử lý.", "Chưa đọc được trang nguồn nào" (empty state) |

**Layout contract (T1.7):** `base.html` has no `<main>`: the page brings its own inside `{% block content %}`. Blocks: `title`, `head`, `content`, `scripts`, and `fragment` (only `error.html`). Every template receives `csrf_token`, `csrf_field_name`, `is_authenticated` and `current_path` from `app/core/templating.py`; a route must not pass keys with those names (context processors override the route context). Optional: `flash_messages` (`[{level, text}]`, current response only), `show_regulation_footer` (a page that may render while the database is down sets it to false). The footer and the TEST banner use the Jinja global `regulation_footer()` registered in `app/main.py`; it never raises. HTMX is configured in `<meta name="htmx-config">`: 4xx/5xx responses are swapped (422 form errors, error fragments), script tags in swapped content are refused. Pico is forced to its light theme (the colours were checked for contrast on light backgrounds only).

**HTMX patterns:** partials return fragments; full pages extend `base.html`; forms use `hx-post` + `hx-swap="outerHTML"` and return the form with errors (422) or a success fragment; long jobs poll every 2 s until the fragment drops the trigger; CSRF via `hx-headers` on `<body>`; no `hx-boost` on file uploads. Cross-module refreshes use the `HX-Trigger` event names in `handoff/Module_IO_Rules.md` §14.2; return paths use a `next` parameter validated by `core.urls.safe_next`. The OAuth connect button is a normal form POST (full redirect), not HTMX.

**Security:** autoescape everywhere; never `|safe` on user or announcement content; external links `target="_blank" rel="noopener noreferrer nofollow"`; no inline handlers with interpolated data; never display another user's email or name (submitters and reporters are anonymous to others).

**Responsive & accessible:** 360 px wide works; touch targets ≥ 40 px; every field has a `<label>`; WCAG AA contrast; status never by color alone; keyboard navigable; the confirmation screen stacks text above fields on mobile.

**Empty and error states:** every list says what to do next; error fragments show `message_vi` and the request ID.

## 6. Dependencies
Base layout and components by M1 on Day 3; owners start with static mock data on Day 2–3 and switch to services when stubs land.

## 7. Main flows (UI)
Spec workflows W1–W9 (doc 00 §6.4). The activity page loads its partials independently so one failing partial does not break the page.

## 8. Error handling and edge cases
- Partial error → "Không tải được phần này" + retry (`hx-get` again).
- Session expired during HTMX → `HX-Redirect: /login`.
- Long titles → CSS line clamp; full text on the detail page.
- Google OAuth denied/failed → `/calendar/settings` shows the reason and the manual-slot alternative.

## 9. Testing requirements
- Render tests per page (status 200, key labels present).
- XSS test: title `<script>alert(1)</script>` escaped on catalog, detail, confirmation, recommendations, tracker, notifications.
- Manual mobile check (360 px) before MS3 and MS5.
- **Page guards (bug bash #2):** `tests/unit/core/test_page_guards.py` fails when a module `web.py` builds its own Jinja environment or a template posts a form (`<form method="post">`, `hx-post`) without the CSRF token. Render with `app.core.templating.templates` and add `<input type="hidden" name="{{ csrf_field_name }}" value="{{ csrf_token }}">` to every POST form.
- **T1.7 tests:** `tests/unit/core/` `test_filters`, `test_base_templates` (base, error page and fragment, flash macro, navigation, CSRF header, XSS), `test_templating` (layout context, `regulation_footer`, `create_app` wiring), `test_components` (badges, pagination, empty state, form errors), `test_auth_pages` (login, register, `/dev/llm-logs`). None needs a database; the PostgreSQL tests of the auth pages (`test_auth_routes`, `test_auth_flow`, `test_llm_logs_page`) pin the markup these pages must keep.

## 10. Files / components
`app/web/templates/{base,error}.html`, `auth/`, `dev/`, `components/*.html`, `app/web/static/{css/app.css,js/app.js,vendor/htmx.min.js,vendor/pico.min.css,vendor/README.md}`, `app/core/templating.py` (context processors, shared `templates`), `app/web/filters.py` (`vn_datetime`, `vn_date`, `points`, `campus_label`, `tag_label`, `category_name`, `field_label`, `weekday_label`, `vn_time`).

## 11. Acceptance criteria
All pages in §3 follow §5; XSS test passes; mobile check passes; labels exactly as in §5.

## 12. AI coding assistant handoff
**Your task (page owners):** build your module's pages with `base.html` and shared components; do not create new global CSS or base templates.
**You may modify:** `app/web/templates/<your module>/**` and your components listed in §4.
**You must not modify:** `base.html`, other owners' components, global CSS (ask M1), or add JS frameworks/build tools.
**Hard rules:** autoescape always; labels exactly as §5; usable on mobile; no business logic in templates; never show other users' identities.
