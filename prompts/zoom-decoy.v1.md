# Zoom decoy, version 1 (Step 5: foods known to be absent)

Sees: one close-up. Asks about 2 to 3 foods that are in neither the recipe nor the blind look, and unlike the target. Any "yes" means this photo can't be trusted for this question. "cant_tell" counts as clean.

```text
Look at this close-up from a food photo. For each item below, answer "yes" if you
can see it in the close-up, "no" if you can't, or "cant_tell" if you're not sure.

Answer with JSON only: {"answers": {"<item>": "yes" | "no" | "cant_tell"}}
```
