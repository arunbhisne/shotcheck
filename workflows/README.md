# n8n workflows

The Head QA agent runs in [n8n](https://n8n.io). These files are generated from the engine's tool schema and committed so they can be imported as they are.

| Workflow | Trigger | What it does |
|---|---|---|
| `check-one-case.json` | Called by the other two | One photo: starts the case, runs the **Head QA** agent with its nine tool nodes, runs the rules path, lets the **Chooser** pick the verdicts, then the Rule Keeper and the case file. If anything fails, the case is marked "couldn't check" rather than passed. |
| `check-photo-live.json` | Webhook `POST /webhook/shotcheck-check` | Used by the New check page: checks one uploaded photo and replies with the n8n run. |
| `photo-check.json` | Manual | Runs every case of a test run, one at a time. |

Every tool node is an HTTP request to the engine on `127.0.0.1:8787`. The engine does the work; n8n holds the agent and the order of steps. No workflow contains pinned data.

## Set up

```bash
n8n import:workflow --input=workflows/check-one-case.json
n8n import:workflow --input=workflows/check-photo-live.json
n8n import:workflow --input=workflows/photo-check.json
```

Then, in n8n, attach a Google credential (Vertex AI) to the **Gemini** node in `check-one-case`, and publish `check-one-case` and `check-photo-live`.

The engine finds n8n at `SHOTCHECK_N8N_URL` (default `http://127.0.0.1:5678`). If n8n doesn't answer, the engine checks the photo with the rules path and says so in the result.

## Regenerate

The tool nodes must match the engine's `GET /tools/schema`. After changing a tool:

```bash
python -m engine build-workflows                       # rewrite the files in this folder
python -m engine check-workflow workflows/check-one-case.json   # confirm they match the schema
```
