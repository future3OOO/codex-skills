---
name: production-preflight
description: Produce the required before-edit proof for production code changes — the authoritative contract and the Behavior Map of attacks that falsify it. Use before writing code on implementation, refactor, bug-fix, or review-comment passes.
---

# Production Preflight

Use this skill before making tracked edits on preflight-required code turns.

The [repository workflow](../repo-production-workflow/SKILL.md) owns checkout
alignment, phase order, advisor consultation and recording. Stay within the pass's
owner slice and verification scope.

Apply [Production Code's Lowest-Cost Implementation Decision](../production-code/SKILL.md#lowest-cost-implementation-decision):
name the affected Interface, existing Module and reuse path, adjacent consumers,
no-change surfaces and real test surface for the design judgment. Invoke
[codebase-design](../codebase-design/SKILL.md) before drafting when the decision is where work or data
belongs, including inside an existing Module whose public Interface stays unchanged. Deepen the existing owner; a new Module must earn
its Interface. Absorb touched shallow helpers or name a concrete blocker.

For transaction-sensitive work apply the [transaction doctrine](../production-code/references/transaction-doctrine.md).
Name the authoritative records, mutation and recovery paths, interleavings,
invariants and proof surface; an unnamed material part blocks recording.

## What To Produce

Two fields: `authoritativeContract` (concise prose for the reviewers who read it) and `behaviorMap`. `behaviorMap` is authoritative for the obligations TDD must reconcile, not for
choosing the architecture; a plan may reference it but owns no copy. Record required
outcomes, not provisional implementation choices. Keep design reasoning in the
existing advisor context. Keep ordinary local work short; transaction-sensitive
work names the full surrounding surface.

### `authoritativeContract`

State required outcomes, preservation obligations, applicable constraints and their sources.
Keep unresolved predictions visible. Preserve required outcomes rather than a proposed mechanism's intermediate
state. TDD revisits those responsibilities against the actual diff.

Before choosing an implementation or writing tests, investigate each behavioral
predicate that decides an outcome:

1. **Define the decision over its reachable values.** Inspect the actual producer
   Interfaces and trace the values reaching the deciding consumer, including
   relevant types, representations and conversions. State the deciding operation
   and how it treats those values. Task examples and convenient fixtures do not
   bound the input domain. Describing how a value is obtained, or repeating the
   predicate's label, does not define how it is judged.
2. **Challenge the rule, even when it seems conventional.** Compare it with the
   task contract and the rules used by other Modules on the same path. Could a
   supported value receive different decisions under plausible readings? Apply
   [TDD's differential proof](../tdd/tests.md#what-the-batch-must-prove): derive a
   concrete counterexample, evaluate the competing rules on it, and compare the
   outcomes. Test the proposed meaning, not an implementation chosen in advance.
3. **Resolve from governing authority or expose the uncertainty.** The authority
   must distinguish the readings. Their shared wording, your proposed consumer,
   and a runtime difference do not authorize a choice. If both readings remain
   compatible with the governing evidence, keep the choice unsettled before
   dependent code.

State the reachable values and decision rules concisely in this contract and the
existing `behaviorMap`. Investigation is complete when each
decision's meaning is established over its reachable values or its uncertainty
is explicit. Unambiguous predicates need no additional fields or inventory.

### Unknowns

A settled choice still needing falsification, or unsettled
readings of one behavior, is a pending `behaviorMap` item, not an unknown.

### `behaviorMap`

Quote each load-bearing promise in TDD's Behavior Map
and name its responsible production Interface and real setup. Preservation uses the
original's result, including other decisions controlled by shared logic the edit
removes. New terms use the existing owner's result; use request-grounded properties
only when no owner exists. A round-trip must also establish the requested effect.
The advisor's deciding work and runtime assertions supplement functional proof.

Describe concrete inputs and outcomes. Name each item's test, existing or to be written.

Record materially different readings as the owning item's `interpretations` with concrete discriminating `boundaryInputs`; settle them from authority before dependent code, or leave them visibly unsettled, which keeps TDD incomplete. The existing advisor challenges the expectation itself against the request. No authored proof status exists; the runner derives it.

Use the canonical `items` collection for both preflight creation and `record tdd-map` amendment. Edit tests in place and rerun `tdd` (or attach a case with `tdd --case`) without reconstructing an approved item; approved requirements stay locked with the advisor. The runner derives change or preservation results, freshness and completion. An empty list is appropriate only when there is no behavior claim.

## Recording

Changed command formatting is not a changed contract; response prose is not execution evidence.
