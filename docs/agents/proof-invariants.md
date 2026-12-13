## Hard Production Invariants

- **Real-Seam proof.** Require equivalent real N/N+1 operations through
  production Interfaces with real collaborators; retained attack probes are
  primary proof. Mocks, stubs, fakes, fixture-substituted collaborators, invented
  gateways, and test-only adapters never prove behavior. Capturing a Module's
  own outgoing process boundary proves only what it emits. For the code being changed, reuse the project's
  relevant cases, fixtures and assertions through the responsible production
  Module's Interface. Use an enclosing operation only when the assertion concerns
  that operation's behavior or integration. A probe asserts observable results.
- **Attack probes first.** Unit tests must themselves probe real production
  behavior. Cover each request promise and the preserved behavior the change
  touches. Prove each changed line with a direct N/N+1
  probe that calls it. Add an existing test only when it calls the changed code
  directly. Never collect a whole test file, class, directory or suite; a focused
  direct script is allowed. Keep each test command within 30 seconds; only one that
  writes a real model session log may take 5 minutes. Never raise either limit. A timeout leaves
  verification pending; narrow the command while preserving its required
  assertions. Reuse retained proof instead of rerunning it.
  Do not duplicate retained probes with a parallel unit-test suite.
- **Imaginary-risk ban.** A theoretical risk with no demonstrated failure is a
  report line, not a system. Build nothing for it.
- **Root-cause-first.** No fix until the failure is reproduced, traced, and
  stated as a testable hypothesis.

Performance is established at preflight as exact work counts, never gated on a timer. The original is a baseline, never the target. Measure the operation as its production callers run it: their entry, arguments and state, from a fresh process. Attribute the dominant work to its cause — removing a smaller or unrelated term never excuses leaving the dominant cost. On every task, the preflight advisor measures the whole operation once on real-size inputs at two scales (scaling both active input content and any unused state) using exact runtime/tooling or boundary counters (profiler calls/ops, allocations, store/content reads, storage footprint; never private helper names or banning specific library calls so any fast design passes), separating one-time setup from hot distinct-input calls after warmup (no input-keyed cache). Identify every avoidable work class — repeated store/content reads on unchanged state (allow a constant-cost freshness check), work growing with unused data (require sublinear growth with modest margin), extra full-input passes or rescans, and per-item/intermediate allocations — and unless nothing avoidable remains, set `floor:` ceilings on total work and scaling strictly below the original's waste at the minimum work/allocations the output needs (printing `WORKFLOW_COST=<count>`).

A `floor:` probe passes on the candidate (and passes on the original too when no avoidable work remains). Only its author can change it; a lead cannot loosen a floor or argue it away over wording, scope, or probe style without a measurement proving that removing the work costs more. Every cost finding in review is a failing `floor:` probe, never a fraction, never a question, and never a passing probe; under dispute, keep every cost finding open — replacing any earlier question or weak probe with a failing `floor:` probe — unless shown a measurement proving that removing the work costs more. Aim for at least ten times faster by default, and a hundred times on a performance request.
