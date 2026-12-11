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

Cite the production caller at `file:line` in `contract.md`; if no caller exists, cite the public entry and documented defaults. Diff arguments, state, every edit branch and caller refresh/rebuild. `first`: fresh process including validation; `repeat`: warm process, distinct inputs when possible; `edit`: prove the edit applies and unchanged inputs are reused; unchanged follow-up; `stored`: owned `st_size`, excluding filesystem blocks, version-control data and another tool's store.

One `floor[STATE] Nx: COMMAND` per state: scale inside, exit 0, print one `WORKFLOW_COST=<count>` on both versions. Candidate × N ≤ original; no ceiling in code. N is the original's count over the whole-call unavoidable result work: include required validation and input processing, not output construction alone. Measure it alone in the same unit; record both in `contract.md`. Runtime: at least `10x`, `100x` on a performance request, even when the measured ratio is lower. Use minima without a measurement; `stored` starts at `1x`. Floors bind, never uncalibrated, pending or unproven. A measured possible state with no avoidable work may take `n/a[STATE]: MEASURED REASON`; otherwise missing states/multiples refuse.

Stop at flat/sublinear unused/unchanged cost dominated by unavoidable work or output; else tighten, M = original / (candidate − measured avoidable term), and repair. Minima stand. The advisor owns design over draft limits, including schema. Only authors edit their floors. Restate the requirement; absent proof removal costs more, warn and raise N tenfold (100x → 1000x). Each cost finding stays open as its state's failing floor, not a fraction, passing probe or question.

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
