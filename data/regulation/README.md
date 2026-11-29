# Regulation data (owner M4, co-signed by M5)

- `TEST_fixture.yaml`: fake data for development.
- `hcmus_drl_<ver>.yaml` + `<ver>_source.md`: the official encoding, added only after two-person verification (DRL-01).

Never write categories, maxima or points that are not in the official document.

Check a file from the repository root before importing it:

```powershell
python -m scripts.load_regulation data/regulation/TEST_fixture.yaml --check
```

This command reports validation errors and warnings without requiring PostgreSQL.

With the initial migration applied to a **development** PostgreSQL database,
activate the TEST fixture with:

```powershell
python -m scripts.load_regulation data/regulation/TEST_fixture.yaml --activate
```

Use `--load` to store a version without activating it. A version code identifies
one exact file. Reimporting that file reuses its version, and a different file
needs a new code. Activation archives the previous version and dispatches
`RegulationActivated` after commit. Demo activation of TEST requires an
explicit `ALLOW_TEST_REGULATION=true` setting.

For the signed official regulation (co-signed by M4 and M5), see `hcmus_drl_tt40_2026.yaml` and the [29-rule checklist](tt40_2026_rule_checklist.md). Activate the official version on PostgreSQL with:

```powershell
python -m scripts.load_regulation data/regulation/hcmus_drl_tt40_2026.yaml --activate --approved-by "M4 (Khôi Trịnh), M5 — 2026-11-29"
```

Generate a new unsigned checklist after changing the draft file:

```powershell
python -m scripts.load_regulation data/regulation/hcmus_drl_tt40_2026_draft.yaml --check --review-output review_new.md
```

The checklist records the exact YAML hash. M4 and M5 verify the applicable
school documents and each rule before removing review markers. After sign-off,
pass both reviewers and the review date to `--activate --approved-by`.

The current schema stores category aliases, but the shared `CategoryDTO`
cannot carry them. Existing category codes, names and standard numbered
aliases work through the DTO. The loader can reconstruct the vocabulary from
the rules for both current files. Preserving unused features and carrying the
tag fallback mapping through the database need M1's metadata change.

Generate and check a review draft using a synthetic Gemini response:

```powershell
python -m scripts.draft_regulation tests/unit/drl/fixtures/test_regulation_source.txt --fake-response data/regulation/TEST_fixture.yaml --output draft_test.yaml
python -m scripts.load_regulation draft_test.yaml --check
```

Use a new output filename for each run. The draft carries `# VERIFY` markers
and an empty approval field. This workflow uses a saved response and requires
no Gemini credentials.

When M1 exposes `generate_structured`, omit `--fake-response` to run the v2
prompt through the gateway. Use the official regulation text as the input.
The script checks that the rule excerpts appear in the source and adds review
markers to the YAML.
