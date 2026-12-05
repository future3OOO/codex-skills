---
name: code-quality
description: Apply the seven quality principles when choosing the first design for production work and when reviewing or challenging a change. Production Code owns implementation and verification.
---

# Code Quality Rubric

This skill owns the seven quality principles below. `production-code` extends
them with execution procedure; it does not redefine them.

Judge code the change edits or its requested operation runs through. Cite the
diff, contract and concrete proof. The Hard Production Invariants govern proof, risk and root-cause rules.

For a first design, run the original production operation under its profiler on a representative runnable workload, once: in a governed pass the preflight advisor binds the user-visible objective, workload, and correctness/resource constraints—asking *Would this case catch an implementation that still does the dominant avoidable work we measured?*—which the lead implements against and reuses. Run cheap real benchmarks directly; when using a proxy, check at meaningful milestones that it ranks candidate changes consistently with the real end-to-end benchmark above measurement noise (a falling counter with flat end-to-end performance is a reason to revisit the optimization). Local probes may aid iteration, but cannot authorize dropping a required field or job. For Python, use `cProfile` on the call and read the busiest internal functions in `pstats`. Follow the expensive operation to every caller that repeats it on this workload. Derive each remaining target from the operation's lower bound or a measured alternative accounting for setup and reuse; if retaining the work is cheaper, record that measurement in the existing decision.

Derive the information and work each result actually needs, find where existing owners already provide it, and do work that depends only on stored data once where the data is stored rather than on each read. Attribute the dominant work to its term—removing a smaller or unrelated term never excuses leaving the dominant cost. Measure real internal work inside existing machinery and collaborators, never wrapper pass-counts. Name the smallest owning edit that removes each material avoidable term before dismissing it, and keep a material cost only with a measurement showing removing it costs more; patch size, "broader rewrite", a stored field, a schema version, or an earlier design choice are not cost evidence.

Apply three measurement and review rules uniformly across languages and tasks:

- **Frozen, invariant measurement:** Freeze the workload when the cost probe is first built (never walk an unfrozen checkout whose files change during implementation) and measure real work at invariant operation boundaries (never counters keyed to an original statement spelling, source line, or removed helper). Keep measurement scripts read-only (in-memory or `TMPDIR` only).
- **Ceilings match the cheapest justified design:** For an existing implementation, start persistent storage or resource-footprint ceilings at most at the measured original footprint on the same workload and aim smaller (lower whenever bloat can be eliminated); any increase above original requires an evidenced appeal after simplifying rather than upfront growth discretion. Bind only repeatable requirement ceilings; emit open-ended or noisy total-work profiler readings as unmapped diagnostics unless the task specifically requires enforcing them.
- **Candidate residual-work check:** Green pre-named counters never excuse uneliminated duplicate work on the candidate (such as repeating work an earlier pass, cache, or lookup structure already performed); verify residual hot-path work against the candidate's implementation and total-work diagnostics.

## Seven principles

### 1. Minimal whole-system cost

- Does the design minimize whole-system cost at fixed required behavior, including runtime and resources, even for a functional-only request?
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

- Are temporary artifacts, leaked state, obsolete branches, and
  change-created dead code removed?
- Is cleanup deterministic where the change creates external or temporary state?
- If an Interface promises cleanup, rollback, or atomicity around caller-controlled work, is it proved for success, ordinary failure, and supported interruption/cancellation paths?
- Are no placeholders, broad catch/pass paths, or blanket suppressions left?

### 6. Consequence coverage

- Were callers, callees, adjacent consumers, no-change surfaces, and persisted
  contracts traced where the change affects them?
- For stateful edits, does proof cross the combined behavior surface?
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
