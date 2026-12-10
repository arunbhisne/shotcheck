# ShotCheck

[![tests](https://github.com/arunbhisne/shotcheck/actions/workflows/tests.yml/badge.svg)](https://github.com/arunbhisne/shotcheck/actions/workflows/tests.yml)

Checks a dish photo against its recipe, and flags food that is **extra** (on the plate but not in the recipe) or **missing** (in the recipe but not on the plate).

Meal-kit companies photograph thousands of dishes. Recipes change after the shoot: a garnish is dropped, a side is swapped, a photo is reused for another country's version. The photo then promises food the box doesn't contain. ShotCheck finds those photos before customers do.

It decides what it is sure of. A person answers only what it couldn't settle, and can report a mistake on any flag. It never edits a photo.

---

## How it works

```
 recipe ──► Recipe Reader ──► what the plate SHOULD show ─┐
                                                          ├─► Linker ──► possible problems
 photo ───► Photo Looker ───► what the plate DOES show ───┘                    │
            (never sees the recipe)                                            ▼
                                            Head QA agent (n8n): zooms, searches, asks again
                                            Rules path: does the same job, as fallback and baseline
                                                                               │
                                                                               ▼
                                            Rule Keeper (plain code): severity + edit note
                                                                               │
                                                                               ▼
                                            Result: fixes for the photo team, questions for a person
```

1. **Read the recipe.** An AI turns the recipe text into a sheet: for each ingredient, whether it should be visible on the finished plate and what it should look like.
2. **Look at the photo, blind.** A separate AI call lists every item in the photo without seeing the recipe, so it can't be led into "seeing" what the recipe expects.
3. **Link.** The two lists are linked food by food. Code checks every link against the words of both sides.
4. **Investigate.** Each possible problem gets a close-up and a neutral multiple-choice question, asked with decoy options. Doubtful answers get a second look. An AI manager (the **Head QA**, an agent in n8n) decides where to look closer, within a fixed budget of calls and time.
5. **Decide in code.** Severity and the note for the photo team come from fixed rules, not from the AI.
6. **Hand over.** Clear problems become fixes. What the check couldn't settle becomes a question for a person.

Every step, AI call and decision is written to a trace, so any flag can be followed back to the answers it rests on.

More detail: [docs/how-it-works.md](docs/how-it-works.md) · design decisions: [docs/decisions/](docs/decisions/)

## Measured

| | |
|---|---|
| Automated tests | 276, no AI calls, about 20 s, run on every push |
| One fresh check, end to end | 13 to 16 minutes, $0.33 to $0.36 (two measured checks, nothing cached) |

The accuracy evaluation ran on a private set of real menu photos and is not published here. How it was measured is in [docs/evaluation.md](docs/evaluation.md).

## Run it

**You need:** Python 3.12+, a Google Cloud project with Vertex AI enabled (Gemini), and optionally [n8n](https://n8n.io) for the Head QA agent.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env          # fill in your project, sign-in file and data folder
.venv/bin/python -m pytest -q # no AI calls
.venv/bin/ruff check src eval tests
.venv/bin/python -m engine smoke   # one tiny Gemini call: checks sign-in, model and cost
```

**Check a photo:**

```bash
scripts/start-shotcheck.sh
```

This starts the engine and n8n, and opens `http://127.0.0.1:8787/`. Paste a recipe, add the dish photo, and press **Check photo**. The page shows each step live, then the result: a photo map with a numbered pin on every finding.

- **First time with n8n:** import the files in [`workflows/`](workflows/), attach a Google credential to the Gemini node, and publish `check-one-case` and `check-photo-live`. See [workflows/README.md](workflows/README.md).
- **Without n8n,** every photo goes through the rules path, and the result says so.
- **From another system:** `POST /api/checks` with a recipe and a base64 photo, or drop a photo and a same-named `.txt` recipe into the inbox folder.

## Repository layout

| Folder | What's in it |
|---|---|
| [`src/engine/`](src/engine/) | The engine: the steps, the Head QA's tools, the rules, the local API |
| [`prompts/`](prompts/) | Every prompt the AI receives, one versioned file each |
| [`workflows/`](workflows/) | The n8n workflows, exported as JSON |
| [`web/`](web/) | The local pages: New check, the review page, the answer key |
| [`eval/`](eval/) | Scoring against an answer key, and the test-set tools |
| [`tests/`](tests/) | Automated tests, made-up data only |
| [`docs/`](docs/) | How it works, how it was evaluated, and the design decisions |

## Limits

- **Small and hidden food.** A pinch of herbs or a sauce under the rice can be missed. Unclear cases go to a person rather than being guessed.
- **Size is relative.** The check can tell "smaller than the rice portion", not grams.
- **It doesn't fix photos.** It says what to change; a person decides and edits.
- **One check takes minutes,** because it asks many small questions instead of one big one. That is the trade for answers it can defend.

## Privacy

Photos and recipes go only to Gemini on Vertex AI (a paid API, not a free tier). The engine listens on `127.0.0.1` only. Photos, recipes, answers and run results live in a folder outside this repository (`SHOTCHECK_PRIVATE_DIR`) and are never committed.

## Licence

[MIT](LICENSE) · Built by [Arun Bhisne](https://github.com/arunbhisne).
