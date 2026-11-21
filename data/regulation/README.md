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

Generate and check a review draft using a synthetic Gemini response:

```powershell
python -m scripts.draft_regulation tests/unit/drl/fixtures/test_regulation_source.txt --fake-response data/regulation/TEST_fixture.yaml --output draft_test.yaml
python -m scripts.load_regulation draft_test.yaml --check
```

Use a new output filename for each run. The draft carries `# VERIFY` markers
and an empty approval field. This workflow uses a saved response and requires
no Gemini credentials.
