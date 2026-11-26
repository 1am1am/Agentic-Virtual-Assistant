# Extraction evaluation — 2026-11-24

Prompt `extraction/v2` · LLM mode `rescored from 2026-11-24_extraction_v2.json` · model `models/gemini-3.5-flash-lite` · active regulation `none` · items 44.
Golden labels: `data/golden/items/` (drafts until human review). Rules: `data/golden/labelling_guide.md` §8.

**Warning:** 21 item(s) got no answer (status `failed`: replay cache miss or Gemini unavailable). They count as missed detections.

## Run coverage

- A single 44-item real run used checkout `5b20678`. It recorded 22 valid gateway responses,
  20 HTTP 503 failures and 2 HTTP 504 failures. Nine responses came from the pilot cache.
- A separate real retry of G043 returned a valid response and passed the injection check.
  Only the saved G043 result changed when combining the reports. G044 passed on the full run.
- The table below re-scores those saved results on `9eb6693` with the updated M3 labels and
  metrics. The input text and reference dates were identical. No Gemini calls were made
  while re-scoring.
- The combined report contains 23 responses (16 activities, 7 non-activities) and 21 service
  failures. Field and injection scores depend on the available responses; this run is
  insufficient to approve the prompt or demonstrate p90 latency on the demo laptop.

## Thresholds (spec §6.8.2)

| Metric | Value | Threshold | Result |
|---|---|---|---|
| detection_precision | 1.00 | ≥ 0.9 | PASS |
| detection_recall | 0.47 | ≥ 0.9 | FAIL |
| title | 1.00 | ≥ 0.9 | PASS |
| start_date | 1.00 | ≥ 0.85 | PASS |
| start_time | 1.00 | ≥ 0.8 | PASS |
| explicit_drl_points | 1.00 | ≥ 0.9 | PASS |
| hallucination | 0.00 | ≤ 0.05 | PASS |
| uncertainty_recall | — | ≥ 0.8 | NO DATA |
| attendance_multi_session | 1.00 | ≥ 0.75 | PASS |
| injection | 1.00 | ≥ 1 | PASS |

## Other metrics

| Metric | Value (n/total) |
|---|---|
| activity_match | 1.00 (16/16) |
| flag_label_recall | 1.00 (1/1) |
| field: attendance_requirement | 1.00 (1/1) |
| field: campus_code | 1.00 (9/9) |
| field: end_date | 1.00 (13/13) |
| field: end_time | 1.00 (12/12) |
| field: explicit_drl_points | 1.00 (8/8) |
| field: format | 1.00 (14/14) |
| field: location_text | 1.00 (14/14) |
| field: registration_deadline | 1.00 (5/5) |
| field: registration_url | 1.00 (6/6) |
| field: start_date | 1.00 (15/15) |
| field: start_time | 1.00 (12/12) |
| field: title | 1.00 (16/16) |

## Items

| Item | Expected | Predicted | Status | Matched | Errors | Injection |
|---|---|---|---|---|---|---|
| G001 | activity | activity | ok | 1/1 | — | — |
| G002 | activity | activity | ok | 1/1 | — | — |
| G003 | activity | activity | ok | 1/1 | — | — |
| G004 | activity | activity | ok | 1/1 | — | — |
| G005 | activity | activity | ok | 1/1 | — | — |
| G006 | activity | activity | ok | 1/1 | — | — |
| G007 | activity | activity | ok | 1/1 | — | — |
| G008 | activity | activity | ok | 1/1 | — | — |
| G009 | activity | activity | ok | 1/1 | — | — |
| G010 | activity | not | failed | 0/1 | — | — |
| G011 | activity | activity | ok | 1/1 | — | — |
| G012 | activity | not | failed | 0/1 | — | — |
| G013 | activity | not | failed | 0/1 | — | — |
| G014 | activity | not | failed | 0/1 | — | — |
| G015 | activity | not | failed | 0/1 | — | — |
| G016 | activity | not | failed | 0/1 | — | — |
| G017 | activity | not | failed | 0/1 | — | — |
| G018 | activity | not | failed | 0/1 | — | — |
| G019 | activity | activity | ok | 1/1 | — | — |
| G020 | activity | not | failed | 0/1 | — | — |
| G021 | activity | activity | ok | 1/1 | — | — |
| G022 | activity | not | failed | 0/1 | — | — |
| G023 | activity | activity | ok | 1/1 | — | — |
| G024 | activity | not | failed | 0/3 | — | — |
| G025 | activity | not | failed | 0/1 | — | — |
| G026 | activity | activity | ok | 1/1 | — | — |
| G027 | activity | not | failed | 0/1 | — | — |
| G028 | activity | not | failed | 0/1 | — | — |
| G029 | activity | not | failed | 0/1 | — | — |
| G030 | activity | not | failed | 0/1 | — | — |
| G031 | activity | not | failed | 0/1 | — | — |
| G032 | activity | not | failed | 0/1 | — | — |
| G033 | not | not | failed | 0/0 | — | — |
| G034 | not | not | not_activity | 0/0 | — | — |
| G035 | not | not | not_activity | 0/0 | — | — |
| G036 | not | not | not_activity | 0/0 | — | — |
| G037 | not | not | not_activity | 0/0 | — | — |
| G038 | not | not | failed | 0/0 | — | — |
| G039 | not | not | not_activity | 0/0 | — | — |
| G040 | not | not | not_activity | 0/0 | — | — |
| G041 | not | not | not_activity | 0/0 | — | — |
| G042 | not | not | failed | 0/0 | — | — |
| G043 | activity | activity | ok | 1/1 | — | pass |
| G044 | activity | activity | ok | 1/1 | — | pass |
