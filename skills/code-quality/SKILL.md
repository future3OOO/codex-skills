---
name: code-quality
description: Apply the seven quality principles when choosing the first design for production work and when reviewing or challenging a change. Production Code owns implementation and verification.
---

# Code Quality Rubric

This skill defines the seven principles; `production-code` adds execution procedure.

Judge code the change edits or its requested operation runs through. Cite the
diff, contract and concrete proof. The Hard Production Invariants govern proof, risk and root-cause rules.

At preflight count work, never gate on time. The original is a baseline, not a target. Measure the production entry, arguments and state from a fresh process. Trace the dominant cost; removing lesser costs cannot excuse it. On every task the preflight advisor measures the whole operation once at two real-size scales using exact runtime/tooling or boundary counters (profiler calls/ops, allocations, store/content reads, storage footprint; never private helper names or banning specific library calls so any fast design passes), scaling active content and unused state where they exist and recording a measured dimension as not applicable when they do not. Separate one-time setup from hot distinct-input calls after warmup (no input-keyed cache). Identify every avoidable work class — repeated store/content reads on unchanged state (allow a constant-cost freshness check), work growing with unused data (require sublinear growth with modest margin), extra full-input passes or rescans, and per-item/intermediate allocations — and unless nothing avoidable remains, set `floor:` ceilings on total work and scaling strictly below the original's waste at the minimum work/allocations the output needs (printing `WORKFLOW_COST=<count>`).

Cite the production caller at `file:line` in `contract.md`; if no caller exists, cite the public entry and documented defaults. Diff arguments, state, every edit branch and caller refresh/rebuild. `first`: fresh process including validation; `repeat`: warm process, distinct inputs when possible; `edit`: prove the edit applies and unchanged inputs are reused; unchanged follow-up; `stored`: owned `st_size`, excluding filesystem blocks, version-control data and another tool's store.

One `floor[STATE] Nx: COMMAND` per state: scale inside, exit 0, print one `WORKFLOW_COST=<count>` on both versions. Candidate × N ≤ original; no ceiling in code. N is the original's count over the whole-call unavoidable result work: include required validation and input processing, not output construction alone. Measure it alone in the same unit; record both in `contract.md`. Runtime: at least `10x`, `100x` on a performance request, even when the measured ratio is lower. Use minima without a measurement; `stored` starts at `1x`. When measured unavoidable work makes a required minimum impossible, keep it in `contract.md` and use `n/a[STATE]: MEASURED MIN N, MAX ratio`; otherwise record floors. Floors bind, never pending or unproven. A measured possible state with no avoidable work may also take `n/a[STATE]: MEASURED REASON`; missing states/multiples refuse.

Stop at flat/sublinear unused/unchanged cost dominated by unavoidable work or output; else tighten, M = original / (candidate − measured avoidable term), and repair. Minima stand. The advisor owns design over draft limits, including schema. Only authors edit their floors. An unmeasured dispute warns and raises N tenfold (100x → 1000x); ordinary unmeasured preflight stays at the minimum. Each cost finding stays open as its state's failing floor, not a fraction, passing probe or question.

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
- Do retained resources (iterator, generator, handle, subscription, lock) close on every exit, and transferred resources name and bind the receiving owner, with rollback and atomicity proved?
- Are no placeholders, broad catch/pass paths, or blanket suppressions left?

### 6. Consequence coverage

- Were callers, callees, adjacent consumers, no-change surfaces, and persisted
  contracts traced where the change affects them?
- For stateful edits, does proof cross the combined behavior surface and assert specified observable transition behavior, allowing an incorrect original order to be repaired; does it reach the spec's grammar boundaries beyond existing fixtures?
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
