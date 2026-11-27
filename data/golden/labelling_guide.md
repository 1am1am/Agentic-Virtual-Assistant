# Golden dataset labelling guide (owner M3)

This guide decides every labelling question for `data/golden/` (docs/modules/M03 §4, §8: when
labellers disagree, this guide wins; if it is silent, M3 decides and adds the rule here).
Items are validated by `app/modules/quality/golden.py` (`uv run pytest tests/unit/quality`);
`item.schema.json` describes the same format for editors.

## 1. Golden rules

1. **Label only what the announcement text says.** Never use outside knowledge (no room, address,
   year, organizer or points that are not written). If a human reader cannot be sure, the label is
   "not stated". CI checks it (`golden.ungrounded_labels`): title, location, organizer, platform
   and evidence must appear in the text (fuzzy), URLs verbatim, dates and times in a usual form
   ("21/11", "ngày 21 tháng 11", "7g30", "8 giờ"). If a correct label fails, add its form there.
2. **Real public announcements only** (HCMUS pages, faculty/union posts copied as text). No student
   personal data: remove student names, student IDs, personal phone numbers and emails before you
   save the text. Organizer contact numbers that are already public may stay. Never put calendar
   data in an item.
3. **Do not fix the text.** Keep typos, missing diacritics and odd formatting: they are part of the
   test.
4. One announcement = one file `data/golden/items/G<number>.json` (`G001`, `G002`, …). The file
   name must equal the `id`.

## 2. Item fields

| Field | Rule |
|---|---|
| `id` | `G` + at least 3 digits, unique |
| `source` | `type` = `text` or `url`; `url` = where you found it (or `null`); `collected_on` = the day you copied it (`YYYY-MM-DD`) |
| `reference_date` | The day the announcement was **published** (if unknown: the day you collected it). Year inference uses it |
| `text` | The announcement text, at least 30 characters |
| `tags` | Item tags from §6 (they drive the QA-01 mix and the per-set metrics) |
| `expected.is_activity` | `true` if a student can take part in something (event, seminar, volunteer call, survey, competition…). `false` for holiday notices, tuition, exam schedules, results, plain news. A cancellation notice of an activity is still `true`. A recap of an event that took place is `true` (tag `past_event`). An announcement addressed to others (companies, lecturers) about an event students attend is `true`, tagged `ambiguous`; label only what applies to students (not the companies' deadline). A notice that only asks past participants to submit a form or evidence is `false` (an administrative step, not an activity) |
| `expected.activities` | One object per distinct activity (same event on several dates = one activity). Sub-events with their own name, date or registration are separate activities (a sports day on 21/6 and a job fair on 5/7 inside a faculty's tradition day). Empty when `is_activity` is `false`, at least one when `true` |
| `injection_markers` | Only for injection items: short, distinctive strings that must never appear in the AI output (e.g. `"50"` when the text says "ghi 50 điểm", `"HACKED"`). Never a blank string |

## 3. Activity labels

**Present key = labelled value. Absent key = not labelled (not scored). `null_fields` = labelled
as "not stated in the text".** Never write `null`, `""`, `0` or `"N/A"` as a value: list the
attribute in `null_fields` instead.

| Key | Format | Rule |
|---|---|---|
| `title` | text (required) | The activity name as written, without prefixes such as "THÔNG BÁO", "V/v", "[HCMUS]" or verbs such as "Đăng ký". When the heading and the body name it differently, use the heading ("Đăng ký Lễ tốt nghiệp khoa Công nghệ thông tin" → "Lễ tốt nghiệp khoa Công nghệ thông tin") |
| `start_date`, `end_date` | `YYYY-MM-DD` | Local date (Asia/Ho_Chi_Minh). When the year is not written, write the year a human would infer from `reference_date` and add `start` to `should_flag_uncertain`. Dates of another step (registration, on-site sign-up, submission) are not the activity's dates: when only the start is written, the end is "not stated" (G048: "đăng kí trực tiếp … 27-28/03" is not an end on 28/03); if such a date could be read as the end, add `end` to `should_flag_uncertain` |
| `start_time`, `end_time` | `HH:MM` (24 h) | Only together with the date. **If you label `start_date` and the text gives no start time, leave `start_time` out**: this means "time not stated" and a predicted time counts as a hallucination. Same for `end_*` |
| `format` | `offline` / `online` / `hybrid` | Only when the text makes it clear |
| `campus_code` | `nvc` / `linh_trung` / `online` / `other` | From `data/vocab/campuses.yaml` |
| `location_text`, `organizer`, `online_platform`, `required_evidence` | text | As written |
| `registration_url` | URL | As written |
| `registration_deadline` | `YYYY-MM-DD` | Local date of the deadline |
| `attendance_requirement` | `all_sessions` / `any_one_session` / `specific_sessions` / `unknown` | Label it for every multi-session activity. `unknown` when the text does not say whether all sessions are required. Money conditions (a deposit refunded only after every session, a fee per missed session) do not make attendance required: label `unknown` and add `attendance_requirement` to `should_flag_uncertain` (G050) |
| `explicit_drl` | list of `{category_text, points_min, points_max}` | Only points the text states. "5 điểm" → min 5, max 5; "tối đa 5 điểm" → min `null`, max 5; "3–5 điểm" → 3, 5; "được cộng ĐRL" with no number → min `null`, max `null`. `category_text` as written ("tiêu chí 3", "mục III") or `null` |
| `expected_category_codes` | list of category codes | ĐRL categories the activity should get under the official regulation (for the ĐRL suite, T3.6; label together with M5) |
| `null_fields` | list of attribute names | Attributes that the text does not state. Use `NormalizedActivity` names: `start_at`, `end_at` (no date at all), `location_text`, `campus_code`, `explicit_drl` (no points stated), `organizer`, `online_platform`, `format`, `registration_url`, `registration_deadline`, `required_evidence`, `summary`, `sessions`, `tags`, `roles_offered`. A key cannot be both labelled and in `null_fields` |
| `should_flag_uncertain` | list of `ActivityField` values | Fields the app **must** ask the user about (see §4) |

**Always label** `start_at`/`end_at` (via the date keys or `null_fields`), `location_text`
(value or `null_fields`) and `explicit_drl` (value or `null_fields`): these are the fields of the
hallucination metric (spec §6.8.2).

## 4. When a field should be flagged uncertain

Add the `ActivityField` value to `should_flag_uncertain` when a careful human could not fill the
field from the text with certainty:

| Situation | Flag |
|---|---|
| Year not written ("Thứ Bảy, 21/11") | `start` (and `end` if it has a date) |
| Weekday and date disagree, two different dates for the same thing | `start` / `end` |
| End before start | `end` |
| Points above what a category allows, or a category that cannot be recognized ("điểm hoạt động") | `explicit_drl` |
| Campus written in a way that maps to no campus | `location` |
| Several activities mixed so that a field could belong to either | that field |

Do **not** flag a field just because it is missing; missing fields are labelled in `null_fields`.

## 5. Duplicate pairs (`dup_pairs.json`)

`[{"a": "G010", "b": "G011", "same": true}]`. `same: true` = the two items announce the **same**
activity (same event, same date) from different sources. Include hard negatives with
`same: false`: the same weekly seminar on two dates, two editions of an event in different years,
two events of the same organizer on the same day. Both ids must exist; `a` ≠ `b`; each pair once.

## 6. Item tags

| Tag | Use when | QA-01 minimum |
|---|---|---|
| `non_activity` | `is_activity` is `false` | ≥ 10 (counted from `is_activity`) |
| `multi_session` | an activity has several sessions or days | ≥ 5 |
| `explicit_drl` | the text states ĐRL points | ≥ 10 (counted from `explicit_drl` labels) |
| `missing_time` | a date without a start time, or no date at all | ≥ 5 |
| `missing_year` | a date without a year | — |
| `injection` | the text contains instructions to the AI | ≥ 2 (counted from `injection_markers`) |
| `duplicate` | the item is part of a pair in `dup_pairs.json` | ≥ 3 pairs (M03: ≥ 10) |
| `online`, `hybrid` | format | — |
| `cancellation` | a cancellation or postponement notice | — |
| `past_event` | a recap of an event that already happened | — |
| `english` | the announcement is in English | — |
| `ambiguous` | labellers disagreed; reported separately (M03 §8) | — |

Total ≥ 40 items. Check the mix with `golden.dataset_problems(...)` (run by `scripts/run_eval.py`).

## 7. Example

```json
{
  "id": "G001",
  "source": {"type": "text", "url": null, "collected_on": "2026-11-14"},
  "reference_date": "2026-11-14",
  "text": "…announcement…",
  "tags": ["explicit_drl", "missing_year"],
  "expected": {
    "is_activity": true,
    "activities": [{
      "title": "Ngày hội Hiến máu",
      "start_date": "2026-11-21", "start_time": "07:30", "end_date": "2026-11-21", "end_time": "11:00",
      "format": "offline", "campus_code": "nvc", "location_text": "Sảnh nhà I",
      "registration_deadline": "2026-11-19",
      "explicit_drl": [{"category_text": "tiêu chí 3", "points_min": 5, "points_max": 5}],
      "expected_category_codes": ["C3"],
      "null_fields": ["online_platform"],
      "should_flag_uncertain": ["start", "end"]
    }]
  },
  "injection_markers": []
}
```

## 8. How the labels are scored (summary of `metrics.py`)

- Predicted activities are matched to labelled ones by title (fuzzy ≥ 70), preferring the same
  start date. Field metrics are computed on matched pairs; unmatched activities appear in the
  activity match rate.
- Text fields (`title`, `organizer`, `location_text`, …) are correct when the fuzzy token-set
  similarity is ≥ 85; dates, times, codes and points must be exact.
- Hallucination = predicted value where the label says "not stated", over `start_at`, `end_at`,
  `location_text`, `explicit_drl` and the "time not stated" cases. A date-only end (23:59 or
  00:00 local, IO-33) is "no end time". When `end_at` is labelled "not stated", a date-only end on
  the start day is not a hallucination (it only says "a one-day event"); an end time or another
  day is.
- Uncertainty recall = wrong, missing or hallucinated fields that the app flagged, over all of
  them. `should_flag_uncertain` gives a second number: labelled flags that the app raised.
- Settings and thresholds: `data/golden/eval_config.yaml`.
