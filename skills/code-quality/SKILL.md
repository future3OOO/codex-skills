---
name: code-quality
description: Apply the seven quality principles when choosing the first design for production work and when reviewing or challenging a change. Production Code owns implementation and verification.
---

# Code Quality Rubric

This skill owns the seven quality principles below; `production-code` adds
execution procedure without redefining them.

Judge code the change edits or its requested operation runs through. Cite the
diff, contract and concrete proof. The Hard Production Invariants govern proof, risk and root-cause rules.

The speedup is checked, not asked for. On every task one probe runs the whole operation the change touches as its callers run it, on their workload (the project's real data at real size, the inputs callers send; never a fixture or input built to reach the changed branch), and prints `WORKFLOW_COST=<seconds>`: the time the operation itself takes, measured inside the probe after setup, over enough calls that the original takes at least 50 ms (CPU seconds; elapsed only where the cost is waiting outside the process). The pass is not complete until that time is one tenth of the original's, or one hundredth when the user asks for performance (`cost target: 100x` in the contract), correctness and preservation intact. The original is a baseline, not the target.

The cost is never a count, and a function's share of the time is never a reason: a count of one part reaches zero wherever the operation's time ends up. Count the work to find what should not exist (rows scanned, rebuilds, repeated calls, allocations) and remove each class, bottleneck after bottleneck (algorithm, data layout, write-time precomputation, zero-copy); then time the whole operation again. Only one contract line loosens the target, stating as counts the least work the result needs against what the operation does (`cost target: 3x: needs 5 row reads; does 1,500`); patch size, a broader rewrite, or avoiding a cache or schema change is not evidence. Both reviews read that line, and it opens the final report.

Reuse existing owners, never repeat work that depends only on stored data, and keep the storage footprint at most the original's. Counts stay for that floor and for assertions inside probes, at two scales (`work(k·N) / work(N) <= limit`), never as wall-clock cutoffs.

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
