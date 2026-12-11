---
name: code-quality
description: Quality principles; Production Code executes.
---

# Code Quality Rubric

Judge changed and requested paths. Cite diff, contract and proof.
Hard Production Invariants govern proof, risk and root cause.

## Cost floor


Performance is established at preflight as exact work counts, never gated on a timer. The original is a baseline, never the target. Measure the operation as its production callers run it: their entry, arguments and state, from a fresh process. Attribute the dominant work to its cause — removing a smaller or unrelated term never excuses leaving the dominant cost. On every task, the preflight advisor measures the whole operation once on real-size inputs at two scales (scaling both active input content and any unused state) using exact runtime/tooling or boundary counters (profiler calls/ops, allocations, store/content reads, storage footprint; never private helper names or banning specific library calls so any fast design passes), separating one-time setup from hot distinct-input calls after warmup (no input-keyed cache). Identify every avoidable work class — repeated store/content reads on unchanged state (allow a constant-cost freshness check), work growing with unused data (require sublinear growth with modest margin), extra full-input passes or rescans, and per-item/intermediate allocations — and unless nothing avoidable remains, set `floor:` ceilings on total work and scaling strictly below the original's waste at the minimum work/allocations the output needs (printing `WORKFLOW_COST=<count>`).

Cite the production caller at `file:line` in `contract.md`; with no caller, the public entry and documented defaults. Diff arguments/state, every edit branch and caller refresh/rebuild; absent axes take `n/a`.
`first`: first fresh-process call including validation; `repeat`: warm distinct inputs when possible; `edit`: edit applies, unchanged inputs are reused, then unchanged follow-up; `stored`: owned regular-file `st_size`, not filesystem blocks, version-control data or another tool's store.

One `floor[STATE] Nx: COMMAND` per state (scale inside): exit zero, print one
`WORKFLOW_COST=<count>` per version; candidate × N ≤ original. Here `floor:`
is tagged, without probe ceilings.
`N is the original's count over the whole-call unavoidable result work`: include
required validation and input processing, not output construction alone.
Measure N alone in the same unit; record both counts in `contract.md`.
Defaults without a measurement: at least `10x`, `100x` on a performance request,
even when the measured ratio is lower; `stored`: `1x`. If unavoidable work rules
out the minimum, the manifest line stays `floor[STATE] MINx`; record
`Minimum exception: STATE ACHIEVABLE x (MIN Nx, MAX ratio)` and enforce `ACHIEVABLE`.
Floors bind, never pending or unproven. A measured possible state without avoidable
work may use `n/a[STATE]: MEASURED REASON`. Missing states/multiples refuse.
No original entry: `New entry: WHOLE ENTRY` in `contract.md`; retain all floors,
measure the candidate per state plus stored size.

Stop at flat/sublinear unused/unchanged with unavoidable work/output dominant; otherwise set
`M = original / (candidate - measured avoidable term)` (zero denominator: `M = original + 1`) and repair. Minima remain.
The advisor owns design over draft limits/schema. Only authors edit
floors. An unmeasured dispute warns and raises N tenfold (`100x → 1000x`);
ordinary unmeasured preflight stays at the minimum. Cost findings stay open as
their state's failing floor, not fractions, passing probes or questions.

Rank behavior, operational cost, then simplicity.
Deleting help, comments or annotations lowers bytes, not work.

## Principles

1. **Minimal whole-system cost.** Reach the floor, leave no avoidable work;
   remove obsolete code; avoid one-off wrappers and speculative options.
2. **No duplicate behavior.** Reuse the owner; implement behavior once;
   consolidate only genuinely shared logic.
3. **Direct flow.** Explicit I/O, transitions and control; no avoidable hops,
   transforms or retries. Validate untrusted input once at its boundary.
4. **No fake green.** Obey the real-Seam mock ban; never suppress, swallow,
   disable or bypass a demonstrated failure.
5. **Cleanup.** Remove temporary state, obsolete branches and new dead code.
   Close resources on every exit; name transferred receivers. Prove rollback and
   atomicity. No placeholders or broad catches.
6. **Consequence coverage.** Trace callers, callees, consumers and persisted
   contracts. Cross coupled states, allow corrected transition order, reach
   grammar boundaries, and include coupled updates.
7. **Simple implementation.** Direct code, scarce comments, high-signal proof.
   Use semantic owners, not reconstructed names, syntax or regexes.

## Languages and output

Python: retain useful boundary types; report broad exception swallowing and
unjustified type ignores. TypeScript/JavaScript: narrow untrusted values; reject
unsafe `any`, casts and suppressions; fail closed on state.

Findings: principle, severity, location, contract/consequence,
smallest correction, proof. If clean, name unavailable evidence; syntax alone
cannot prove consequence coverage.
