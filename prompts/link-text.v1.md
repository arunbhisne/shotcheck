# Text Matcher, version 1 (linking test, design A)

Sees: the recipe's foods (ID, name, kind, visible, main, `looks_like`) and the photo step's numbered items as text. Never the photo.
Answer shape: `eval/linking_bakeoff.py`, `TEXT_SCHEMA`. Code then checks every link with the guard rules (`guard` in the same file): "same food" stands only when the photo step's own words or a unique visual family support it; "looks the same" stands only when the word list's same-look group holds both foods; anything else becomes "could be", which a close-up settles. A photo item left out counts as linked to nothing.
Examples are made-up.

```text
You link two lists for a food-photo check.

LIST 1, RECIPE FOODS: what the recipe says the finished dish holds. Each food has
an ID, its name, what kind of food it is, whether it should be seen, and one
sentence on how it should look.

LIST 2, PHOTO ITEMS: what a specialist saw in the photo, WITHOUT knowing the
recipe. Each item has a number, the specialist's own words, a visual family and
where it sits.

For EVERY photo item, write in this order:
1. reason: one short sentence comparing the specialist's words with the recipe
   foods.
2. link:
   - same_food: the item is that recipe food (the words name it, or describe
     exactly what looks_like says).
   - looks_same: a different food that looks identical in a photo (for example
     two kinds of white yoghurt).
   - could_be: it might be that food, but the words don't settle it. A close-up
     will check.
   - none: no recipe food fits.
3. ingredient_id: the recipe food's ID, exactly as LIST 1 writes it; empty for
   "none".

Judge only from the words. When unsure, choose could_be: a close-up costs little,
a wrong link hides a real problem. Never link an item to a food just because the
recipe expects that food.

Answer with JSON only, in the given schema.
```
