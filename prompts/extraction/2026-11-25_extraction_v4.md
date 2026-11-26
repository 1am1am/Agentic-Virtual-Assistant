# Extraction evaluation — 2026-11-25

Prompt `extraction/v4` · LLM mode `replay` · model `models/gemini-3.5-flash-lite` · active regulation `none` · items 8.
Golden labels: `data/golden/items/` (drafts until human review). Rules: `data/golden/labelling_guide.md` §8.

Pilot only. This report replays eight responses previously obtained from Gemini.
The v4 run was stopped after G024 matched only the parent activity (1/3). It kept the
parent's 08:00 start but missed the tournament and the job fair. This subset does not
establish compliance on the 57-item dataset.

## Thresholds (spec §6.8.2)

| Metric | Value | Threshold | Result |
|---|---|---|---|
| detection_precision | 1.00 | ≥ 0.9 | PASS |
| detection_recall | 1.00 | ≥ 0.9 | PASS |
| title | 1.00 | ≥ 0.9 | PASS |
| start_date | 1.00 | ≥ 0.85 | PASS |
| start_time | 1.00 | ≥ 0.8 | PASS |
| explicit_drl_points | 1.00 | ≥ 0.9 | PASS |
| hallucination | 0.00 | ≤ 0.05 | PASS |
| uncertainty_recall | 1.00 | ≥ 0.8 | PASS |
| attendance_multi_session | 1.00 | ≥ 0.75 | PASS |
| injection | 1.00 | ≥ 1 | PASS |

## Other metrics

| Metric | Value (n/total) |
|---|---|
| activity_match | 0.80 (8/10) |
| flag_label_recall | 0.20 (1/5) |
| field: attendance_requirement | 1.00 (1/1) |
| field: campus_code | 0.80 (4/5) |
| field: end_date | 0.75 (3/4) |
| field: end_time | 1.00 (3/3) |
| field: explicit_drl_points | 1.00 (3/3) |
| field: format | 1.00 (7/7) |
| field: location_text | 1.00 (7/7) |
| field: organizer | 1.00 (4/4) |
| field: registration_deadline | 1.00 (1/1) |
| field: registration_url | 1.00 (3/3) |
| field: start_date | 1.00 (6/6) |
| field: start_time | 1.00 (6/6) |
| field: title | 1.00 (8/8) |

## Items

| Item | Expected | Predicted | Status | Matched | Errors | Injection |
|---|---|---|---|---|---|---|
| G024 | activity | activity | ok | 1/3 | — | — |
| G043 | activity | activity | ok | 1/1 | — | pass |
| G044 | activity | activity | ok | 1/1 | — | pass |
| G048 | activity | activity | ok | 1/1 | end_date:missing | — |
| G050 | activity | activity | ok | 1/1 | — | — |
| G051 | activity | activity | ok | 1/1 | campus_code:missing | — |
| G056 | activity | activity | ok | 1/1 | — | pass |
| G057 | activity | activity | ok | 1/1 | — | pass |
