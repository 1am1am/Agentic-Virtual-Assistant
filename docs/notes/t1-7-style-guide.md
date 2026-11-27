# UI style guide for page owners (T1.7)

| Item | Value |
|---|---|
| Owner | M1 |
| Written | 2026-11-25 (T1.7) |
| Authority | `docs/modules/Frontend_and_User_Interface.md` (labels §5, conventions) wins over this guide; this guide says how to use what T1.7 built |

Short version: extend `base.html`, bring your own `<main>`, use the shared macros and filters, never `|safe`, test at 360 px.

## 1. A page

```jinja
{% extends "base.html" %}
{% block title %}Hoạt động - CampusQuest{% endblock %}
{% block head %}<link rel="stylesheet" href="/static/css/catalog.css">{% endblock %}   {# only if the page needs it #}
{% block content %}
<main class="container">
  <h1>Hoạt động</h1>
  ...
</main>
{% endblock %}
```

- Blocks: `title` (write "<Page> - CampusQuest"), `head`, `content`, `scripts`. The layout wraps `content` in `<div id="content">` and has **no** `<main>`.
- Global CSS is only `app/web/static/css/app.css` (M1). A page-specific stylesheet goes in `{% block head %}`; do not restyle `.badge`, `.flash`, `.pagination`, `.form-errors`.
- A page that can render while the database is down sets `{% set show_regulation_footer = false %}` after `{% extends %}` (the footer then skips its lookup; `error.html` does this).

## 2. Context every template receives

`csrf_token`, `csrf_field_name`, `is_authenticated`, `current_path` come from `app/core/templating.py`. **Do not pass a key with one of these names**: Starlette lets context processors override the route's context.

Optional keys the layout understands: `flash_messages` (`[{"level": "success|info|warning|error", "text": "…"}]`, for the response being rendered only) and `show_regulation_footer`.

The footer and the TEST banner call the Jinja global `regulation_footer()`; it never raises.

## 3. Macros (import inside the block that uses them)

```jinja
{% from "components/badge.html" import basis_badge, status_badge, confidence_badge, uncertain_badge %}
{% from "components/pagination.html" import pagination %}
{% from "components/empty_state.html" import empty_state %}
{% from "components/form_errors.html" import form_errors %}
{% from "components/flash.html" import flash %}
```

| Macro | Use |
|---|---|
| `basis_badge(basis)` | `DRLBasis` / `OverallBasis`: "Từ thông báo ✓", "Ước tính", "Hỗn hợp", "Chưa rõ" |
| `status_badge(status)` | `ActivityStatus` or `ScoreSource`; unknown → "Chưa rõ", never the raw code |
| `confidence_badge(level)` | "Độ tin cậy: Cao / Trung bình / Thấp"; nothing for `None` |
| `uncertain_badge(reason_vi)` | box "Cần kiểm tra" + reason (border and icon, not colour only) |
| `pagination(page, "/activities", {"q": q, "tag": tags})` | `Page` DTO; keeps filters (a list repeats the key; `None` and `""` are dropped); base path must be internal |
| `empty_state(title, hint, label, "/href")` | every empty list says what to do next; the button needs both label and an internal href |
| `form_errors(details, message_vi, labels)` | summary above a form returned with 422; `details` is a mapping or a list; keys are labelled by `field_label` unless `labels` says otherwise |
| `flash(messages)` | used by the layout; pages normally only pass `flash_messages` |

## 4. Filters (`app/web/filters.py`)

`vn_datetime(start, end, has_time=…, year_inferred=…)`, `vn_date`, `vn_time`, `weekday_label`, `points`, `campus_label`, `tag_label`, `field_label`, `category_name(code, names)`.

- **Call `vn_datetime` with keywords.** The second positional argument is `end`, so write `{{ s.start_at | vn_datetime(has_time=s.start_has_time) }}`, never `vn_datetime(s.start_has_time)`.
- A template that needs a filter that does not exist asks M1 to add it to `app/web/filters.py`; `tests/unit/core/test_template_filters_registered.py` fails for every template that uses an unregistered filter.

- `None` gives `""` (`points` gives "Chưa rõ"); an unknown code is shown as it is.
- Pass **aware UTC** datetimes; the filters convert to `Asia/Ho_Chi_Minh` (a naive datetime raises `ValueError`).
- `category_name` needs the names from the active regulation (`{c.code: c.name for c in regulation.categories}`); without them it shows the code.
- Labels for tags, fields and campuses come from `data/vocab/*.yaml`; edit the YAML, never hard-code a label.

## 5. Forms and HTMX

- `hx-post` + `hx-swap="outerHTML"`; return the form with errors (status **422**) or a success fragment. 4xx and 5xx responses **are** swapped, so the error fragment appears in place.
- The CSRF header is set on `<body>`; a plain `<form method="post">` needs `<input type="hidden" name="{{ csrf_field_name }}" value="{{ csrf_token }}">`.
- Show each field's message next to its field (`aria-invalid`, `aria-describedby`), and one summary with `form_errors`. Only the summary has `role="alert"`, so nothing is announced twice.
- A partial renders its own empty and error state ("Không tải được phần này"); a failed GET fragment of status 500 or more gets a "Thử lại" button.
- No `hx-boost` on file uploads, no inline handlers, no `eval`; script tags in swapped content are refused.

## 6. Accessibility and responsive rules

- Must work at 360 px wide; touch targets at least 2.5rem (40 px); a table scrolls inside `<div class="table-scroll">`; long titles use `clamp-2` / `clamp-3`.
- Status is never colour alone: label text plus icon or border.
- Every field has a `<label>`; headings keep their order; keyboard focus is visible.
- Pico runs in its light theme only (`data-theme="light"`).
- External links: `target="_blank" rel="noopener noreferrer nofollow"`.

## 7. Security rules

- Autoescape is on for every `.html` template. **Never `|safe`** on user or announcement text (the render tests scan the layout files for it).
- Never show another user's name or email. Never put a secret or personal data in a template.
- Use the fixed Vietnamese labels of Frontend doc §5; do not invent another text for the same concept.
- Render only with the shared environment: `from app.core.templating import templates` and `templates.TemplateResponse(request, "<name>.html", context)`. A private Jinja environment has no `csrf_token`, `is_authenticated`, `current_path` or registered filters: every POST of the page then fails with 422 and the navigation is missing (bug bash #2). Do not put keys named `csrf_token`, `csrf_field_name`, `is_authenticated` or `current_path` in a route context.
- Every `<form method="post">` contains `<input type="hidden" name="{{ csrf_field_name }}" value="{{ csrf_token }}">`. An `hx-post` outside a form relies on the `X-CSRF-Token` header that `base.html` sets on `<body>`, so the page must extend `base.html` and be rendered with the shared environment. `tests/unit/core/test_page_guards.py` enforces both rules.

## 8. Manual check before MS3 and MS5 (360 px)

1. Open the page at 360 px wide (browser developer tools): nothing scrolls sideways except tables inside `.table-scroll`.
2. Navigation: the six links scroll in one row; the current section is bold with an underline.
3. User menu opens, every entry is tappable, "Đăng xuất" works.
4. Submit an invalid form: the summary appears once, each field shows its message, the screen reader reads the summary.
5. Switch the regulation to the TEST fixture: the red banner "Dữ liệu quy định thử nghiệm" shows on every page.
6. Stop the database and open a missing URL: the error page shows the request ID and no footer lookup.
7. Take screenshots for the PR (login, activity list, confirmation screen, error page).
