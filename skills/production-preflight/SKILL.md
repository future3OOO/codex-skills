---
name: production-preflight
description: Produce the required before-edit proof for production code changes — the authoritative contract and the probes that falsify it. Use before writing code on implementation, refactor, bug-fix, or review-comment passes.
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

One file: `.workflow-probes/contract.md`, concise prose for the advisor and reviewers who read it.
The preflight advisor writes the probes that falsify it into the same folder and records its
settled readings in its reply; a plan may reference the contract but owns no copy. Record required
outcomes, not provisional implementation choices. Keep design reasoning in the
existing advisor context. Keep ordinary local work short; transaction-sensitive
work names the full surrounding surface.

### The contract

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

State the reachable values and decision rules concisely in the contract.
Investigation is complete when each
decision's meaning is established over its reachable values or its uncertainty
is explicit. Unambiguous predicates need no additional fields or inventory.

### Unknowns

A settled choice still needing falsification is a probe to write. Unsettled readings of one
behavior are a contract line stating each with a concrete discriminating input: settle them
from authority before dependent code, or leave them visibly unsettled for the advisor, who
challenges the expectation itself against the request.

### Probes

Quote each load-bearing promise and name its responsible production Interface and real setup.
Preservation uses the original's result, including other decisions controlled by shared logic
the edit removes. New terms use the existing owner's result; use request-grounded properties
only when no owner exists. A round-trip must also establish the requested effect.

Describe concrete inputs and outcomes. Name each promise's probe, existing or to be written,
as TDD's [probe loop](../tdd/SKILL.md#required-probe-loop) builds it. No authored proof status
exists: the judge derives it. A probe is edited in place; what the contract requires changes
through `dispute`.

## Recording

Changed command formatting is not a changed contract; response prose is not execution evidence.
