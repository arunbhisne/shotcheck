# The engine

A Python package (`engine`) that runs the check, serves the local pages and API, and exposes the Head QA's tools to n8n.

## Modules

| Module | Responsibility |
|---|---|
| `core.py` | Steps 1 to 4, run once per photo in order: read the recipe, prepare the photo, the blind look, link. Also the case store and the test set. |
| `questions.py` | Builds fair questions: options, look-alikes, decoys, crop boxes. Plain code. |
| `investigate.py` | Steps 5 and 6: close-ups, the plate search, second opinions. Saves every answer as evidence. |
| `head_qa_tools.py` | The Head QA's nine tools, its budget, the verdict check and the chooser between the two paths. |
| `fixed_path.py` | The rules path: the same investigation, done by fixed rules. |
| `looks.py` | The look check: does each main food look the way the recipe says (cut, count, cooked)? |
| `rules.py` | Step 7: verdicts to flags, severity, notes for the photo team, the case file. Plain code. |
| `trace.py` | The per-photo timeline of every step, call and decision, and the readers that follow a flag back. |
| `llm.py` | The only place that calls Gemini: request building, the answer cache, pricing and the budget stop. |
| `live.py` | New check: one recipe and photo, queued, run through n8n (or the rules path), with live progress. |
| `api.py` | The FastAPI app: pages, JSON API, tool endpoints for n8n. |
| `config.py` | Settings from the environment and `.env`. |
| `data/word_lists.json` | The shared food vocabulary: one ID per food, names in several languages, families, look-alikes, allergens, roles. |

`config.py` and `trace.py` sit at the bottom, with `llm.py` just above them. `api.py` sits at the top: only the command line imports it. Gemini is called from `llm.py` alone.

## Data on disk

Nothing is kept in memory between steps. Each photo is a **case**, a folder under `SHOTCHECK_PRIVATE_DIR/runs/<run>/<case>/`, holding every intermediate result as JSON: the sheet, the blind look, the watch list, evidence records with their close-ups, verdicts and flags for each path, the chooser's decision, the case file and `trace.jsonl`. Any step can be re-run or inspected from those files.

## Command line

```bash
python -m engine serve                 # the pages and API on 127.0.0.1:8787
python -m engine smoke                 # one tiny Gemini call: sign-in, model, cost
python -m engine run --run R1          # run test cases through the rules path
python -m engine trace R1 C1 --flag F1 # follow a flag back to the answers it stands on
python -m engine build-workflows       # regenerate workflows/ from the tool schema
python -m engine --help                # everything else
```

## API (local only)

| Route | Purpose |
|---|---|
| `POST /api/checks` | Start a check: a recipe (fields or pasted text) and a base64 photo |
| `GET /api/checks/{id}/progress` | Live progress of one check |
| `GET /api/checks/{id}/result` | Flags, notes and close-ups |
| `GET /tools/schema` | The Head QA's tool definitions, the single source for the n8n nodes |
| `POST /runs/{run}/cases/{case}/tools/{tool}` | One Head QA tool call from n8n |
| `POST /runs/{run}/cases/{case}/choose`, `/severity`, `/case_file` | The steps after the agent, called by the workflow |
| `GET /api/review/{run}/items` | Flags of a run, for the review page |
| `GET /api/trace/{run}/{case}` | A case's timeline, or one flag's chain |
