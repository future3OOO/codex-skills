---
name: code-quality
description: Bare-metal quality and cost rubric for first design, verification, and review.
---

# Code Quality Rubric

Rank strictly: fixed required behavior > caller operational cost > simplicity. Never trade speed for style or diff size.

- The original is a baseline, never the target. Attribute dominant work to its cause; removing a smaller or unrelated term never excuses leaving the dominant cost.
- Observe the user's real entry command via `observe: COMMAND` (one per paid phase) on actual or representative dense project data with production-owned state transitions and checked results/effects under the runtime's profiler or counter directly on the real entry process (no check files laid in, never an outer wrapper profiling waitpid, product output sent elsewhere), printing totals, largest owners, and process starts—or `attribution unavailable` and why. Reuse the observation’s head, per-command resource observations and native project counts across lead and reviews (no synthetic stand-ins, no forced two-scale corpora, no per-review cost scripts; treat generated stress cases as supplementary only; never report output bytes as speed).
- Cut-and-repeat loop: read the `observe:` output, remove the largest avoidable owner, re-judge, and repeat until what remains is necessary work. In scope is all project code the observed command executes, whatever the request's wording; "outside" is only code the project does not own (runtime, dependency, OS), and child processes project code starts are project-owned. "Necessary" names what in the input or output requires the work, in the observation's own numbers. A review that finds an `observe:` row printing no totals or owners repairs that row in place, and returns `commit-ready` only after naming the candidate's largest remaining observed owners and why each is necessary.
- Eliminate dominant avoidable work classes at their real owners: unnecessary full rebuilds on small edits, O(|unused|) rescans, O(N^2) loops, hot-loop allocs/forks/regexes, unbatched I/O, and shifted setup/storage costs.
- Probe real production seams without mocks; preserve compat/legacy paths, boundary cases, and resource teardown on every exit; delete obsolete code.
- Compat-preserving implementation choices are the lead's work, not user questions; dispute only on a concrete contradiction, countermeasurement, or missing external authority.
- Approved behavior cases and explicit user limits stay executable and isolated (preserving legacy saved floors for compatibility). Final review must pair every failing probe with one cumulative verified repair (questions never waive repair) and may replace a provably contradicted approved case only with real caller evidence inside the same verified repair—never weaken behavior or explicit user limits.
