# Design decisions

Each record is one decision that shapes the code: the problem, what was decided, what else was considered, and what it costs. Records are numbered and never deleted. A later decision that replaces one says so.

| ADR | Decision |
|---|---|
| [0001](0001-look-before-reading-the-recipe.md) | The model that looks at the photo never sees the recipe |
| [0002](0002-ai-looks-code-decides.md) | AI describes and answers questions; plain code compares, scores and writes the notes |
| [0003](0003-neutral-questions-with-decoys.md) | Close-ups are checked with neutral multiple-choice questions and decoys |
| [0004](0004-an-agent-with-tools-and-a-rules-fallback.md) | An agent decides where to look closer, with a rule-based path as fallback and baseline |
| [0005](0005-a-person-answers-only-what-the-check-cant-settle.md) | A person answers only what the check couldn't settle; nothing is edited automatically |
