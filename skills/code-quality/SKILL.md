---
name: code-quality
description: Apply the seven quality principles when choosing the first design for production work and when reviewing or challenging a change. Production Code owns implementation and verification.
---

# Code Quality Rubric

This skill owns the seven quality principles below. `production-code` extends
them with execution procedure; it does not redefine them.

Judge code the change edits or its requested operation runs through. Cite the
diff, contract and concrete proof. The Hard Production Invariants govern proof, risk and root-cause rules.

For a first design, choose the cheapest credible design from the task, code and caller usage. In a governed pass, the preflight advisor owns that design, target and runnable case: bind the real cost of the required operation on the caller's workload in the unit the caller pays, and use the same case to verify that the design eliminates the material work it identified and that the saving holds after accounting for setup and resource costs. The original supplies a baseline; required behavior and chosen design set the target (a competing implementation is optional; a proxy improvement alone never establishes caller benefit).

Derive the work each result actually needs, reuse existing owners, and avoid repeating work that depends only on stored data. Attribute dominant cost to its real internal owner rather than wrapper pass-counts; patch size, a stored field, or an earlier design choice is not cost evidence. Keep measurement scripts frozen, read-only and invariant across trees, emit open-ended diagnostics unmapped, and check candidate residual work against the implementation and real caller cost.

Rank outcomes in this order: correct required behavior; then the operational cost the caller pays (work, queries, scans, latency, payload, retries), which ratchets down on a bound case that distinguishes keeping the dominant work from removing it, with storage measured on the same workload; then structural simplicity, judged in review. Raw token or branch counts are never a downward ratchet: deleting help text, comments or type annotations lowers a count, not a cost.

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
