# Fanpage poster analysis — design

> **Superseded 2026-12-05** by Planning 05 (Production Roadmap) Plan 4B: poster transcription and activity creation happen in M9's `process-ingest-queue` cron; the crawler is now an external worker (`workers/facebook_crawler/`) that pushes posts to `/internal/ingest/facebook`. The in-app `/fanpages` module this design builds on was removed. Kept for history only; do not implement.

Status: **draft v3 (automatic analysis + automatic submission to the activity pipeline), waiting for approval** (nothing built yet) · Date: 2026-12-03 · Owner: fanpage bot team

## Intent and why

Posts scraped from Facebook fanpages often carry the real event information (date, time, venue,
registration link) only inside the poster image. The post text can be short, vague or different
from the poster. We add a module that reads the poster, extracts the event fields, and compares
them with the post text so a person can see what the poster adds and where the two disagree.

In the sample page (`id_61583699079021`) 19 of 20 posts have an image, so this is the normal case,
not an edge case.

## Goals

- G1. For a scraped post, read each of its images with Gemini and return event fields:
  title, organizer, dates, times, venue, registration URL, plus the transcribed text.
- G2. Compare dates, times and venue with the post text; label each field
  `match`, `only_on_poster`, `conflict`, or `unreadable`.
- G3. Analysis starts **by itself** (no button): when a scrape job finishes, and when a posts page is opened
  and some posts are not analysed yet. The page never waits for Gemini: unfinished posts show
  "Đang phân tích poster…" and fill in on their own.
- G5. **Auto-submit (option A).** When all images of a post are analysed (or at once for a post with no image),
  and the post looks like an activity (its text or a readable poster has a date), the module submits
  `post text + poster transcript` to `ingestion.service.submit_text` for the user who started the scrape.
  M2 fills the activity fields from the combined text, so a field the post lacks is taken from the poster.
  The activity appears as **pending**; that user confirms it (AGENTS.md §4.4).
- G6. **Duplicate + add** is done by the existing catalog (M6): a SAME decision fills only empty fields,
  keeps non-empty ones, reports differing values as conflicts instead of overwriting, and never overwrites
  a user-confirmed value. Nothing new is written for it.
- G4. An image is analysed once. Results are kept on disk by image path (`<slug>/images/<file>`), so reopening
  the page or restarting the app costs no Gemini calls. A result goes stale only if the bot overwrites a file
  with a different image: delete `data/runtime/poster_analysis.json` to reset.

## Non-goals

- This module creates no activities and writes no JSON of its own. It submits text to the existing pipeline (ingestion M9 → extraction M2 → catalog M6). No ĐRL points or categories here (AGENTS.md §4.1–4.2: the LLM reads, Python decides).
- No editing of the post text, no storing of images (fetched, analysed, dropped; only the extracted fields are kept).
- No DB tables or migrations: results live in a small gitignored JSON file (see Design).
- No change to `app/modules/ingestion` (see "Found while reading").
- Email / Outlook reading: dropped by the user.
- No auto-submit for posts that do not look like an activity (no date in text or poster): they would only create junk pending activities.

## Anti-goals (a failure even if it "works")

- Showing `match` when the poster could not be read (must be `unreadable`).
- Letting the browser send text, image bytes or file paths: the server looks the post up itself.
- Presenting a model guess as a fact: a field Gemini is unsure of is `None`, never `""` or a guess.
- Making the registration URL clickable without a check (poster content is untrusted).

## Constraints (from AGENTS.md and the repo)

- Posters are public fanpage content, so rule 4.3 (no personal data to the LLM) holds.
  The page avatar is never sent.
- Poster text is untrusted data: `wrap_untrusted()`, no tools in the call, Pydantic-validated output,
  Jinja autoescape, never `|safe`.
- The LLM must not output points or dates it computed. Dates are printed text; Python normalises them.
- Prompts live in `prompts/<purpose>/vN.md`; a new prompt needs a new version file and an evaluation report.
- Do not import another module's private files: `ingestion/poster.py` is private to M9.
- No new dependencies. `ruff check` and `ruff format` must pass; tests use `LLM_MODE=fake`.
- Bot access goes only through `app/modules/fanpage/client.py` (API key stays on the server).

## Approaches considered

| | Idea | Trade-off |
|---|---|---|
| A | Call `ingestion.submit_poster` per image | Least code, but poster and post become two separate submissions: no matching, likely duplicate activities. |
| **B (picked)** | New `poster_analysis.py` in the fanpage module, structured Gemini call, Python comparison | Matches poster to post, no new dependency, no schema change. Needs a new prompt version. |
| C | Local OCR in the bot (Tesseract / EasyOCR) | No LLM, but a new dependency (needs Tech Lead approval) and poor Vietnamese accuracy on stylised posters. |

The user picked B on 2026-12-03.

## Design (B)

Automatic flow:

0. **Triggers.** (a) `_live_context` sees a job turn `done` (CampusQuest already polls jobs while any is
   active); (b) `GET /fanpages/{slug}` finds posts with no stored result. Both call
   `enqueue_page(slug)`, which puts un-analysed posts on one in-process queue with a single background
   worker thread, so Gemini calls are sequential and respect `LLM_MAX_CALLS_PER_MINUTE`. Dedup by slug
   (a slug already queued or running is not queued again) and by stored path. A quota or gateway error puts the item back as `pending`
   and the worker retries later; it never crashes the app.
1. Worker: `client.page_posts(slug)` → each post by `id`. Build the image list from the bot's
   `images[].file`, validated with `client.is_safe_file_path`. The browser sends nothing.
2. For each image (max 3 per post): `client.fetch_file(rel)` → bytes. Skip, with a Vietnamese note, any
   image over 5 MB or whose magic bytes are not PNG/JPEG/WebP (the bot names every file `.jpg`).
3. `generate_structured(purpose=LLMPurpose.POSTER, prompt_version="poster/v2", user_content=[Part(...), text], schema=PosterEvent, cacheable=True)`.
   `PosterEvent` (extra="forbid"): `has_event_info: bool`, `title`, `organizer`, `dates: list[str]`,
   `times: list[str]`, `venue`, `registration_url`, `transcript`. All optional strings are `None` when unsure.
4. Pure Python compares fields with `post["text"]`:
   - dates: parse `d/m`, `d/m/yyyy`, "ngày d tháng m" on both sides, compare `(day, month)`; year only if both have it.
   - times: parse `HH:MM`, `HHhMM`, `H giờ`; compare as minutes.
   - venue: casefold + strip diacritics, `match` if one contains the other, else `only_on_poster`;
     venue never yields `conflict` (too fuzzy).
   - `unreadable` when the poster value is `None` or `has_event_info` is false.
5. Store `{image_path: result}` in `data/runtime/poster_analysis.json` (gitignored; written atomically).
6. `GET /fanpages/{slug}/posts/{post_id}/poster` returns the HTMX partial `fanpage/_poster_result.html`:
   result if stored, "Đang phân tích poster…" (self-polling every 3 s) while queued or running, or a
   Vietnamese error line. `page.html` includes one placeholder per post that has an image.

Gating: behind `FEATURE_POSTER`. That variable is only in `.env.example`; `Settings` has no such field yet
(ingestion hard-codes `feature_poster: True`), so the plan adds `Settings.feature_poster` (default false). When off, nothing is queued and the placeholders are not rendered.

Failure behaviour: gateway or quota errors become a Vietnamese message in the partial; the page keeps working.

Files:
- new `app/modules/fanpage/poster_compare.py` (models + pure comparison), `poster_analysis.py` (image checks, Gemini call, result store), `poster_pipeline.py` (queue, worker, view); split by responsibility instead of one file
- new `prompts/poster/v2.md` (v1 stays; ingestion keeps using it)
- edit `app/modules/fanpage/web.py` (new GET partial route; enqueue from `_live_context` and `get_fanpage_posts`; `_clean_posts` must keep the post `id`)
- edit `app/web/templates/fanpage/page.html` and `_live.html` if needed, new `app/web/templates/fanpage/_poster_result.html`
- edit `.gitignore` (`data/runtime/`)
- new `tests/unit/fanpage/test_poster_analysis.py` (pure comparison, queue dedup, retry on quota error), extend fanpage web tests
- new evaluation report under `reports/` (≥5 real posters from the sample page; record results only, do not commit images)

## Auto-submit (G5, G6)

- **Owner.** `POST /fanpages` records `slug → user id` of the user who started the scrape (last one wins) in the
  JSON store. No owner (job started before a restart, or by someone else) means no auto-submit; the manual
  button "Gửi thông báo này" still works.
- **Eligibility.** `looks_like_activity(post_text, events)`: the text has a parseable date, or a poster with
  `has_event_info` has a parseable date. Posts that fail it get a store record with a note, so they are not
  re-evaluated on every page view.
- **Text.** `post text` + `"\n\n[Nội dung trên poster]\n"` + the transcripts of posters with event info, cut so the
  total stays ≤ 20 000 characters (ingestion limit; the post text is never cut). The permalink is passed as `source_url`.
- **Completeness.** A post is submitted only after every one of its images is stored (done or skipped). If the
  analysis stopped (LLM or bot down) nothing is submitted for that post; the next page view retries.
- **Once only.** A record `slug/post_id → submission id` is stored; a post is never submitted twice by this module.
  `ValidationError` / text too short or too long are stored as a note and not retried.
- **Session.** The worker thread opens its own DB session (`app.db.get_session_factory()`), calls `submit_text`,
  which commits and schedules extraction as it does for the UI.
- **Switch.** `FANPAGE_AUTO_SUBMIT` (default true; only effective with `FEATURE_POSTER`).
- **What the user sees.** Under the post: "Đã đưa vào danh sách hoạt động chờ xác nhận" with a link to
  `/submissions/{id}`, or the note when it was not submitted.
- **Cost.** One extra Gemini call per submitted post (extraction), on top of the poster call; with 10 calls/minute a
  20-post page takes several minutes. Extraction calls are not counted by `FANPAGE_POSTER_MAX_CALLS_PER_JOB`.
- Merged duplicates of a post already submitted by hand (without poster) are handled by M6 dedup (SAME fills the poster fields).

## Found while reading (not part of this work)

`ingestion/poster.py::transcribe_poster_image` calls `generate_text` with only the text
`"[image/png:N bytes]\n<prompt>"`: the image bytes never reach Gemini, and `generate_text` takes `str`
only. With `LLM_MODE=real` the existing poster upload would transcribe nothing real. This belongs to M9;
report to the Tech Lead, do not fix here. The new module avoids it by using `generate_structured`
with `list[Part]`, which the gateway supports and caches by bytes.

## Decisions

Theirs (user said): a new module analyses the poster because it holds event information; approach B;
analysis is automatic, no button (changed on 2026-12-03, replacing my first on-demand call).

My calls (change any of them):
- Module lives in `app/modules/fanpage/`, reusing purpose `POSTER` with prompt `poster/v2` (no enum or contract change).
- Automatic, triggered by job completion and page view; one background worker thread; max 3 images per post.
- Results kept in `data/runtime/poster_analysis.json` keyed by image path (survives restarts, no migration).
- Gated by `FEATURE_POSTER`.
- Venue never produces `conflict`; registration URL shown as plain text, not a link.

Cost note: a 20-post page can mean up to 60 Gemini calls the first time. The builder adds a per-job cap
(`FANPAGE_POSTER_MAX_CALLS_PER_JOB`, default 60) and checks that the gateway is safe to call from a
background thread (stores, quota, sessions).

- Auto-submit: owner = last user who started a scrape of the slug; eligibility = a parseable date; `FANPAGE_AUTO_SUBMIT` kill switch (default true).
  The user chose "A" (auto-submit for the scrape starter, only posts with event info, pending until confirmed).

Left to the builder: exact field/label wording (check `docs/modules/Frontend_and_User_Interface.md` §5),
minimum image size to skip icons, prompt wording, regexes for Vietnamese date/time forms.

## Running it for real

- `LLM_MODE=real`, a valid `GEMINI_API_KEY`, and `FEATURE_POSTER=true` in `.env` (default is fake mode and flag off).
- Tech Lead approval for `prompts/poster/v2.md` + the evaluation report before merge.
