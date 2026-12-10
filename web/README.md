# Pages

Three local pages, served by the engine at `http://127.0.0.1:8787`. Plain HTML, CSS and JavaScript, no build step. The engine reads each file on every request, so an edit shows on reload.

| Page | Route | For |
|---|---|---|
| `live.html` | `/` and `/checks/{id}` | **New check.** Paste a recipe, add a photo, watch each step run, then read the result as a photo map: a numbered pin on every finding, questions for a person first, notes ready to copy for the photo team. |
| `review.html` | `/review` | **Review.** Every flag of a run with its close-up, the recipe line, the reason and the trace behind it. A reviewer approves or rejects each one. |
| `answer.html` | `/answer` | **Answer key.** A person records, for each test photo, what is extra or missing, before seeing anything the check produced. |

The pages talk only to the engine's JSON API (`/api/...`), defined in [`src/engine/api.py`](../src/engine/api.py).
