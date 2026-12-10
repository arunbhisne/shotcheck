# ADR 0001: The model that looks at the photo never sees the recipe

- Status: Accepted

## Context

Vision models are suggestible. Shown a photo and told "this dish has parsley on top", a model tends to find parsley, even when the green on top is chives or nothing at all. A check that hands the model the recipe measures how well the model agrees, not what the photo shows.

## Decision

The photo is described before anything is compared. The Photo Looker sees only the photo and lists every item with a box, a plain description and a name. The recipe is read separately, from text only. The two lists meet in the Linker, and code checks every link.

Prompts that reach the photo model use no food names as examples, so a prompt can't hint at a food that happens to be in the recipe. A test checks this.

## Options considered

- **One call with photo and recipe together.** Cheapest, and the most likely to agree with the recipe. Rejected.
- **Recipe-guided questions only** ("is X there?"). Misses extra food the recipe never mentions. Rejected.
- **Blind look first, compare later** (chosen).

## Consequences

- Extra food is found even when the recipe never mentions it.
- The blind look can name a food differently from the recipe ("spring onion" against "scallion"), so linking needs its own step and its own checks.
- One more model call per photo.
