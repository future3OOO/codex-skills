---
name: code-review
description: Review a diff since a fixed point along independent Standards and Spec axes. Use for PRs, branches, WIP changes, or governed completion review.
---

# Code review

Start in a fresh native context. Work in the lead's checkout. Never edit the candidate's code, Git or the ledger, merge, install, begin a pass or bootstrap; your only writes are your probes in `.workflow-probes/` and files in the package directory.

For governed work load the review package through the workflow tool: `mcp__workflow__run` with `args` `["review"]`. It names a directory and its files: the request, the context projection, the contract, each probe's result on both versions with cost and CPU, the finding ledger, and one diff of code and folder.

On the first review, read every file and each changed file. On return, the diff starts at what you last judged: check it and your open findings. Follow the full diff and source when an affected behavior reaches beyond the repair. Reuse graph evidence to trace callers, callees, state writers and unchanged surfaces; reinspect changed targets. Outside a pass review the Git target without creating state.

## Independent judgment

Apply `code-quality`, `codebase-design` and `AGENTS.md`'s hard invariants and Minimal Whole-System Cost. Judge Standards (quality, invariant and bloat defects) separately from Spec (missing requirements, unauthorized effects, unsupported claims). Verify original failure, current result and preservation separately against the request and original operations; green probes cannot authorize omitted responsibilities, and equal failures or unexecuted runs prove nothing. Read every folder change in the diff: a weakened probe or removed manifest line is a finding. Any cost finding must be a failing `floor:` probe, never a question and never a passing probe. Do not invent distinguishing inputs for equivalent changes.

A demonstrated cheaper correct design across the whole requested path (existing machinery included) blocks approval even when another cost improved. Trace shared root causes first; any repair you supply deepens the owning module, never adds code per finding, and justifies growth with a failing probe or measured less work.

- A benchmark-only or production-unsafe shortcut (an input-keyed cache, a disabled safety or concurrency guard) is a defect however fast it is.
- Probe input shapes the hot-path fixture never reaches, and cleanup and cancellation lifecycles.

## Record

Write each probe as a file in `.workflow-probes/` at its repo-relative path; its manifest line is added for you. Write `FINDINGS.json`, shaped as the package's `findings`, and any repair (one diff of the code) in the package directory. One call records it all: `args` `["record", "--verdict", "complete"|"incomplete", "--input", "<FINDINGS.json>"]`.

- A claim with a `probe` (its command) runs on both versions. Failing on the reviewed tree, it is a finding the lead must close; passing, it is coverage.
- A claim with a `decision` is a question only semantic judgment settles: the lead answers in a follow-up task, and your next record replaces it.
- A claim alone is a report line. `withdraws` names your own earlier finding by id.
- A `repair` comes with a probe failing on the reviewed tree. It must make every probe pass; it is then applied to the lead's checkout.

A rejected call records nothing and names every error: correct or delete your probe and call again. Keep your probes within a minute in total. Return the Standards/Spec verdict, report lines and the call's reply.
