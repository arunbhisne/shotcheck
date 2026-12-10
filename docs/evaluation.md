# Evaluation

How ShotCheck was measured, and how to measure it on your own photos.

The evaluation ran on a private set of real menu photos with their recipes. Those photos, recipes and results stay private and are not in this repository. Everything below is the method, and the tools in [`eval/`](../eval/) run it on any test set you supply.

---

## The answer key comes first

Before any run is scored, a person looks at each photo next to its recipe and records the answer: does it match, and if not, which food is extra or missing. The answer page (`/answer`) shows the photo and the recipe and nothing the check produced, so the key can't be influenced by the model's output.

## What counts as caught

A problem counts as caught only when the check flagged **the same food and the same kind** (extra or missing) that the answer key names. Flagging "something green on top" when the key says "parsley is extra" is not a catch, and a flag for a food the key doesn't name counts as a wrong flag.

Results are reported as **x of n with a 95% range** (Wilson interval), not as a percentage. A test set of a few dozen photos can't support a precise rate, and the range says so.

## Three kinds of case

| Kind | What it tests | How the right answer is known |
|---|---|---|
| **Real cases** | Real photos against their real recipes | The answer key |
| **Planted cases** | A real photo against a copy of its recipe changed in code: an ingredient removed, swapped or added | Exactly, because the change is known. The changed copy gets a neutral version name, so nothing a model sees says "planted". |
| **Flag review** | Every flag raised on a real photo | A person approves or rejects it on the review page (`/review`), with a note |

Each planted case is scored against its own real base case, so only the planted change counts. A problem the real recipe already had is not credited to the plant.

## Comparing the two paths

Every case runs through both the Head QA agent and the rules path, from the same answer cache. [`eval/compare_paths.py`](../eval/compare_paths.py) reports where they differ, photo by photo. There is no automatic pass mark: a person reads the differences and decides whether the agent earns its place.

## Following a flag back

When a flag is wrong, [`eval/review_dossiers.py`](../eval/review_dossiers.py) writes one page per reviewed flag: the reviewer's answer and note next to what every step produced, from the recipe sheet to the close-up answers. `python -m engine trace RUN CASE --flag F1` prints the same chain. Failures are then sorted by the step where they first went wrong, which decides what gets fixed.

## Cost and time

Every AI call is priced from its token counts and written to a spend ledger. A hard budget (`SHOTCHECK_BUDGET_USD`) stops all calls once it is reached. Answers are cached by their exact request, so re-running a case costs nothing unless a prompt or input changed.

## Running it

```bash
python eval/score.py --run RUN [--path fixed|head_qa|chosen]   # real cases against the answer key
python eval/plant.py score --run RUN --base-run BASE              # planted cases
python eval/compare_paths.py --run RUN                            # the two paths side by side
```

Data lives in `SHOTCHECK_PRIVATE_DIR`, never in the repository. See [`eval/README.md`](../eval/README.md) for the test-set layout.
