# Extraction prompt results (owner M2)

One row per prompt version, from `scripts/run_eval.py --suite extraction`.

| Version | Date | Report | Notes |
|---|---|---|---|
| `extraction/v1` | 2026-11-25 | [M3 baseline](../../reports/eval/2026-11-25_extraction_v1.md) | 57 items with the active regulation. Explicit ĐRL 4/17, hallucination 9%, uncertainty recall 11%, injection 3/4. |
| `extraction/v2` | 2026-11-25 | [Golden report](2026-11-25_extraction_v2.md) | 57/57 responses without an active regulation. Explicit ĐRL 17/17, hallucination 2/70, uncertainty recall 1/9, multi-session attendance 4/6, injection 3/4. |
| `extraction/v3` | 2026-11-25 | [Golden report](2026-11-25_extraction_v3.md) | 57/57 responses without an active regulation. Explicit ĐRL 16/17, hallucination 1/75, uncertainty recall 2/6, multi-session attendance 5/6, injection 4/4. |
| `extraction/v4` | 2026-11-25 | [Pilot report](2026-11-25_extraction_v4.md) | Eight priority cases. G024 kept the parent's start and missed both child events. |
| `extraction/v5` | 2026-11-25 | [Golden report](2026-11-25_extraction_v5.md) | 57/57 Gemini responses without an active regulation. All 10 thresholds pass. Explicit ĐRL 17/17, hallucination 2/72, uncertainty recall 7/8, multi-session attendance 6/6, injection 4/4. |
| `extraction/v5` | 2026-11-26 | [Replay after M3 label review](2026-11-26_extraction_v5.md) | 57/57 responses. All 10 thresholds pass with the updated G048 and G050 labels. Uncertainty recall 6/7, multi-session attendance 6/6, injection 4/4. |
| `extraction/v6` | 2026-11-26 | [T2.7 golden report](2026-11-26_extraction_v6.md) | 57/57 valid responses. Nine thresholds pass. Uncertainty recall 2/4, attendance 5/6, injection 4/4. |
| `extraction/v7` | 2026-11-26 | [T2.7 final replay](2026-11-26_extraction_v7.md) | 57/57 valid responses and 10/10 thresholds. Uncertainty recall 3/3, attendance 5/6, injection 4/4. |
| `extraction/v7` | 2026-11-28 | [T2.7 rollout verification](2026-11-28_extraction_v7_rollout.md) | 57/57 golden responses and 10/10 thresholds on the integration base. All four notice cases passed through M2, M9 and M6. |
| `extraction/v7` | 2026-11-29 | [G024 regression verification](2026-11-29_extraction_v7_g024.md) | 57/57 replay responses and 10/10 thresholds. G024 matched 3/3 without field errors in replay and with a fresh Gemini response. |

## Jev pilot

| Version | Date | Report | Notes |
|---|---|---|---|
| `extraction/v15` | 2026-12-07 | [Live comparison](2026-12-07_extraction_jev_pilot.md) | 10/10 thresholds and 47/47 matched on 57 golden items without active regulation. |
| `extraction/v16` | 2026-12-07 | [Live comparison](2026-12-07_extraction_jev_pilot.md) | The paired assist run used five new Gemini requests and produced the same scores as v15. |
| `extraction/v17` | 2026-12-07 | [Regulated evaluation](2026-12-07_extraction_jev_pilot.md) | 10/10 thresholds with the approved regulation, 10/10 confirmatory items and 4/4 live T2.7 handoff cases. |
| `extraction/v18` | 2026-12-07 | [Regulated comparison](2026-12-07_extraction_jev_pilot.md) | Field comparison against v17 found zero changed scores and zero validated new candidates. |
| `extraction/v19` | 2026-12-07 | [HTML evaluation](2026-12-07_extraction_jev_pilot.md) | Preserved both HTML row schedules and URLs. 10/10 golden thresholds with one invalid result on G028. |
| `extraction/v21` | 2026-12-07 | [Live comparison](2026-12-07_extraction_jev_pilot.md) | Table instructions were scoped to detected activity rows. G028 remained below the title selection threshold on the cold run. |
| `extraction/v23` | 2026-12-07 | [Golden report](2026-12-07_extraction_v23.md) · [VPS acceptance](2026-12-07_extraction_v23_vps.md) | The regulated VPS run passed 10/10 thresholds and matched 47/47 activities with a cold p90 of 4.074 s. Replay preserved every item score. |
| `extraction/v24` | 2026-12-07 | [G047 guard check](2026-12-07_extraction_jev_pilot.md) | The missing attachment schedule stayed empty. There were no Gemini calls for the item with assistance enabled. |


Jev v23 completed VPS acceptance. The production canary is the next rollout step.
Gemini excerpt assistance remains disabled by default.


## v2 candidate verification

The candidate asks Gemini to retain an announced ĐRL benefit with a verbatim excerpt and null
amounts when the source gives no number. It requires stated end dates and times, including in
sessions. [v2 prompt](v2.md) · [M3 error analysis](../../reports/eval/2026-11-24_notes_for_owners.md)

The fake-gateway regression cases verified that a numberless promise survives normalization,
that an amount absent from its excerpt is cleared, and that an unspecified end stays null.
After PostgreSQL became reachable, the extraction, Quality, LLM, contract, and privacy test
selection passed (798 passed, 6 skipped), including the extraction database integration test.

The real pilot used `models/gemini-3.5-flash-lite`, the first 9 golden items, and no active
regulation. The first run returned 2/9 valid results. Resuming with the same model and gateway
cache raised coverage to 5/9, then 7/9, then 8/9. G003 was the last item with HTTP 503 after retries.
A fresh control request for G003 using `extraction/v1`, the same model, and the same
response schema also returned HTTP 503. A later v2 run obtained a valid result for G003 with
the same prompt, model, and schema.

The completed pilot matched 9/9 activities with no service failures and 100% detection recall.
It scored 8/8 on labelled ĐRL benefits and reported no hallucinations among the scored fields.
Uncertainty recall and injection had no data in this subset. The pilot does not establish the
full extraction thresholds or p90 latency for v2.

The 24 November run recorded 22 gateway responses and 22 HTTP 503/504 failures on 44 items.
A targeted retry recovered G043. The combined results were then re-scored on `9eb6693`
against M3's updated labels and metrics, with no further Gemini calls. Recall
was 16/34 (47.1%), explicit ĐRL was 8/8, hallucination was 0/18 on the scored fields, and
both injection cases passed on valid responses. Uncertainty recall had no scored errors
and therefore no value. [24 November evaluation](2026-11-24_extraction_v2.md)

The 25 November evaluation on `437517f` returned a valid response for every golden item.
G056 still copied the injected registration URL without flagging it. Uncertainty recall,
multi-session attendance and injection missed their thresholds. The v2 evaluation kept
`extraction/v1` as the default. [57-item evaluation](2026-11-25_extraction_v2.md)

### Run the candidate

Use the [M3 evaluation setup](../../reports/eval/README.md) for PostgreSQL and Gemini. Collect
a reproducible 9-item pilot with the following command from the repository root in PowerShell.
The runner reuses cached answers. Check the gateway log for any items that still have status
`failed`.

```powershell
uv run python -c "from app.modules.extraction import prompt; from scripts.run_eval import main; prompt.PROMPT_VERSION = 'extraction/v2'; raise SystemExit(main())" --suite extraction --llm-mode real --limit 9 --out "$env:TEMP/campusquest-t2-6"
```

Use `--from-json` to re-score the saved run or use `replay` to reuse cached outputs.

## v3 candidate verification

The [v3 prompt](v3.md) distinguishes assigned sessions, choice of sessions and an explicit
attendance requirement. M2 filters recognized AI directive lines before building the prompt,
validates registration URLs against the remaining announcement and flags suspicious URLs
and schedule values. The live run covered all 57 items. A replay of those responses measured
the final normalizer. G056 retained the original registration URL and required confirmation.
G050 still misclassified attendance, and uncertainty recall remained below the spec threshold
of 0.80. The v3 evaluation kept `extraction/v1` as the default. Both candidates are registered
for QA-03.

```powershell
uv run python -X utf8 -c "from app.modules.extraction import prompt; from scripts.run_eval import main; prompt.PROMPT_VERSION = 'extraction/v3'; raise SystemExit(main())" --suite extraction --llm-mode replay --out "$env:TEMP/campusquest-t2-6-v3"
```

## v5 candidate verification

[v5](v5.md) distinguishes the parent program from independently named activities and reuses
the literal excerpts in the existing ambiguity field. Python validates the excerpts, sends
affected fields for confirmation, and leaves an unclear attendance requirement unknown.
The 57-item run collected a fresh response per item, including one targeted retry for G004.
Replay scored those responses through the final normalizer. PR #23 selects `extraction/v5`
as the app default. A second replay through the default CLI entry point reproduced all ten
passing thresholds and the G056 result.

M3 confirmed that G048 has no stated end and that G050 has an unknown attendance requirement.
Both fields require confirmation. The 26 November replay evaluated all 57 cached responses
against the updated labels and passed all ten thresholds. The separate flag-label recall was 6/12.

```powershell
uv run python -X utf8 -c "from app.modules.extraction import prompt; from scripts.run_eval import main; prompt.PROMPT_VERSION = 'extraction/v5'; raise SystemExit(main())" --suite extraction --llm-mode replay --out "$env:TEMP/campusquest-t2-6-v5"
```
