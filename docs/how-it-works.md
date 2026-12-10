# How it works

ShotCheck answers one question: **does this photo show what this recipe puts on the plate?**

It splits that question into many small ones, because a vision model asked "does this photo match this recipe?" in one go tends to agree with whatever the recipe says. Each small question is asked where the answer can be checked, and every decision that can be made by plain code is made by plain code.

The example below is made-up: a rice bowl with carrots and lentils whose recipe dropped a parsley garnish after the photo was taken.

---

## Two walls

The design rests on two separations, enforced in code:

- **The recipe wall.** The model that looks at the photo never sees the recipe. It describes what is there, and only later is that description compared with what should be there. ([ADR 0001](decisions/0001-look-before-reading-the-recipe.md))
- **The photo wall.** The Head QA agent, which decides where to look closer, never sees the photo. It works only from what its tools report, so every conclusion it reaches rests on an answer that is saved and can be checked. ([ADR 0004](decisions/0004-an-agent-with-tools-and-a-rules-fallback.md))

## The steps

| Step | What happens | AI or code |
|---|---|---|
| 1. Recipe Reader | Turns the recipe text into a **journey sheet**: for every ingredient, whether it should be visible on the finished plate, in what form, and where. | AI on text, checked by code |
| 2. Prepare the photo | Gives the photo a neutral file name and strips its metadata, so no edit note in a file name can reach a model. | Code |
| 3. Photo Looker | Lists every item in the photo, with a box around each, without seeing the recipe. | AI on the photo only |
| 4. Linker | Links photo items to recipe foods, then code keeps a link only when the words on both sides support it. What is left over becomes the **watch list**: possible extras and possible missing foods. | AI on text, checked by code |
| 5. Investigate | For each watched item: a close-up and a neutral multiple-choice question, asked twice with the options reordered, alongside decoy questions. A food that may be missing gets a **plate search**, tile by tile. | AI, one question at a time |
| 6. Second opinion | Only for answers that disagree or are unclear: one more look, and the majority decides. | AI |
| 7. Rule Keeper | Turns verdicts into flags, with a severity and a plain note for the photo team. | Code, no AI |
| 8. Result | Clear problems become fixes. What the check couldn't settle becomes a question for a person. | A person |
| 9. Measure | Flags are scored against an answer key. See [evaluation.md](evaluation.md). | Code |

### Questions that can be wrong in a visible way

A close-up question never asks "is there parsley?". It asks "which of these is in the picture?" and lists the food, look-alikes and "none of these" or "can't tell". Decoy questions ask about foods that are certainly absent. A "yes" to a decoy means the answers on that close-up can't be trusted, and the item becomes unsure instead of flagged. ([ADR 0003](decisions/0003-neutral-questions-with-decoys.md))

### Two paths, one chooser

Steps 5 and 6 run twice, on the same saved answers where they overlap:

- **The Head QA path.** An agent in n8n receives the case, starts it, and uses nine tools (`start_case`, `get_sheet_diff`, `lookup_ingredient`, `add_focus_item`, `zoom_check`, `hunt`, `second_opinion`, `settle`, `submit_verdicts`). Its budget of calls, close-ups and seconds grows with the watch list. A check that can't finish before the time limit is refused.
- **The rules path.** The same job done by fixed rules: one check per watched item. It is the fallback, and the baseline the agent is measured against.

A **verdict check** reads the Head QA's submission: every watched item needs a verdict, and every verdict must rest on evidence its tools actually saved. A rejected submission gets one chance to be fixed. If the agent fails, times out or never submits, the rules path's verdicts are used, and the result says why. An item the Head QA never got to takes the rules path's checked answer instead of "unsure, not looked at".

### Severity and notes, in code

Severity is a lookup, not a judgement call by a model. For an extra food: in a side bowl, an allergen, or a different main food (protein or starch) is high; an extra vegetable, sauce, dairy or fruit is medium; any other garnish or seasoning is low. The note for the photo team is written from the sheet and the verdict, for example: "Remove the parsley from the top of the dish. The recipe doesn't have it." When one food appears in several places, it stays one flag, and the note names every place. ([ADR 0002](decisions/0002-ai-looks-code-decides.md))

## The trace

Every step writes to a per-photo timeline (`trace.jsonl`): each AI call with its question and raw answer, each check, each decision, and who made it. The review page and `python -m engine trace` follow any flag back to the answers it stands on.

## The result page

The New check page shows each step while it runs, then a **photo map**: the photo with a numbered pin on every finding, one line per finding beside it, and the details in the same card. Questions for a person come first. A person can approve or reject each question and report a mistake on any fix; answers are saved. On the review page, a flag a person rejected is never shown again for the same photo and recipe. ([ADR 0005](decisions/0005-a-person-answers-only-what-the-check-cant-settle.md))

## Where the code is

| Step | Module |
|---|---|
| 1 to 4 | [`src/engine/core.py`](../src/engine/core.py) |
| 5, 6 | [`src/engine/investigate.py`](../src/engine/investigate.py), [`questions.py`](../src/engine/questions.py) |
| The Head QA's tools, budget, verdict check | [`src/engine/head_qa_tools.py`](../src/engine/head_qa_tools.py) |
| The rules path | [`src/engine/fixed_path.py`](../src/engine/fixed_path.py) |
| 7 | [`src/engine/rules.py`](../src/engine/rules.py) |
| The trace | [`src/engine/trace.py`](../src/engine/trace.py) |
| The API and the pages | [`src/engine/api.py`](../src/engine/api.py), [`live.py`](../src/engine/live.py), [`web/`](../web/) |
