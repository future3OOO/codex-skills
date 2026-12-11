---
name: code-quality
description: Apply the seven quality principles when choosing the first design for production work and when reviewing or challenging a change. Production Code owns implementation and verification.
---

# Code Quality Rubric

This skill owns the seven quality principles below; `production-code` adds
execution procedure without redefining them.

Judge code the change edits or its requested operation runs through. Cite the
diff, contract and concrete proof. The Hard Production Invariants govern proof, risk and root-cause rules.

Performance is established at preflight as exact work counts, never gated on a timer. The original is a baseline, never the target. Measure the operation as its production callers run it: their entry, arguments and state, from a fresh process. Attribute the dominant work to its cause — removing a smaller or unrelated term never excuses leaving the dominant cost. On every task, the preflight advisor measures the whole operation once on real-size inputs at two scales (scaling both active input content and any unused state) using exact runtime/tooling or boundary counters (profiler calls/ops, allocations, store/content reads, storage footprint; never private helper names or banning specific library calls so any fast design passes), separating one-time setup from hot distinct-input calls after warmup (no input-keyed cache). Identify every avoidable work class — repeated store/content reads on unchanged state (allow a constant-cost freshness check), work growing with unused data (require sublinear growth with modest margin), extra full-input passes or rescans, and per-item/intermediate allocations — and unless nothing avoidable remains, set `floor:` ceilings on total work and scaling strictly below the original's waste at the minimum work/allocations the output needs (printing `WORKFLOW_COST=<count>`).

Cost is counted in each of the four states a caller pays for the changed operation, and every floor declares one with the multiple it must meet, `floor[STATE] Nx: COMMAND`, one compact command per state with any scaling run inside the probe: `first`, the first call in a fresh process, including any refresh or validation the caller runs on every call (never hidden in setup); `repeat`, later calls in one process on distinct inputs, wherever the public interface allows them; `edit`, the first call after one stored input changes, verifying that the edit takes effect and unchanged inputs are reused, and the next call with nothing changed since; `stored`, the exact logical bytes (`st_size`) of the store the change writes, never filesystem blocks, version-control data or another tool's own store. The probe asserts no ceiling: it prints its count on both versions, and the workflow passes it when the candidate's count times N is at most the original's. N is the original's count over the state's measured irreducible minimum: at least `10x` by default and `100x` on a performance request wherever that measurement allows; `stored` takes `1x`, and any other state below `10x` has its irreducible operation and measured count recorded in `contract.md`. A state that cannot occur takes `n/a[STATE]: MEASURED REASON` instead; the workflow refuses a manifest that leaves a state with neither, or holds a floor without its state and multiple.

A `floor[STATE] Nx:` probe exits 0 and prints its count on both versions (at `1x`, where no avoidable work remains, it guards against regression). Only its author can change it; a lead cannot loosen a floor or argue it away over wording, scope, or probe style without a measurement proving that removing the work costs more. Every cost finding in review is a failing `floor[STATE] Nx:` probe, which takes its state's line, never a fraction, never a question, and never a passing probe; under dispute, keep every cost finding open — replacing any earlier question or weak probe with a failing `floor[STATE] Nx:` probe — unless shown a measurement proving that removing the work costs more. Aim for at least ten times faster by default, and a hundred times on a performance request.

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
