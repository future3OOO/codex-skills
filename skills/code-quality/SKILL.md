---
name: code-quality
description: Apply the seven quality principles when choosing the first design for production work and when reviewing or challenging a change. Production Code owns implementation and verification.
---

# Code Quality Rubric

This skill owns the seven quality principles below; `production-code` adds
execution procedure without redefining them.

Judge code the change edits or its requested operation runs through. Cite the
diff, contract and concrete proof. The Hard Production Invariants govern proof, risk and root-cause rules.

Performance is established at preflight as exact work counts, never gated on time. Measure the calls production callers make into the changed code, in their order and number, from a fresh process (read from the packet's caller rows, never the caller's whole program), and each stage the changed code has through its real entries on real-size data: building its state, refreshing it after a small change and after none, its first call, later calls with different inputs, and what it stores (skip runtime floors where no execution path changes). An identical repeat counts only where callers repeat it, and never stands in for different inputs. The count is total execution work: use an exact whole-operation runtime counter where the runtime provides one, otherwise exact counts of work volume that grow with all the work executed, and never a sparse count that stays flat while total work grows. A count measures work and never names internal helpers or prescribes how the work is done. Measure at two sizes of the operation's own data: the data the result uses, and real data of the same kind that it does not. Three tests hold in exact counts at every stage: nothing that depends only on unchanged state is done again, in the same process or the next; data the result does not use adds no work; and for each unit of data the result uses, the work does not rise as the data grows. A binding limit comes from an explicit requirement, a measured correct alternative, or measured work the candidate can remove while keeping the result; the original's measurement alone is only the baseline — never set a ceiling as the original minus the edit's own work, and never guess a fraction of the original. A stage may end above the original only where the total of every caller sequence that runs it falls; stored size is its own line and rises only for a saving `contract.md` records. Ten times — a hundred on a performance request — is the aim at every stage. Where the original holds every test at a stage, set that stage's `floor:` ceiling at its counts so the original passes and regressions fail. Each stage prints its own `WORKFLOW_COST=<count>` (a number with an optional unit word) — nothing is timed — and `contract.md` records the chosen design and the baseline-versus-ceiling counts.

A `floor:` probe passes on the candidate (and passes on the original too when no avoidable work remains). Only its author can change it; a lead cannot loosen a floor or argue it away over wording, scope, or probe style without a measurement proving that removing the work costs more. Every cost finding in review is a failing `floor:` probe at a named stage, never a fraction, never a question, and never a passing probe; under dispute, keep every cost finding open — replacing any earlier question or weak probe with a failing `floor:` probe — unless shown a measurement proving that removing the work costs more.

Rank outcomes: correct required behavior, then the caller's operational cost (work, queries, scans, latency, payload, retries), then structural simplicity, judged in review. Deleting help text, comments or annotations lowers a count, not a cost.

## Seven principles

### 1. Minimal whole-system cost

- Does the design reach the caller's floor, leaving no avoidable work class?
- Did it remove code it made obsolete?
- Did it avoid one-off wrappers, pass-through modules, and speculative options?

### 2. No duplicated behavior

- Does equivalent behavior already have an owner to reuse or extend?
- Is each behavior implemented once?
- Is apparent consolidation genuinely shared rather than merely similar?

### 3. Direct data and control flow

- Are I/O, state transitions, and control flow explicit and traceable?
- Did the change add avoidable hops, transforms, retries, or orchestration?
- Are inputs validated once at their trust boundary?

### 4. No fake-green escape

- Does every claimed proof satisfy the canonical mock ban?
- Did the change suppress, swallow, disable, or bypass a real failure?

### 5. Cleanup discipline

- Are temporary artifacts, leaked state, obsolete branches and change-created
  dead code removed, deterministically where the change creates external state?
- Does every acquired resource (iterator, generator, handle, subscription, lock) close on every exit (return, throw, finally, cancellation), with promised rollback and atomicity proved there?
- Are no placeholders, broad catch/pass paths, or blanket suppressions left?

### 6. Consequence coverage

- Were callers, callees, adjacent consumers, no-change surfaces, and persisted
  contracts traced where the change affects them?
- For stateful edits, does proof cross the combined behavior surface, keep the original state-transition order around reset or removed items, and reach the spec's grammar boundaries beyond existing fixtures?
- Are required coupled updates included in the same change?

### 7. Simple implementation

- Is the code readable and direct rather than ceremonial?
- Are comments limited to non-obvious contracts and decisions?
- Does proof use a high-signal workflow check plus sharp invariant checks?
- Does the code use the authority that owns a semantic rule instead of reconstructing it from names, syntax, or regexes?

## Language checks

For Python, retain useful public-boundary types and report broad exception
swallowing or unjustified type ignores.

For TypeScript/JavaScript, narrow untrusted values, reject unsafe `any`, broad
casts and suppressions, and make exhaustive state handling fail closed.

## Review output

For each finding report the principle and severity, location, violated contract
or demonstrated consequence, smallest correction, and proof required. If there
are no findings, name any evidence surface that was unavailable. Syntax-only
checks do not prove consequence coverage.
