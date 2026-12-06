---
name: code-quality
description: Apply the seven quality principles when choosing the first design for production work and when reviewing or challenging a change. Production Code owns implementation and verification.
---

# Code Quality Rubric

This skill owns the seven quality principles below; `production-code` adds
execution procedure without redefining them.

Judge code the change edits or its requested operation runs through. Cite the
diff, contract and concrete proof. The Hard Production Invariants govern proof, risk and root-cause rules.

For every first design, functional ones included, start from the physical floor of what the caller needs (work, latency, allocations, footprint) and remove whole classes of avoidable work, 10x structurally, before tuning any; tuning work that should not exist is a defect. In a governed pass the preflight advisor owns the design, target and runnable case, binding the caller's real cost in the unit it pays as measured counts with a numeric remaining. The original is a baseline, not the target; a proxy improvement alone never establishes caller benefit.

Derive the work each result needs, reuse existing owners, and never repeat work that depends only on stored data. Attribute dominant cost to its real internal owner rather than wrapper pass-counts; patch size, a stored field, or an earlier design choice is not cost evidence. Keep measurement scripts frozen, read-only and invariant across trees, with diagnostics under keys naming no item. Avoidable work left between candidate and floor is an open failure, ceiling met or not.

Rank outcomes: correct required behavior; then the caller's operational cost (work, queries, scans, latency, payload, retries), ratcheting down on a bound case that distinguishes keeping the dominant work from removing it, with storage measured on the same workload; then structural simplicity, judged in review. Raw token or branch counts never ratchet: deleting help text, comments or annotations lowers a count, not a cost.

## Seven principles

### 1. Minimal whole-system cost

- Does the design reach the caller's floor at fixed required behavior, leaving no avoidable work class?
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
- Are failures corrected at their source rather than muted?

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

For Python, retain useful public-boundary types, validate external input at the
boundary, and report broad exception swallowing or unjustified type ignores.

For TypeScript/JavaScript, narrow untrusted values, reject unsafe `any`, broad
casts and suppressions, and make exhaustive state handling fail closed.

## Review output

For each finding report the principle and severity, location, violated contract
or demonstrated consequence, smallest correction, and proof required. If there
are no findings, name any evidence surface that was unavailable. Syntax-only
checks do not prove consequence coverage.
