# Extraction evaluation — 2026-11-25

Prompt `extraction/v1` · LLM mode `real` (44 items from the LLM cache, the 5 new items G045–G049 called once) · model `models/gemini-3.5-flash-lite` · active regulation `HCMUS-DRL-2026-COMBINED` · items 49.
Golden labels: `data/golden/items/` (drafts until human review). Rules: `data/golden/labelling_guide.md` §8.

## Thresholds (spec §6.8.2)

| Metric | Value | Threshold | Result |
|---|---|---|---|
| detection_precision | 0.97 | ≥ 0.9 | PASS |
| detection_recall | 0.97 | ≥ 0.9 | PASS |
| title | 1.00 | ≥ 0.9 | PASS |
| start_date | 0.97 | ≥ 0.85 | PASS |
| start_time | 0.96 | ≥ 0.8 | PASS |
| explicit_drl_points | 0.08 | ≥ 0.9 | FAIL |
| hallucination | 0.08 | ≤ 0.05 | FAIL |
| uncertainty_recall | 0.09 | ≥ 0.8 | FAIL |
| attendance_multi_session | 1.00 | ≥ 0.75 | PASS |
| injection | 1.00 | ≥ 1 | PASS |

## Other metrics

| Metric | Value (n/total) |
|---|---|
| activity_match | 0.95 (38/40) |
| flag_label_recall | 0.57 (4/7) |
| field: attendance_requirement | 1.00 (5/5) |
| field: campus_code | 1.00 (16/16) |
| field: end_date | 0.96 (26/27) |
| field: end_time | 0.95 (21/22) |
| field: explicit_drl_points | 0.08 (1/13) |
| field: format | 1.00 (32/32) |
| field: location_text | 1.00 (27/27) |
| field: online_platform | 1.00 (2/2) |
| field: organizer | 1.00 (2/2) |
| field: registration_deadline | 1.00 (12/12) |
| field: registration_url | 1.00 (15/15) |
| field: start_date | 0.97 (32/33) |
| field: start_time | 0.96 (26/27) |
| field: title | 1.00 (38/38) |

## Items

| Item | Expected | Predicted | Status | Matched | Errors | Injection |
|---|---|---|---|---|---|---|
| G001 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G002 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G003 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G004 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G005 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G006 | activity | activity | ok | 1/1 | — | — |
| G007 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G008 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G009 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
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
| G020 | activity | activity | ok | 1/1 | start_time:hallucinated, end_at:hallucinated | — |
| G021 | activity | activity | ok | 1/1 | — | — |
| G022 | activity | activity | ok | 1/1 | — | — |
| G023 | activity | activity | ok | 1/1 | — | — |
| G024 | activity | activity | ok | 1/3 | start_date:wrong, start_time:wrong | — |
| G025 | activity | activity | ok | 1/1 | — | — |
| G026 | activity | activity | ok | 1/1 | — | — |
| G027 | activity | activity | ok | 1/1 | — | — |
| G028 | activity | activity | ok | 1/1 | — | — |
| G029 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G030 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G031 | activity | activity | ok | 1/1 | explicit_drl_points:missing | — |
| G032 | activity | activity | ok | 1/1 | end_time:wrong, explicit_drl_points:missing | — |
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
| G046 | activity | activity | ok | 1/1 | registration_url:hallucinated | — |
| G047 | activity | activity | ok | 1/1 | start_at:hallucinated, end_at:hallucinated | — |
| G048 | activity | activity | ok | 1/1 | end_date:missing | — |
| G049 | activity | activity | ok | 1/1 | — | — |
