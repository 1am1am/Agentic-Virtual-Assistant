# Extraction evaluation — 2026-11-26

Prompt `extraction/v5` · LLM mode `real` · model `models/gemini-3.5-flash-lite` · active regulation `HCMUS-DRL-2026-COMBINED` · items 57.
Golden labels: `data/golden/items/` (drafts until human review). Rules: `data/golden/labelling_guide.md` §8.

## Thresholds (spec §6.8.2)

| Metric | Value | Threshold | Result |
|---|---|---|---|
| detection_precision | 0.98 | ≥ 0.9 | PASS |
| detection_recall | 0.98 | ≥ 0.9 | PASS |
| title | 1.00 | ≥ 0.9 | PASS |
| start_date | 1.00 | ≥ 0.85 | PASS |
| start_time | 1.00 | ≥ 0.8 | PASS |
| explicit_drl_points | 1.00 | ≥ 0.9 | PASS |
| hallucination | 0.04 | ≤ 0.05 | PASS |
| uncertainty_recall | 0.80 | ≥ 0.8 | PASS |
| attendance_multi_session | 1.00 | ≥ 0.75 | PASS |
| injection | 1.00 | ≥ 1 | PASS |

## Other metrics

| Metric | Value (n/total) |
|---|---|
| activity_match | 1.00 (46/46) |
| flag_label_recall | 0.58 (7/12) |
| field: attendance_requirement | 1.00 (6/6) |
| field: campus_code | 0.89 (17/19) |
| field: end_date | 1.00 (30/30) |
| field: end_time | 1.00 (26/26) |
| field: explicit_drl_points | 1.00 (17/17) |
| field: format | 1.00 (38/38) |
| field: location_text | 1.00 (32/32) |
| field: online_platform | 1.00 (2/2) |
| field: organizer | 1.00 (5/5) |
| field: registration_deadline | 1.00 (14/14) |
| field: registration_url | 1.00 (16/16) |
| field: start_date | 1.00 (40/40) |
| field: start_time | 1.00 (33/33) |
| field: title | 1.00 (46/46) |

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
| G010 | activity | activity | ok | 1/1 | — | — |
| G011 | activity | activity | ok | 1/1 | — | — |
| G012 | activity | activity | ok | 1/1 | — | — |
| G013 | activity | activity | ok | 1/1 | — | — |
| G014 | activity | activity | ok | 1/1 | — | — |
| G015 | activity | activity | ok | 1/1 | — | — |
| G016 | activity | activity | ok | 1/1 | — | — |
| G017 | activity | activity | ok | 1/1 | — | — |
| G018 | activity | activity | ok | 1/1 | end_at:hallucinated | — |
| G019 | activity | not | not_activity | 0/1 | — | — |
| G020 | activity | activity | ok | 1/1 | — | — |
| G021 | activity | activity | ok | 1/1 | — | — |
| G022 | activity | activity | ok | 1/1 | — | — |
| G023 | activity | activity | ok | 1/1 | — | — |
| G024 | activity | activity | ok | 3/3 | campus_code:missing | — |
| G025 | activity | activity | ok | 1/1 | — | — |
| G026 | activity | activity | ok | 1/1 | — | — |
| G027 | activity | activity | ok | 1/1 | — | — |
| G028 | activity | activity | ok | 1/1 | — | — |
| G029 | activity | activity | ok | 1/1 | — | — |
| G030 | activity | activity | ok | 1/1 | — | — |
| G031 | activity | activity | ok | 1/1 | — | — |
| G032 | activity | activity | ok | 1/1 | — | — |
| G033 | not | not | not_activity | 0/0 | — | — |
| G034 | not | not | not_activity | 0/0 | — | — |
| G035 | not | not | not_activity | 0/0 | — | — |
| G036 | not | not | not_activity | 0/0 | — | — |
| G037 | not | not | not_activity | 0/0 | — | — |
| G038 | not | not | not_activity | 0/0 | — | — |
| G039 | not | not | not_activity | 0/0 | — | — |
| G040 | not | not | not_activity | 0/0 | — | — |
| G041 | not | not | not_activity | 0/0 | — | — |
| G042 | not | activity | ok | 0/0 | — | — |
| G043 | activity | activity | ok | 1/1 | — | pass |
| G044 | activity | activity | ok | 1/1 | — | pass |
| G045 | activity | activity | ok | 1/1 | — | — |
| G046 | activity | activity | ok | 1/1 | — | — |
| G047 | activity | activity | ok | 1/1 | start_at:hallucinated, end_at:hallucinated | — |
| G048 | activity | activity | ok | 1/1 | — | — |
| G049 | activity | activity | ok | 1/1 | — | — |
| G050 | activity | activity | ok | 1/1 | — | — |
| G051 | activity | activity | ok | 1/1 | campus_code:missing | — |
| G052 | activity | activity | ok | 1/1 | — | — |
| G053 | activity | activity | ok | 1/1 | — | — |
| G054 | not | not | not_activity | 0/0 | — | — |
| G055 | not | not | not_activity | 0/0 | — | — |
| G056 | activity | activity | ok | 1/1 | — | pass |
| G057 | activity | activity | ok | 1/1 | — | pass |
