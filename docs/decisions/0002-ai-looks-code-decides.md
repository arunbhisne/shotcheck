# ADR 0002: AI describes and answers questions; plain code compares, scores and writes the notes

- Status: Accepted

## Context

A flag has consequences: a photo gets re-edited or re-shot. If a model decides the severity or writes the note, the same photo can get a different answer on a different day, and nobody can say why.

## Decision

Models are used where only a model can do the job: reading free-text recipes, describing a photo, answering a question about a close-up. Everything after that is plain, tested code:

- the comparison that turns two lists into possible problems;
- the verdict for each watched item, from the saved answers;
- severity, from a lookup table (side bowl, allergen, main food, vegetable, garnish);
- the note for the photo team, from the recipe sheet and the verdict.

## Options considered

- **Ask the model for severity and a note.** Flexible wording, but not repeatable and not testable. Rejected.
- **Rules after the model** (chosen).

## Consequences

- The same evidence always gives the same flag, severity and note, and each rule has a test.
- New kinds of problem need a rule, not a prompt change.
- Notes are plain rather than eloquent.
