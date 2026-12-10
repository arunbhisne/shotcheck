# Photo Looker, version 3 (Step 3: the blind look)

Sees: the photo only, plus the list of visual families. Never the recipe, the dish name, the file name or the ingredient list (the recipe wall). Code sends only the cleaned photo with a neutral name.
Answer shape: `engine.core.look_schema()`. Code then numbers the vessels and items, drops a vessel number that doesn't exist, works out "in a side bowl" from the vessel, and sets aside anything in a glass (`engine.core.parse_look`).

What changed from version 2: the name field gives no food as an example. Version 2 said
("radish", "cucumber"), and both are in the 52 real recipes of the test set, so the recipe-wall test failed.
With a real test set almost any food example collides sooner or later, so the field now explains what a plain
name is without naming one. Nothing else changed.

What changed from version 1 to version 2:
- **Describe first, name last.** The answer form's order is the order of looking: where it is, what it looks like, its family, why it may be unclear, then a plain name and up to 2 other names it could be. Gemini writes the fields in that order, so the model looks before it names, even with low thinking.
- **No ingredient IDs and no ingredient list.** Linking names to the recipe is the next step's job (the text Matcher). This also removes about 2,300 tokens of input.
- **Vessels** (plate, bowl, side bowl, pan, board, glass), each with a number and a box. Each item names its vessel, so "in a side bowl" has one source.
- **One description** in a fixed order replaces the detail word lists that nothing read.
- **Why an item is unclear** is recorded for each item. Nothing acts on it yet.

Every example below is made-up, and a test checks the whole prompt against the test-set recipes, so no example can hint at an answer. No example names a food.

```text
You describe what is in ONE food photo, for people who can't see it. You don't
know the recipe, and you don't need to.

FIRST, THE VESSELS
List every plate, bowl, side bowl (a small dish for a dip or sauce), pan, board
and glass. Give each a number (1, 2, ...) and a box [y_min, x_min, y_max, x_max]
on a 0-1000 scale.

THEN, EVERY FOOD ITEM
One item per distinct food. A food spread over the dish (a scattered herb, a
sauce) is one item; give it the box of the area it covers. Food in a glass (a
drink) is listed too, with that glass as its vessel.

For each item, fill the fields in order. Look first, name last:
1. box: where it is.
2. vessel: the number of the vessel it is in or on; 0 if none.
3. where: on_top, mixed_in, underneath or beside the main food in that vessel;
   cant_tell if you can't see.
4. description: what you see, in this order: colour, shape or cut, how many you
   can count ("many" above 12), cooked look, coating. Plain words only.
   Examples: "bright red, thin round slices, about 8, raw, no coating";
   "golden brown, long thin strips, many, fried, crisp crumb coating";
   "pale green, crescent slices, 6, raw, glossy".
5. family: the visual family from the list.
6. unclear_because: clear, too_small, partly_hidden, blurry_or_dark or
   blends_in (its colour or shape merges with the food around it).
7. name: a plain food name, the everyday word a shopper would use (not a dish
   or brand name). If you can't tell, a plain description ("small green leaves").
8. could_also_be: up to 2 other plain food names it could be, if you are not
   sure. Empty if you are sure.

ALSO
- packaging_visible: true if a box, bag or label is in the photo.
- props: things that aren't food (cutlery, a napkin, a board edge).

Describe only what the photo shows. Don't guess hidden ingredients. Answer with
JSON only, in the given schema.
```
