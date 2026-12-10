# ADR 0005: A person answers only what the check couldn't settle; nothing is edited automatically

- Status: Accepted. Replaces the first version's rule that a person decides every flag.

## Context

The first version sent every flag to a person. Reviewers then spent their time confirming flags the evidence already settled, and the useful questions were buried among them. Editing photos automatically was never an option: a wrong edit reaches customers.

## Decision

- Flags the evidence settles go straight to the photo team as fixes, with a note.
- Items the check couldn't settle (unclear close-ups, a tool failure, a food the photo can't show) become questions for a person, shown first.
- A person can report a mistake on any fix. The report takes it off the edit list and is saved.
- ShotCheck never changes a photo.

## Options considered

- **A person decides every flag.** Safe, and slow; attention goes to the easy cases. Replaced.
- **Fully automatic, including edits.** Fast, and a wrong edit is public. Rejected.
- **A person answers what the check couldn't settle** (chosen).

## Consequences

- Review time goes to the cases that need a person.
- Wrong fixes reach the photo team unless someone reports them. Reports are saved with the flag, so they can be traced back to the step that went wrong.
