---
name: code-quality
description: Bare-metal quality and cost rubric for first design, verification, and review.
---

# Code Quality Rubric

Rank strictly: fixed required behavior > caller operational cost > simplicity. Never trade speed for style or diff size.

- The original is a baseline, never the target. Attribute dominant work to its cause; removing a smaller or unrelated term never excuses leaving the dominant cost.
- Measure real production entry, arguments, and state on real-size inputs at two scales using exact work counts (`WORKFLOW_COST=<n> <unit>`), never timers or output bytes as speed. Separate paid phases (build/setup, fresh-process first use, small-edit refresh, warm distinct-input reuse with no input-keyed result cache, persisted bytes) at S->4S unused state with fixed output and separate active input scale.
- Eliminate avoidable work classes: O(|unused|) cold/warm scans, O(|repo|) full rebuilds on small edits, O(N^2) loops, hot-loop allocs/forks/regexes, unbatched I/O, and shifted build/storage costs.
- Probe real production seams without mocks; preserve compat/legacy paths, boundary cases, and resource teardown on every exit; delete obsolete code.
- Compat-preserving implementation choices are the lead's work, not user questions; dispute only on a concrete contradiction, countermeasurement, or missing external authority.
- Floors stand until disproved by measurement. Final review must pair every failing probe with one cumulative verified repair (questions never waive repair) and may replace only a provably contradicted or mechanism-prescribing proxy floor in-place with real caller evidence while preserving contract, hard bounds, and unaffected checks—never loosen thresholds to pass.
