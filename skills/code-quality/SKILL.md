---
name: code-quality
description: Apply the seven quality principles when choosing the first design for production work and when reviewing or challenging a change. Production Code owns implementation and verification.
---

# Code Quality Rubric

This skill owns the seven quality principles below; `production-code` adds
execution procedure without redefining them.

Judge code the change edits or its requested operation runs through. Cite the
diff, contract and concrete proof. The Hard Production Invariants govern proof, risk and root-cause rules.

On every task, before any design or cost target, profile the whole original operation once with the runtime's profiler (`cProfile`, Node `--cpu-prof`, Go `pprof`, `perf`) on a frozen realistic caller workload: setup once, then calls at real reuse frequency, at least 50 ms. Read the busiest internal functions across the whole call path, not only edited lines; give each term its Amdahl share w_T (speedup at most 1/(1-w_T)) and derive the analytical floor: minimum rows, bytes, calls and allocations the result needs.

Remove the highest-w_T avoidable work class first: 10x structurally by default (tuning work that should not exist is a defect); when the user asks for performance, 100x, taking every surviving tier (algorithm, data layout, allocations, write-time precomputation, zero-copy) to the physical floor, bottleneck after bottleneck, correctness, preservation and footprint ceilings intact. A low-w_T or edited-branch fix never excuses the dominant cost; keeping it needs a measurement showing removal costs more (patch size, a broader rewrite, avoiding a cache or schema change is not evidence). Bind hot-loop work on that workload (calls, rows visited, allocations), never static or wrapper counts, as measured counts with a numeric remaining (0 for avoidable scans, rebuilds and repeated work), emitting storage footprint from the same command. The original is a baseline, not the target.

Each fix shifts the shares: the next bottleneck dominates while old counters stay green, so reviews read each measured case's `work.cpuSeconds` and `proxyDivergence` against the floor and final review re-profiles the candidate's whole operation; a surviving or newly dominant avoidable class is an open failure, ceiling met or not. Reuse existing owners, never repeat work that depends only on stored data, and keep measurement scripts frozen, read-only and invariant across trees, diagnostics under keys naming no item.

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
