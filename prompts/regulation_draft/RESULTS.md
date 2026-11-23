# Regulation draft prompt checks

| Version | Date | Mode | Result |
|---|---|---|---|
| v1 | 2026-11-15 | Synthetic source and recorded fake response | Six checks passed. Validated prompt assembly, source delimiters, YAML output, review markers, null scores, and rejection of invalid responses. |
| v2 | 2026-11-21 | Synthetic source with a gateway test double | The script sends the structured prompt and regulation schema to the gateway, validates the returned fixture and renders an unsigned YAML draft. |

The fixture covers five categories and all three provisions in the synthetic
source. It includes a fixed score, a range, and a provision with no numeric
score. The generated draft passes the regulation YAML checker and leaves
approval blank.

These checks measure the offline draft workflow. Gemini extraction accuracy
and coverage on the official regulation are pending the M1 gateway.

Run from the repository root:

```powershell
python -m pytest tests/unit/drl/test_draft_regulation.py -q
```

[Synthetic source](../../tests/unit/drl/fixtures/test_regulation_source.txt) · [Fake response](../../data/regulation/TEST_fixture.yaml)
