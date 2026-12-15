---
name: code-quality
description: Bare-metal quality and cost rubric for first design, verification, and review.
---

# Code Quality Rubric

Rank strictly: fixed required behavior > caller operational cost > simplicity. Never trade speed for style or diff size.

- The original is a baseline, never the target. Attribute dominant work to its cause; removing a smaller or unrelated term never excuses leaving the dominant cost.
- Observe the real enclosing production entry once on actual or representative dense project data with production-owned state transitions and checked results/effects; reuse that single run's per-command resource observations and native project counts across lead and both reviews (no synthetic generated stand-ins, no forced two-scale corpora, no profiler framework, no per-review cost scripts). Report missing attribution explicitly; treat generated stress cases as supplementary only; never report output bytes as speed.
- Eliminate dominant avoidable work classes at their real owners: unnecessary full rebuilds on small edits, O(|unused|) rescans, O(N^2) loops, hot-loop allocs/forks/regexes, unbatched I/O, and shifted setup/storage costs.
- Probe real production seams without mocks; preserve compat/legacy paths, boundary cases, and resource teardown on every exit; delete obsolete code.
- Compat-preserving implementation choices are the lead's work, not user questions; dispute only on a concrete contradiction, countermeasurement, or missing external authority.
- Approved behavior cases and explicit user limits stay executable and isolated (preserving legacy saved floors for compatibility). Final review must pair every failing probe with one cumulative verified repair (questions never waive repair) and may replace a provably contradicted approved case only with real caller evidence inside the same verified repair—never weaken behavior or explicit user limits.
