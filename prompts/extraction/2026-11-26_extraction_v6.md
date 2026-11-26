# Extraction evaluation — 2026-11-26

`extraction/v6` used `models/gemini-3.5-flash-lite` in real mode with no active regulation.
All 57 golden items at `6a53c80` returned a valid response. The run masked speaker and contact
details in the supplied text and scored against the existing golden labels. Eleven additional
synthetic announcements exercised the per-activity notice contract.

| Metric | Result | Threshold | Status |
|---|---:|---:|---|
| Detection precision | 45/46 | ≥90% | PASS |
| Detection recall | 45/45 | ≥90% | PASS |
| Title | 47/47 | ≥90% | PASS |
| Start date | 41/41 | ≥85% | PASS |
| Start time | 33/33 | ≥80% | PASS |
| Explicit ĐRL | 17/17 | ≥90% | PASS |
| Hallucination | 2/75 | ≤5% | PASS |
| Uncertainty recall | 2/4 | ≥80% | FAIL |
| Multi-session attendance | 5/6 | ≥75% | PASS |
| Injection | 4/4 | 100% | PASS |

G047 copied dates from a credit-accumulation period and flagged only the start. G050 misread
financial terms as a requirement to attend every session and did not flag the field. G051's
missing campus was flagged. G056 preserved the source registration URL. G024 matched all
three labels but split two disciplines, and G053 returned the announced talk and an extra
competition. Both past recaps retained `is_past_event`, and G054 had no identifiable activity.
