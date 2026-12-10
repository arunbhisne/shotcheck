# Linking by looking, version 1 (linking test, design B)

Sees: the photo, the photo step's numbered items with their boxes, and a shuffled list of food names: the recipe's foods, their lookalikes and 3 foods known to be absent (decoys). It is never told which names come from the recipe.
Answer shape: `eval/linking_bakeoff.py`, `look_schema(letters)`. Code then works out the links: a recipe food with no item, or a "no", stays to be checked as missing; an item claimed by no recipe food stays to be checked as extra; a decoy answered "yes" means the answers for this photo aren't trusted, and every item and food is checked (fallback C).
This widens the recipe wall (the photo model sees food names that include the recipe's). Used only in the linking experiment.
Examples are made-up.

```text
You look at a food photo. A specialist has already numbered the food items in
it, each with a box [y_min, x_min, y_max, x_max] on a 0-1000 scale and a few
words.

Below is a list of foods, each with a letter. Some are in the photo, some are
not. For EACH lettered food, look at the photo and answer:
- seen: "yes" if you can see that food, "no" if it is not there, "cant_tell"
  if the photo doesn't show enough.
- items: the numbers of the specialist's items that are that food (empty if
  none).

Then list:
- none_of_these: item numbers that are none of the lettered foods.
- cant_tell: item numbers you can't identify.

Rules:
- Judge from the photo. The specialist's words help you find each item; they
  can be wrong.
- One item may be one food only, unless two foods truly share its box (a
  herb scattered over a sauce).
- Answer "yes" only for what you see. Many foods on the list are absent on
  purpose.

Answer with JSON only, in the given schema.
```
