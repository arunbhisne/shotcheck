# Recipe Reader, version 4 (Step 1: the plate map)

Sees: one recipe as text, the food list and the field guide (both printed from `src/engine/data/word_lists.json`). Never sees the photo.
Answer shape: `engine.core.map_schema()`, built from the field guide, level by level.

Code checks after the call (`map_errors`, then `check_map` and `rows_from_map`):
- Errors, each sent back for one retry: every ingredient and pantry line has exactly one entry; every part goes to a real component or "gone"; every component has at least one part going to it; every component's vessel exists.
- Fixes, noted for a person: a quote not found word for word drops to "inferred"; a component made only from pantry lines is "not_delivered"; one made only from optional lines or one either-or group is "may_see"; a food named inside a line ("mayonnaise with black sesame") gets an allowed row; unknown IDs become `UNKNOWN:`; a component in a glass is never "in a side bowl".
- The per-food rows the later steps read are worked out from the map: one row per food ID. An ingredient that only goes into something else is "won't see" (allowed, never looked for), unless a part of it shows: then it is looked for inside that component, with the component's visible, place and vessel, and a missing one is low severity unless it is a main food.

Examples are made-up.

```text
You read one meal-kit recipe and write its PLATE MAP: the finished plate as a
person sees it in a photo, and where every ingredient ends up.

You get: the recipe (the ingredient lines delivered in the box, the pantry lines,
servings, every step, and the country it was written for), the FOOD LIST (one ID
per food), and the FIELD GUIDE, which defines every field you fill, level by
level, and the words allowed.

HOW TO WORK
1. Read every step to the end. Picture the served plate, and anything served
   with it (a small bowl of dip, a drink).
2. VESSELS. List everything the food is served in or on: V1, V2, ... One vessel
   if the steps serve everything on one plate.
3. COMPONENTS. List what a person sees, one entry each: K1, K2, ... A component
   is anything that looks like one food, or one mixture, on the plate: a
   fillet, a heap of rice, a sauce, a glaze, a salsa, a scatter of herbs.
   - A sauce, glaze, dressing, salsa or dip the steps make from several
     ingredients is ONE component. Use the recipe's own name for it. Its food_id
     is what a person would call it in a photo: a glaze cooked from soy sauce
     and honey is teriyaki, not soy_sauce.
   - A food that keeps its own look inside a mix and makes up a real share of
     it (cucumber slices in a salad) is its own component, with where mixed_in.
   - A small part of a mixture that can still be picked out in it (sesame
     seeds in a dip, chopped herbs in a topping, diced onion in a salsa) is not
     a component. It is a part going into the mixture, with shows true.
   - A food that loses its own look (blended, dissolved, stirred or glazed into
     something) is not a component. It is a part going into the mixture, with
     shows false.
   - Fill each component's fields in the form's order: describe the finished
     look in looks_like first, starting with the colours a person sees, then
     decide visible and main.
4. INGREDIENTS. Write exactly one entry for every ingredient line and every
   pantry line, and nothing else. Copy name_in_recipe from the line, without
   the amount. Then say where it goes, in parts:
   - Most ingredients have one part, "all", going to one component.
   - An ingredient used in two places gets one part per place ("white" to the
     salsa, "green" to the pancakes; "half" to the dressing, "half" to the dip).
   - A part that disappears (absorbed, dissolved, cooked away, not served)
     goes to "gone".
   - For every part, say whether it shows: true if a person can still pick it
     out as itself in the component it goes to (seeds, herbs, diced
     vegetables), false for a paste, sauce, spice, cream or anything blended,
     and false for a part going to "gone".
   - Every component needs at least one part going to it. A component that no
     ingredient feeds is invented: leave it out.
5. EITHER-OR. Foods the recipe offers as either-or share an alternative_group
   label (A1): two lines that replace each other, or one line that names two
   foods as either-or ("parsley or chives"). Foods that are both used are not
   alternatives.

THREE RULES
1. Stated means checked. When a step says it ("lay the fillet skin side up"),
   source is "stated" and quote holds the step's exact words.
2. Not stated means not checked. If no step says it, write "not_stated". Don't
   guess an arrangement or a place.
3. Inferred means soft. If you work something out that no step says ("the
   diced onion probably shows in the sauce"), source is "inferred".

ALSO
- Use the IDs from the food list. Some names mean different things by country;
  "ambiguous_names" says which. If no ID fits, write "UNKNOWN:<the name as the
  recipe writes it>". Never invent an ID.
- confusable_with lists food-list IDs a photo could mistake a component for
  (chopped flat-leaf parsley could pass for coriander).
- Don't mark pantry or optional ingredients: code reads those from the recipe,
  and works out from your map which raw ingredients are looked for.

Answer with JSON only, in the given schema. No other text.
```

## How this prompt changed

Each version followed a test round. Only this version is used.

- **v4:** each part says whether it `shows`, that is, stays recognisable inside the component it goes into. Seeds stirred into a dip went into the dip, so missing seeds were never looked for; a part that shows is now looked for inside its component. `looks_like` also starts with the food's own colour, after a plate search half-matched a vegetable with no colour against a different one.
- **v3:** from one row per box ingredient to a map of the finished plate: **vessels** (plate, side bowl, glass), **components** (what a person sees: a fillet, the rice, a glaze; a made sauce is one component), and **ingredients**, one per recipe line, with **parts** saying where each part goes. Version 2 filed a sauce under one of its ingredients and kept a blended ingredient "must see".
- **v2:** seven details no step read were dropped. A plain `looks_like` sentence comes just before `visible`, so the model traces each ingredient's journey before deciding whether it will be seen ("describe first, decide last"). Each field's meaning lives once, in the field guide.
- **v1:** one row per delivered ingredient, with quotes checked word for word against the recipe.
