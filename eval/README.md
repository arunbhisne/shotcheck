# Evaluation tools

Scripts that build a test set, run it, and score the results against an answer key. The method is in [docs/evaluation.md](../docs/evaluation.md).

All data lives in `SHOTCHECK_PRIVATE_DIR`, never in this repository:

```
$SHOTCHECK_PRIVATE_DIR/
├── test-set/
│   ├── recipes/<version>.json   one file per recipe version, in the engine's recipe format
│   ├── photos/photo_NNNN.jpg    photos with neutral names, metadata stripped
│   ├── cases.json               which photo is checked against which recipe version
│   └── answers/answers.json     the answer key, written on the answer page
└── runs/<run>/<case>/           every result of every run (see src/engine/README.md)
```

| Script | What it does |
|---|---|
| `testset.py` | Build the test set: import recipes, prepare photos with neutral names, list what's there |
| `inbox.py` | Turn a folder of recipe cards, pasted pages and photos into clean recipes and cases |
| `recipe_audit.py` | Check each recipe agrees with itself (ingredients against steps). No AI, no cost |
| `plant.py` | Planted cases: a photo against a recipe copy changed in code, so the answer is known exactly |
| `score.py` | Score a run against the answer key: x of n with a 95% range |
| `compare_paths.py` | The Head QA and the rules path on the same cases, photo by photo |
| `compare_sheets.py` | Recipe-reading settings compared on the fields that change decisions |
| `linking_bakeoff.py` | Two ways to link photo items to recipe foods, settled by running both |
| `carry_review.py` | Carry a reviewer's answers from one run to the next where the flag is unchanged |
| `review_dossiers.py` | One page per reviewed flag: the reviewer's answer next to what every step produced |

Each script prints its own usage with `--help`, or in its docstring.
