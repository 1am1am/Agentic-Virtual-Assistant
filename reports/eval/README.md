# How to run evaluations (owner M3)

The evaluation suites measure the AI parts of CampusQuest against the human-labelled golden
dataset and the thresholds of spec §6.8.2 (docs/modules/M03_AI_Quality_and_Safety.md §7). Run them
from the repository root after `uv sync`. They need no database.

## Suites

| Suite | Command | Measures | Status |
|---|---|---|---|
| Dedup | `uv run python scripts/run_eval.py --suite dedup` | M6 `similarity` + `decide` on `data/golden/dup_pairs.json`: false SAME count, recall of true pairs | Runs. No embeddings yet, so recall is a lower bound |
| Extraction | `uv run python scripts/run_eval.py --suite extraction` | M2 `extract()` on `data/golden/items/`: detection, fields, hallucination, uncertainty recall, injection | Exits 2: needs the LLM gateway (M1, T1.6) |
| ĐRL | `uv run python scripts/run_eval.py --suite drl` | M5 category assignment vs `expected_category_codes` | Exits 2: not built yet (T3.6) |

Options: `--out DIR` (default `reports/eval`), `--date YYYY-MM-DD` (default: today in
Asia/Ho_Chi_Minh, from `app.core.timeutil.now()`).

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

## Rules for real Gemini runs (when the extraction suite is enabled)

- Run the full real evaluation at most once per prompt version; otherwise use replay mode, so
  quota is saved and results are reproducible (M03 §8).
- A prompt change needs a new `prompts/<purpose>/vN.md` file and an evaluation report
  (AGENTS.md §4.9).
- Never paste the Gemini key or other secrets into a report, an issue or an AI tool.

## Tests of the evaluation code

```bash
uv run pytest tests/unit/quality -q
```

Guardrails, golden validation, metrics, dedup scoring and `run_eval.py` itself. Shared test
helpers (`freeze_now`, `fixture_users`, `fixture_activities`) are in `tests/conftest.py`.
