# ADR 0003: Close-ups are checked with neutral multiple-choice questions and decoys

- Status: Accepted

## Context

A yes/no question ("is there parsley?") invites a yes. A model can also answer confidently about a close-up it can't read: too small, too blurry, or the wrong part of the plate.

## Decision

Each possible problem gets a close-up cut from the full-size original, with a margin, and a multiple-choice question:

- the options are the food, its look-alikes, "none of these" and "can't tell", in an order fixed by the photo so the same question always gets the same order;
- the question is asked twice with the options reordered;
- decoy questions on the same close-up ask about foods that are certainly not there.

A "yes" to a decoy marks that close-up as untrustworthy, and the item becomes unsure instead of flagged. Disagreeing answers get one more look, and the majority decides.

## Options considered

- **Yes/no questions.** Simple, and biased towards yes. Rejected.
- **Free-text description of the close-up.** Hard to score and to compare across runs. Rejected.
- **Neutral options with decoys** (chosen).

## Consequences

- A model that would agree with anything is caught by its own decoy answers.
- More calls per item, so a check takes minutes rather than seconds.
- Look-alike lists have to be maintained in the shared word lists.
