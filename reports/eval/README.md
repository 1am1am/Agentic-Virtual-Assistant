# How to run evaluations (owner M3)

The evaluation suites measure the AI parts of CampusQuest against the human-labelled golden
dataset and the thresholds of spec §6.8.2 (docs/modules/M03_AI_Quality_and_Safety.md §7). Run them
from the repository root after `uv sync`. They need no database.

## Suites

| Suite | Command | Measures | Status |
|---|---|---|---|
| Dedup | `uv run python scripts/run_eval.py --suite dedup --embeddings --llm-mode replay --from-json reports/eval/<date>_extraction_<prompt>.json` | M6 `similarity` + `decide` on `data/golden/dup_pairs.json`: false SAME count, recall of true pairs | Runs. With `--embeddings` the paired items are embedded through the gateway (M6's text "title — summary", summary from the extraction report); without it the semantic signal is 0 and recall is a lower bound (no database needed) |
| Extraction | `uv run python scripts/run_eval.py --suite extraction --llm-mode real` | M2 `extract()` on `data/golden/items/`: detection, fields, hallucination, uncertainty recall, injection | Runs. Needs the database and, for `real`, a Gemini key in `.env` |
| ĐRL | `uv run python scripts/run_eval.py --suite drl --from-json reports/eval/<date>_extraction_<prompt>.json --llm-mode real` | M5 tagger (`drl.tagger.tag_activity`, called directly with M5's approval of 24/11/2026) + `evaluate_with_rules` on the activities that extraction produced vs `expected_category_codes` (≥ 70% of labelled activities contain the expected category, M05 §9) | Runs. Needs the database (active regulation, LLM cache) and the extraction JSON report; 25 labelled activities (drafts) |

Options: `--out DIR` (default `reports/eval`), `--date YYYY-MM-DD` (default: today in
Asia/Ho_Chi_Minh, from `app.core.timeutil.now()`). Extraction only:

- `--llm-mode real|replay|fake` (default `replay`). `real` calls Gemini for cache misses (one
  call per item, 44 items); `replay` answers from the `llm_cache` table only, so a second run of
  the same prompt version costs no quota (items without a cached answer get status `failed`);
  `fake` uses recorded fixtures and is for tests.
- `--limit N`: only the first N items (a cheap smoke run before the full one).
- `--from-json PATH`: re-score a previous `*_extraction_*.json` report without the LLM or the
  database (after a metrics or label change).

The extraction suite reads the active regulation and writes the gateway's cache and call logs,
so it needs Postgres (`docker compose up -d --wait db`, `uv run alembic upgrade head`; load a
regulation with `scripts/load_regulation.py` for the explicit-points checks). It keeps nothing of
its own: `extract()`'s run rows stay in memory and the session is rolled back.

First real run of a prompt version (put `GEMINI_API_KEY` and `GEMINI_MODEL` in `.env` yourself):

```bash
uv run python scripts/run_eval.py --suite extraction --llm-mode real --limit 3
uv run python scripts/run_eval.py --suite extraction --llm-mode real
```

Dedup suite: `--embeddings` makes one gateway call (task `similarity`) for the paired items
(about 21). `real` once, then `replay` (cached vectors; a miss exits 2). Real and replay need the
database for the cache; `fake` gives deterministic vectors for tests only.

ĐRL suite (`--llm-mode` and `--limit` as above; `--limit N` = first N labelled activities):

- `--from-json` is required: the tagger reads the activity M2 extracted for each item (matched to
  the label like the extraction metrics), because the labels have no summary, tags or roles.
  Activities that extraction missed are listed as "not extracted" and not scored.
- One tagger call per scored activity (22 with `extraction/v1`). Run `real` once per tagger prompt
  version, then `replay`. Cases where the tagger did not answer are marked "(fallback)" and the
  report warns: `drl.tagger`'s fallback currently returns no features (see the notes for M5).

```bash
uv run python scripts/run_eval.py --suite drl --from-json reports/eval/2026-11-23_extraction_v1.json --llm-mode real --limit 3
uv run python scripts/run_eval.py --suite drl --from-json reports/eval/2026-11-23_extraction_v1.json --llm-mode real
```

Exit codes: `0` every threshold passed · `1` a threshold failed (the report is still written) ·
`2` the suite cannot run yet (the message says why).

## Reports

Each run writes `reports/eval/<date>_<suite>.md` (committed, for the course report) and
`<date>_<suite>.json` (ignored by Git; full per-pair or per-item results). Commit one report per
prompt version or milestone, not every run.

## Thresholds and settings

`data/golden/eval_config.yaml`: matching and comparison settings, the hallucination fields, the
QA-01 dataset minimums and the spec §6.8.2 thresholds (`thresholds`, `dedup_thresholds`). The
thresholds copy the spec: change them only when the spec changes (M03 §12).

## Golden dataset

- Format and labelling rules: `data/golden/labelling_guide.md` (it decides every labelling question).
- Items: `data/golden/items/G<number>.json`; duplicate pairs: `data/golden/dup_pairs.json`.
- Check every item and pair (also runs in CI):

  ```bash
  uv run pytest tests/unit/quality/test_golden.py -q
  ```

- Check the QA-01 mix (≥ 40 items, ≥ 10 non-activities, ≥ 5 multi-session, ≥ 10 explicit ĐRL,
  ≥ 5 missing time, ≥ 2 injection cases, ≥ 10 duplicate pairs); an empty list means complete:

  ```bash
  uv run python -c "from app.modules.quality.golden import load_items, load_dup_pairs, dataset_problems; print(dataset_problems(load_items(), load_dup_pairs()))"
  ```

- Labels come from the announcement text only; no student personal data and no calendar data in
  items (M03 §12). The current 44 items are drafts and need human review before they count.

## Prompt registry (QA-03)

`reports/eval/prompt_registry.yaml` lists every `prompts/<purpose>/vN.md` with the sha256 of its
`## system` and `## user` sections and the report that evaluated that version (or a written
waiver for an unused draft). `tests/contract/test_prompt_registry.py` (in CI) fails when a
registered prompt's sections change, a prompt file is not registered, the code uses an
unregistered version, or a report is missing or does not name its version. Front matter edits
(`model_notes`) are not a prompt change.

To ship a prompt change: copy `vN.md` to `vN+1.md` and edit that, run the evaluation and commit
the report, point the code at `vN+1`, then add the `vN+1` entry (the failing test prints its
sha256), all in the same PR. Never edit a registered `vN.md`.

```bash
uv run pytest tests/contract/test_prompt_registry.py -q
```

## Rules for real Gemini runs (when the extraction suite is enabled)

- Run the full real evaluation at most once per prompt version; otherwise use replay mode, so
  quota is saved and results are reproducible (M03 §8).
- A prompt change needs a new `prompts/<purpose>/vN.md` file and an evaluation report
  (AGENTS.md §4.9).
- Never paste the Gemini key or other secrets into a report, an issue or an AI tool.

## Recording fake-LLM fixtures

`scripts/record_llm_fixture.py` saves recorded answers to `tests/fixtures/llm/<purpose>/<digest>.json`
so tests and offline demos run in `LLM_MODE=fake` with real model output. It runs the real code
path (M2 `extract()`, M5 `tag_activity`) in fake mode, so each file has exactly the digest the
fake LLM looks up; the answer comes from `--source-mode replay` (default, the LLM cache, no
quota) or `real`. Needs the database. Public announcement text only.

```bash
uv run python scripts/record_llm_fixture.py --golden all --tagger-from-json reports/eval/2026-11-23_extraction_v1.json
uv run python scripts/record_llm_fixture.py --text data/demo/inputs/a.txt --reference-date 2026-11-20
```

With the golden fixtures recorded, `--llm-mode fake` reproduces the replay results exactly
(checked on 24/11/2026 for `extraction/v1` and `drl_tagger/v1`). Re-record after a prompt
change: the digest changes with the prompt, so old fixtures are simply not found.

## Tests of the evaluation code

```bash
uv run pytest tests/unit/quality -q
```

Guardrails, golden validation, metrics, dedup scoring and `run_eval.py` itself. Shared test
helpers (`freeze_now`, `fixture_users`, `fixture_activities`) are in `tests/conftest.py`.
