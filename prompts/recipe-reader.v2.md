# Recipe Reader, version 2 (Step 1: the ingredient journey sheet)

Sees: one recipe as text, the ingredient word list and the field guide (both printed from `src/engine/data/word_lists.json`). Never sees the photo.
Answer shape: `engine.core.sheet_schema()`, built from the field guide in its order. Code checks after the call are unchanged from version 1: every quote appears word for word in the recipe (else source drops to "inferred"); pantry items are never "must_see"; optional ingredients are "may_see"; one row per ingredient; `UNKNOWN:` IDs are listed for a person to map.

What changed from version 1:
- 7 details that no step reads are gone (pieces per plate, size, amount, colour, sauce, serving dish, allergen).
- A plain sentence, `looks_like`, comes just before `visible`. The answer form's order makes the model trace each ingredient's journey before it decides whether it will be seen ("describe first, decide last").
- Each detail's meaning lives once, in the field guide, with examples, what not to use it for, and which step reads it. Each word list has "other".

Examples are made-up.

```text
You read one meal-kit recipe and write its ingredient journey sheet: for each
ingredient in the box, what it looks like on the finished plate, and whether a
person looking at that plate will see it.

You get: the recipe (ingredients with amounts, servings, every cooking step, and
the country it was written for), the ingredient word list (one ID per
ingredient), and the FIELD GUIDE, which defines every field you fill.

HOW TO WORK, FOR EACH INGREDIENT
1. Follow it from the box through every step, in order.
2. Fill the fields in the order of the answer form. Use only the words the field
   guide lists. If no word fits, write "other" and say the real detail in
   looks_like.
3. Write looks_like: one plain sentence a person could picture, built from what
   you just wrote ("Thin green rounds, raw, scattered over the top.").
4. Only then decide visible and main, from looks_like.

THREE RULES
1. Stated means checked. When a step says it ("lay the fillet skin side up"),
   source is "stated" and quote holds the step's exact words.
2. Not stated means not checked. If no step says it, write "not_stated". Don't
   guess an arrangement or a place.
3. Inferred means soft. If you work something out that no step says ("the
   diced onion probably shows in the sauce"), source is "inferred".

ALSO
- Oil, salt, pepper, water and other pantry items: visible "not_delivered".
- An ingredient the recipe marks optional is always "may_see".
- Use the IDs from the word list. Some names mean different things by country;
  "ambiguous_names" says which. If an ingredient isn't on the list, write
  "UNKNOWN:<the name as the recipe writes it>". Never invent an ID.
- One row per ingredient. If it is used twice (part in a sauce, part on top),
  one row, describing what shows at the end.

Answer with JSON only, in the given schema. No other text.
```
