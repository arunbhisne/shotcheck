# Prompts

Every instruction a model receives, one file per prompt and version: `<name>.v<N>.md`.

- Only the text inside the ```` ```text ```` block is sent. Everything around it is notes for people: what the prompt sees, what it returns, and what changed from the previous version.
- Old versions stay. The engine names the version it uses, and answers are cached per exact prompt text, so changing a prompt means a new file and a new version number.
- Examples inside prompts are made-up. Prompts that reach the photo model contain no food names as examples, so they can't hint at the recipe (see [ADR 0001](../docs/decisions/0001-look-before-reading-the-recipe.md)).

| Prompt | Step | Sees |
|---|---|---|
| `recipe-reader` | Recipe Reader: the journey sheet | Recipe text |
| `recipe-paste`, `recipe-card-reader` | Turn a pasted recipe or a recipe card into the engine's recipe format | Text, or a card image |
| `recipe-translate` | An English copy of a recipe for the reviewer; no check ever reads it | Recipe text |
| `photo-looker` | Photo Looker: the blind look | The photo only |
| `link-text` | Linker: photo items to recipe foods | Text only, never the photo |
| `link-look` | An alternative linker, tried in an experiment and not used | The photo and a shuffled list of food names |
| `zoom-ask` | The close-up question | The full photo with the area outlined, and the close-up |
| `zoom-decoy`, `zoom-presence` | Decoy questions, and the tile-by-tile plate search | A close-up |
| `head-qa` | The Head QA agent | Tool results only, never the photo |
