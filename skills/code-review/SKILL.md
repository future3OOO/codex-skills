---
name: code-review
description: Review a diff since a fixed point along independent Standards and Spec axes. Use for PRs, branches or WIP changes.
---

# Code review

Start in a fresh native context. Work in the author's checkout. Never edit the candidate's code, Git or a workflow ledger, merge, install, begin a pass or bootstrap.

Review the Git target without creating state: read each changed file. Follow the full diff and source when an affected behavior reaches beyond the change. Reuse graph evidence to trace callers, callees, state writers and unchanged surfaces; reinspect changed targets.

## Independent judgment

Apply `code-quality`, `codebase-design` and `AGENTS.md`'s hard invariants and Minimal Whole-System Cost. Judge Standards (quality, invariant and bloat defects) separately from Spec (missing requirements, unauthorized effects, unsupported claims). Verify original failure, current result and preservation separately against the request and original operations; green probes cannot authorize omitted responsibilities, and equal failures or unexecuted runs prove nothing. Do not invent distinguishing inputs for equivalent changes.

A demonstrated cheaper correct design across the whole requested path (existing machinery included) blocks approval even when another cost improved. Trace shared root causes first; any repair you supply deepens the owning module, never adds code per finding, and justifies growth with a failing probe or measured less work.

- A benchmark-only or production-unsafe shortcut (an input-keyed cache, a disabled safety or concurrency guard) is a defect however fast it is.
- Probe input shapes the hot-path fixture never reaches, and cleanup and cancellation lifecycles.

Return the Standards/Spec verdict, each finding with its evidence, and report lines.
