---
name: repo-production-workflow
description: Orchestrate production repository changes from context through final review, delivery, reviewer closure, and workflow completion. State is continuity only and never authorizes Git.
---

# Repo production workflow

Use this skill only when production changes are required: code, configuration,
runtime, deploy, generated source, or production behavior. `AGENTS.md` owns the hard
invariants and GitNexus doctrine; [INVARIANT-OWNERSHIP.md](INVARIANT-OWNERSHIP.md)
maps the remaining owners.

Workflow governance and project verification have different responsibilities.
Repo Production Workflow establishes context, coordinates work, runs source
comparisons and delivers evidence. It does not prescribe bootstrap as the project's
test Interface. Apply the same rule when editing the workflow itself.

## The lead's four calls

Follow AGENTS.md's Production Repo Workflow section for isolation. Every call goes
through the workflow tool, runs to its end and returns the result: there is nothing
to wait on or poll.

- `["begin", "--slug", "<task>"]` starts a pass and runs the context bootstrap. In a
  fresh session it records the opening message verbatim; add `--intent-file` with the
  verbatim body of a document it names. Deep in a session, or outside Codex, pass the
  task's exact requirements, in the user's words, with `--intent-file`.
- `[]` runs the next step. After `--`, pass only user instructions given after
  `begin`, each line verbatim after `> `.
- `["dispute", "<text>"]` asks the last judge: the preflight advisor until final
  review starts, then the look that asked. It is never required.
- `["abandon"]` asks the user, through the host, to confirm; the pass ends only when
  they accept.

Each reply holds what to act on: `next` (the next step, in one sentence), the probes
that do not pass with their version and last output line, the `cost` line, and open
`findings`. Reuse the slug and pass for related corrections, including after review
and after delivery. The repository-scoped SQLite event ledger keeps the pass across
restarts. Workflow state is continuity only — never an attestation, approval, or Git
boundary.

## Proof is one folder

`.workflow-probes/` in the checkout is the pass's whole proof. It ignores itself and
never enters Git. Every role writes there, and nothing in it is locked: a wrong probe
is edited in place, and each review's diff covers the folder like code.

- `contract.md`: the required outcomes, what must stay, the constraints and sources.
- Probe files, each at its repo-relative path. The workflow puts them into the
  original and the candidate, at those paths and in the folder itself, and runs
  each command from the checkout root: as you run it by hand, or under the
  project's own test runner. A probe's path is its own: no existing file's.
- `manifest`: one line per probe. `change: COMMAND` fails on the original and passes
  on the candidate; it names a probe file or its directory. `kept: COMMAND` passes on
  both and may run tracked tests. `floor: COMMAND` must pass on the candidate
  (original may pass or fail) and belongs to its author.

A probe prints `WORKFLOW_RESULT=<JSON>` for what both versions keep, before asserting
what changes: the two values must be equal. A floor probe prints one
`WORKFLOW_COST=<count>` (with an optional unit word); nothing is timed. An approved
`floor:` is mandatory implementation work for the lead, never a report line, never waived
on functional-only requests, and never repaired by the preflight advisor. A
run that times out (30 s; 300 s for one that writes a real model session log) or is
killed for memory decides nothing.

## Mandatory order

### 1. Repo Context Forge

`begin` returns the context packet. Stop on packet blockers. The packet fixes the
initial target and coverage surface.

### 2. Task contract

The lead owns correctness and performance through delivery. Trace packet paths,
name skipped and preserved surfaces and check review budget. Select real caller
probes before editing per [Production Code](../production-code/SKILL.md#lowest-cost-implementation-decision).

### 3. Packet-scoped GitNexus

Bootstrap recorded the packet checks. Apply AGENTS.md's GitNexus rules to
unanswered questions before editing.

### 4. Contract and preflight

Write `.workflow-probes/contract.md` with `production-preflight`, then call `[]`.
The advisor independently investigates, writes probes and returns its design
and settled readings. Approval judges the manifest in order on the original.
Reuse approved caller probes or fill gaps with distinct paths and commands.
Retain them through both looks and repairs.

### 5. Implement and compare

Apply `production-code` and TDD's [probe loop](../tdd/SKILL.md#required-probe-loop).
After edits, `[]` compares both versions then runs the typed gate on success.
Run project lint, type checks and build too.

### 6. Final Codex Advisor review

The same `[]` runs two independent looks in fresh sessions. Each probes the
whole change and records findings, verdict and tested repair together. Repairs
apply locally and rerun probes and gate before continuation. Resolve failures,
answer questions by edit or `dispute` and resume `context-mismatch` or missing
verdicts with `[]`.

### 7. Completion

Completion requires green probes and gate with no open findings after both looks.
Check doc delivery separately. Review matching excludes docs.

After repairs the lead independently remeasures the delivered tree at the same
caller entry. Continue this pass for edits or surviving waste. Open with
`finalReportBeginsWith`. Separate probe ratios from raw caller work and
same-session timings on both trees. Report misses and only measured gains.

### 8. Delivery

Then commit, push, and open/update the PR when intended for integration, following
[PR delivery](PR-DELIVERY.md) on the current head. Merge only with explicit
maintainer authorization; passing checks and reviews do not authorize merge.

When the completed work is intentionally not delivered as a PR — local-only
config, an estate sync, or work the user told you not to push — report the change
and its verification in the final response and name why no PR exists; no reviewer
gate applies. The pass remains until the next `begin` replaces it.

## Failure semantics

Missing or corrupt workflow state is pending, never success. A genuinely unavailable
preflight advisor is recorded `unavailable` with the measured reason and approves nothing;
final review has no such exception. Readiness is judged when state is read
([hook roles](WORKFLOW-MAP.md#hook-roles)). Use the task repository as the tool workdir.

Locate the file or symbol first; read the returned path, never a filename inferred
from its concept. Keep searches separate from independent actions; handle expected
no-match results explicitly.
