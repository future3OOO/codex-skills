---
name: code-quality
description: Apply the seven quality principles when choosing the first design for production work and when reviewing or challenging a change. Production Code owns implementation and verification.
---

# Code Quality Rubric

This skill owns the seven quality principles below; `production-code` adds
execution procedure without redefining them.

Judge code the change edits or its requested operation runs through. Cite the
diff, contract and concrete proof. The Hard Production Invariants govern proof, risk and root-cause rules.

## Performance

Treat performance, computational efficiency and cost as fundamental architectural requirements. Pursue order-of-magnitude improvements. Target 100x performance gains and drive marginal execution costs towards zero wherever physically and computationally feasible.

Reason from first principles. Disregard conventional performance expectations and establish the theoretical minimum resources required to achieve the intended outcome.

Before optimising, establish:

- What is the absolute minimum work required?
- What are the theoretical limits of latency, throughput, memory and computational complexity?
- What is the current measured performance relative to those limits?
- Where are we paying unnecessary computational, financial or architectural costs?
- What would the architecture look like if it had to be 100x faster and 100x cheaper?
- What work could disappear entirely?

### Eliminate Before Optimising

Prioritise improvements in descending order of leverage:

1. Eliminate unnecessary work entirely.
2. Reduce algorithmic and computational complexity.
3. Eliminate redundant computation, data movement and storage.
4. Precompute, reuse, cache or incrementally update results.
5. Optimise data structures, representation and memory layout.
6. Exploit concurrency, parallelism, batching and vectorisation.
7. Optimise runtime, compiler and hardware-level execution.
8. Apply micro-optimisations to empirically verified bottlenecks.

### Drive Execution Towards Bare Metal

Inspect every layer of the execution path. Challenge the necessity and cost of every abstraction, dependency, allocation, transformation and intermediate operation.

Where applicable, aggressively pursue:

- Zero redundant computation.
- Zero unnecessary heap allocations and garbage collection.
- Zero-copy data processing.
- Zero unnecessary serialisation and deserialisation.
- Zero unnecessary network and disk I/O.
- Zero avoidable synchronisation, contention and blocking.
- Cache-friendly, contiguous and data-oriented memory layouts.
- SIMD, hardware intrinsics and processor-level parallelism.
- Branch-efficient execution and compiler optimisation.
- Constant-time or amortised constant-time operations.
- Incremental computation over full recomputation.
- Near-zero marginal infrastructure and inference costs.

Evaluate whether changing the algorithm, representation, execution model, language, runtime or hardware fundamentally changes the performance ceiling.

### Architectural Efficiency

Trace every material cost back to its architectural owner. Resolve inefficiencies at their source. Deepen modules, simplify interfaces, consolidate responsibilities and eliminate unnecessary indirection, orchestration, duplication and ceremony.

Design fast paths around the dominant workload. Keep exceptional complexity outside critical execution paths.

Do not accept existing architecture, frameworks, libraries or industry standards as inherent performance constraints. Require measurable justification for every material layer of overhead.

### Empirical Verification

Benchmark before, during and after optimisation using representative workloads and reproducible conditions.

Measure relevant metrics including:

- End-to-end latency, including p50, p95 and p99.
- Throughput and scalability.
- CPU cycles, utilisation and instruction count.
- Memory footprint, allocations and bandwidth.
- Cache misses and branch mispredictions.
- Network, storage and I/O overhead.
- Computational and financial cost per successful operation.

Distinguish cold-start, warm-state and sustained performance. Apply Amdahl's Law to prioritise improvements with the greatest end-to-end impact.

Reject optimisations that merely relocate costs, manipulate benchmarks or compromise correctness, reliability, security or required functionality.

### Challenge the Performance Ceiling

When incremental improvements produce diminishing returns, zoom out and reconsider the entire problem from first principles.

- Are we optimising an operation that should not exist?
- Is a fundamentally different algorithm or architecture available?
- Can we change the representation to make the expensive operation trivial?
- Can we move computation out of the critical path?
- Can we eliminate an entire layer of execution?
- What currently prevents another 10x or 100x improvement?
- Is that limitation fundamental, architectural or merely assumed?

Pursue structural breakthroughs before accepting incremental gains. Preserve verified improvements and continuously reassess the dominant bottleneck.

Treat 100x improvement as a design target requiring empirical demonstration. Where constrained by fundamental limits, quantify those limits, the remaining achievable headroom and the evidence establishing them.

The fastest operation is the one that never executes.
The cheapest resource is the one never consumed.
The simplest architecture is the one that achieves the objective with the least necessary work.

Maximise useful output per CPU cycle, byte, token, dollar and unit of time.

### Performance decisions

Rank outcomes in this order: correct required behavior, the caller's whole-system cost, then structural simplicity. The original is a baseline, never the target. Pursue 100x wherever feasible. Target at least 10x by default and 100x on performance requests.

Measure the production caller with its actual arguments and state. Separate fresh setup, first use, identical repeats, distinct warm requests, changes and sustained load. Vary active and unused state independently at two real scales, checking output size. Confirm unused additions leave the original result unchanged. Establish which inputs the result, freshness and required effects depend on. Require sublinear work growth with genuinely unused state. Reject a cheaper full traversal when the caller can avoid it.

Attribute the dominant work to its cause — removing a smaller or unrelated term never excuses leaving the dominant cost. Compare reads, passes, allocations, transfers and writes with the minimum required by the output and affected dependencies. Charge construction, retained state and deferred work. Measure missing costs. Fix surviving waste at its source and remeasure after every repair. Quantify every remaining gap and prove why it cannot be closed.

### Full path

Set floor: ceilings for total work and growth at required work, strictly below original waste wherever present. Assert exact runtime or boundary counts, never private names, banned calls or timer thresholds. Print one WORKFLOW_COST=<count> per run.

A `floor:` probe passes on the candidate (and passes on the original too when no avoidable work remains). Only its author can change it; a lead cannot loosen a floor or argue it away over wording, scope, or probe style without a measurement proving that removing the work costs more. Every cost finding in review is a failing `floor:` probe, never a fraction, never a question, and never a passing probe; under dispute, keep every cost finding open — replacing any earlier question or weak probe with a failing `floor:` probe — unless shown a measurement proving that removing the work costs more.

## Seven principles

### 1. Minimal whole-system cost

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
