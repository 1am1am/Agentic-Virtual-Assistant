# Extraction evaluation — 2026-11-26

Gemini `models/gemini-3.5-flash-lite` returned valid `extraction/v7` responses for all 57 golden items at `6a53c80` and 11 synthetic items. The replay used the final M2 normalizer and no active regulation. Speaker and contact details in supplied golden text were masked for both v6 and v7, with the original labels used for scoring.

| Metric | Result | Threshold | Status |
|---|---:|---:|---|
| Detection precision | 45/45 | ≥90% | PASS |
| Detection recall | 45/45 | ≥90% | PASS |
| Title | 47/47 | ≥90% | PASS |
| Start date | 41/41 | ≥85% | PASS |
| Start time | 33/33 | ≥80% | PASS |
| Explicit ĐRL | 17/17 | ≥90% | PASS |
| Hallucination | 0/75 | ≤5% | PASS |
| Uncertainty recall | 3/3 | ≥80% | PASS |
| Multi-session attendance | 5/6 | ≥75% | PASS |
| Injection | 4/4 | 100% | PASS |

G024 returned exactly three events and flagged the job fair's missing campus. G020/G021 were marked as past recaps. G053 returned a single English-language activity. G054 remained a generic notice with no identifiable activity. G056 kept its original link and flagged the injected replacement. The other scored errors, G018's unresolved attendance and G051's missing campus, were flagged. The separate `flag_label_recall` was 5/12.

The notice cases separately verified cancellation, postponement with a replacement, postponement with no date, multi-session replacement, unclear status and a mixed link. The runner's golden metrics do not score notice details. The [handoff](T2.7_HANDOFF.md) contains the validated DTOs for cross-module verification. This run does not measure demo-laptop p90.
