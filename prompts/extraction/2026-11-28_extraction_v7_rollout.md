# Extraction v7 rollout verification

The 28 November replay on integration base `5809895` used Gemini Flash-Lite responses
already in PostgreSQL. The v7 run used the same masked public announcement inputs as the
[26 November evaluation](2026-11-26_extraction_v7.md). Both v5 and v7 returned results for
all 57 golden items with no active regulation. The published v7 prompt text is unchanged.

| Metric | v5 | v7 | Threshold |
|---|---:|---:|---:|
| Detection precision | 1.00 | 1.00 | ≥ 0.90 |
| Detection recall | 0.98 | 1.00 | ≥ 0.90 |
| Title | 0.98 | 1.00 | ≥ 0.90 |
| Start date | 0.97 | 1.00 | ≥ 0.85 |
| Start time | 0.97 | 1.00 | ≥ 0.80 |
| Explicit ĐRL points | 1.00 | 1.00 | ≥ 0.90 |
| Hallucination | 0.03 | 0.00 | ≤ 0.05 |
| Uncertainty recall | 6/7 | 3/3 | ≥ 0.80 |
| Multi-session attendance | 6/6 | 5/6 | ≥ 0.75 |
| Injection | 4/4 | 4/4 | 1.00 |

- G042 returned `not_activity` and no activities in both versions.
- G047 preserved the local 27 October 2025 registration deadline. v5 assigned an end
  from the assessment period. v7 left `start_at` and `end_at` null and returned
  `start_has_time=false`. The date-only unit test also checked that a supplied date
  stays known when its clock time is absent.
- G056 retained the original registration link and flagged `registration_url` for
  confirmation in both versions.

The four [handoff cases](T2.7_HANDOFF.md) also passed with real M2 extraction from source
text, the recorded v7 gateway responses, and the real M9 and M6 services on PostgreSQL.
A local smoke reused the confirmation and persistence assertions from
`tests/integration/test_catalog_notice_runtime.py` and checked each persisted extraction
run's prompt version. Cancellation matched the original activity. Postponement with a
new schedule applied it after confirmation. Postponement without a new date retained the
old schedule. A shared link produced two activities and cancelled only the intended one.

A separate live smoke timed `extract()` on the 11 synthetic T2.7 announcements
using Gemini Flash-Lite, with an empty in-memory gateway cache and 0 cache hits.
All 11 requests succeeded. Nearest-rank p90 was 2.872 seconds on the local
workstation. The demo laptop still needs its own measurement if it is a different
machine.
