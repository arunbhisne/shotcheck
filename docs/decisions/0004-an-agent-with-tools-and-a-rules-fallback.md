# ADR 0004: An agent decides where to look closer, with a rule-based path as fallback and baseline

- Status: Accepted

## Context

Some photos need one close-up per item. Others need a search across the whole plate, a second look at a disagreement, or attention on what a recipe change touched. Fixed rules handle the common case; an agent can adapt to the case at hand. Agents also fail in ways rules don't: loops, timeouts, verdicts with nothing behind them.

## Decision

The Head QA, an agent in n8n, receives each case and investigates it with nine tools served by the engine (`GET /tools/schema` is the single source of their definitions). It never sees the photo; it works only from what its tools return, and every answer they return is saved as evidence.

- **Budget:** tool calls, close-ups, second opinions and seconds, sized from the watch list, with a floor and a cap. A tool refuses work that can't finish in the time left.
- **Verdict check:** every verdict must cite saved evidence; a rejected submission gets one chance to be fixed.
- **Fallback:** the rules path runs the same job from the same answer cache. If the agent fails, its verdicts are replaced; if it skipped an item, that item takes the rules path's answer.

## Options considered

- **Rules only.** Predictable, but can't adapt. Kept as fallback and baseline.
- **Agent only.** Adapts, but a failed run leaves a photo unchecked. Rejected.
- **Agent with tools, budget, verdict check and rules fallback** (chosen).

## Consequences

- Every photo gets an answer, and the result says which path produced it.
- The agent is measured against the rules path on the same cases, so its value is a number, not a belief.
- Two paths to maintain, sharing one set of tools.
