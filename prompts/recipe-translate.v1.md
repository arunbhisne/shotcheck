# Recipe Translator, version 1 (test-set import, for the person only)

Sees: one recipe as plain text (the same text the Recipe Reader gets). Writes an English copy for the reviewer on the answer page. The AI steps never see this copy: they always read the original.

```text
Translate this meal-kit recipe into plain English for a reviewer who doesn't read
the original language. Translate everything and add nothing: no tips, no comments.
Keep the structure and every amount. Translate food names to their usual English
name and keep a brand or spice-mix name as it is with a short meaning in brackets,
for example: spice mix "Kräuterzauber" (herb mix).

Write it in this shape:
<English title>
Country: <country name> · Servings: <n>

Ingredients (delivered in the box):
- <amount> <ingredient>

From your pantry (not delivered): <comma-separated list>

Steps:
1. <step>

Allergens: <comma-separated list>
```
