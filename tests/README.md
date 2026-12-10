# Tests

```bash
.venv/bin/python -m pytest -q
```

About 270 tests, about 20 seconds, run on GitHub on every push (`.github/workflows/tests.yml`). **No test calls a model or the network.** AI answers come from fake transports that return fixed JSON, so every test is free and repeatable.

All data in the tests is made-up: recipe names like `XX-bowl-v1`, case IDs like `X01`, and photos generated in memory.

| File | Covers |
|---|---|
| `test_core.py` | Recipe reading, the blind look, linking, the shared word lists |
| `test_investigation.py` | Close-ups, decoys, the plate search, second opinions, verdicts, severity and notes |
| `test_head_qa_tools.py` | The agent's tools, budget, time limits and the verdict check |
| `test_run_fixed.py` | The rules path end to end |
| `test_looks.py` | The look check (cut, count, cooked state) |
| `test_trace.py` | The timeline and following a flag back |
| `test_live.py`, `test_api.py`, `test_endpoints.py` | New check, the JSON API, the pages' data |
| `test_workflows.py` | The n8n workflows match the tool schema and hold no pinned data |
| `test_llm.py` | Pricing, the answer cache, the budget stop |
| `test_score.py`, `test_plant.py`, `test_carry_review.py`, `test_testset.py`, `test_inbox.py`, `test_recipe_audit.py` | The evaluation tools |
