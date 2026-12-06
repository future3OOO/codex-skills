---
name: code-review
description: Review a diff since a fixed point along independent Standards and Spec axes. Use for PRs, branches, WIP changes, or governed completion review.
---

# Code review

Start in a fresh native context. Work in the lead's checkout; keep scratch outside it, isolated and cleaned up. Only the workflow records evidence and verdict. Never edit candidate, contract, Git or ledger, merge, install, begin a pass or bootstrap.

For governed work create a temporary directory outside the checkout and load the full review package through the workflow tool:
`mcp__workflow__run` with `args` `["checkpoint", "--phase", "code-review", "--channel-dir", "<temp-dir>"]`.

On the first review, read every channel, diff and changed file. On return, check the repair since your verdict, outstanding findings and their current evidence. Follow the full diff and source when an affected behavior reaches beyond the repair. Reuse graph evidence to trace callers, callees, state writers and unchanged surfaces; reinspect changed targets. Outside a pass review the Git target without creating state.

## Independent judgment

Apply `code-quality`, `codebase-design` and `AGENTS.md`'s hard invariants and Minimal Whole-System Cost. Judge Standards (quality, invariant and bloat defects) separately from Spec (missing requirements, unauthorized effects, unsupported claims). Verify original failure, current result and preservation separately against the request and original operations; green cases cannot authorize omitted responsibilities, and equal failures or unexecuted runs prove nothing. For a case marked `failedOnSameCode`, settle its input against the request and original. Do not invent distinguishing inputs for equivalent changes.

A demonstrated cheaper correct design across the whole requested path (existing machinery included) blocks approval even when another cost improved. Trace shared root causes first; any repair you supply deepens the owning module, never adds code per finding, and justifies growth with a cause test or measured less work.

- A benchmark-only or production-unsafe shortcut (an input-keyed cache, a disabled safety or concurrency guard) is a defect however fast it is.
- Probe input shapes the hot-path fixture never reaches, and cleanup and cancellation lifecycles.
- Read each measured case's `work.cpuSeconds` and any `proxyDivergence` against the analytical floor: dominant work that survives a falling count is unfinished.

## Record

One call records it all: the verdict command plus `--input VERDICT.json`, shaped as `responseFormat`. Report missing proof via `causes` (with a runnable `test`) or `items` (map items whose open work the finding waits on; it settles once none has any). Each finding names what decides its input; one nothing independent decides is a report line, unless it needs semantic judgment (omit `decision` otherwise). A cause names its findings and one test reporting each by id on its own input and one more; with a `repair` (one diff outside the checkout) it fails on the reviewed tree and passes with it; without one it binds if it passes on the original and fails on the candidate. Retire a frozen case a cause disproves under `retires`. All tests run within a minute; note cut bounds. The workflow runs tests and recorded cases and records failed checks as report lines, never returned to you. Scratch calls only investigate.

Return the Standards/Spec verdict, receipts, report lines and the verdict receipt's `leadNext` call exactly as given. On a return review one verdict settles your open findings: restate each by id, without a decision once the current evidence settles it, with its decision or cause while it holds. Withdraw your own check a replaced test or evidence supersedes in that verdict: `"rejected": true`, its `priorFinding` and what replaces it.
