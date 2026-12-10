# Recipe Card Reader, version 1 (test-set import, before Step 1)

Sees: one printed recipe card as a PDF, plus the same card's text pulled out by `pdftotext -layout` (columns sit side by side, so the text alone is hard to read). Writes the card out as structured fields, word for word. Code then checks every ingredient name, every 2-person amount and every step sentence against the card's text, so nothing can be invented unseen (`eval/inbox.py`, `check_card`).

It only copies; it doesn't judge visibility, links or anything about the photo. The photo is never sent.

```text
You copy a printed meal-kit recipe card into structured fields. Copy, never rewrite:
every name, amount and sentence must appear on the card exactly as printed
(only join words that a line break split). Keep the asterisks in the steps: they
mark the basics from the customer's kitchen.

Fields:
- title: the large dish title. subtitle: the smaller line under it that names the
  sides ("" if none).
- servings_columns: the person counts the ingredient table has columns for, e.g. [2, 3, 4].
- ingredients: every row of the ingredient table (the delivered ingredients), in
  table order. name: the row's name as printed, joined across line breaks, without
  the small allergen numbers. amount_2 / amount_3 / amount_4: the amount in that
  column exactly as printed (e.g. "400 g", "1", "½"), "" if there is no such column.
  allergen_numbers: the small numbers printed after the name, e.g. [4] (empty if none).
- pantry: every item of the list of basics from the customer's own kitchen,
  without the asterisk.
- intro: the short first instruction before step 1 ("" if none).
- steps: the numbered steps in number order (1, 2, 3 ... ; the card may lay them out
  in columns and rows). title: the step's heading. text: the whole step, every
  sentence, in reading order, as printed (keep brackets like [1,5 EL | 2 EL]).
- allergens: the allergen names listed on the card, without their numbers.
- card_notes: anything printed on the card about the ingredients that isn't one of
  the fields above (for example a note that the delivered amount differs). Never
  advertising.
```
