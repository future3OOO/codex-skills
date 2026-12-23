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

- `["begin", "--slug", "<task>"]` tries the fast path first on a fresh task.
  For a clean checkout and a nonempty request, it generates and verifies edits
  in a private checkout. The original and each candidate run the repository's check and are compared for output, CPU time, elapsed time and bytes written.
  On success, `nextAction` is `complete`. Stop there. No workflow pass is created.
  `resolve` means the edits are applied but `open` lists what they leave unfinished:
  fix that in the checkout, run the repository's check and stop.
  A failed attempt, a missing request or a same-task resume uses the normal workflow.
  Use plain `begin` unless the user asks to opt out with `--no-fast` or
  `WORKFLOW_NO_FAST=1`. In a fresh session the opening message supplies the
  request verbatim. Add `--intent-file` with the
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
  both and may run tracked tests. `floor: COMMAND` runs a cost check with probes laid
  in and passes on the candidate (original decides nothing; optional `WORKFLOW_COST=<count>`;
  cost rules live in `code-quality`). Optional `observe: COMMAND` runs a project shell command
  under the runtime's profiler or counter with no check files laid into the checkout (product
  output sent elsewhere; raw output head, exit codes and log path forwarded; candidate must pass
  while original decides nothing).

A probe prints `WORKFLOW_RESULT=<JSON>` for what both versions keep, before asserting
what changes: the two values must be equal, and a `change` probe whose original run
prints none, or an empty one, is not approved. A real-caller behavior probe may also print
existing native counts and an optional `WORKFLOW_COST=<count>` (with an optional unit
word); the engine captures per-command resource observations and shares them once across
lead and both review looks so reviewers reuse them without bespoke cost scripts. A
run that times out (30 s; 300 s for one that writes a real model session log) or is
killed for memory decides nothing.

## Mandatory order

### 1. Repo Context Forge

For a full-risk change, write `.workflow-probes/contract.md` with `production-preflight`
without profiling or editing production code first, then call `[]`. That call runs the
context bootstrap and preflight on the clean original. Stop on packet blockers. The
packet fixes the initial target and coverage surface. A low-risk string-only edit made
directly keeps its route without context or preflight.

### 2. Task contract

Derive verification from the user's intended production behavior using
[Production Code's outcome verification](../production-code/SKILL.md#lowest-cost-implementation-decision).
The lead owns correctness and performance for every task, through implementation
and repair; the final advisor's looks challenge it. Use the packet to trace affected paths, state skipped and
preserved surfaces, and establish review-budget fit.

### 3. Packet-scoped GitNexus

The bootstrap already ran and recorded the packet's graph checks. Before editing, run
AGENTS.md's GitNexus checks on what the packet's rows leave unanswered.

### 4. Contract and preflight

On that call, the preflight advisor profiles the operation, designs the solution,
writes the `change:`, `kept:`, and `floor:` probes, and replies with its design and
settled readings.
The workflow judges the folder on the original and approves a manifest of probes in
order there, whatever the reply says. The lead then implements once to the approved
design, probes, and floors.

### 5. Implement and compare

Invoke `production-code` for its standards. Reuse the existing Module and remove the
machinery the change replaces. Follow TDD's
[required probe loop](../tdd/SKILL.md#required-probe-loop): edit, then `[]`, which
judges every probe on both versions and, once all pass, runs the
typed quality gate. Run the project's own lint, type checks and build as well.

### 6. Final Codex Advisor review

Once every probe and the gate pass, the same `[]` runs the final Codex Advisor in the
lead checkout as two looks, each a fresh session given the whole change. A look probes,
returns its findings, verdict and any repair path in its final reply, and repairs what it finds: its tested
repair is applied to the checkout, the probes and the gate run again, and the second
look judges the result. The call returns to the lead only for a failing probe or gate,
a repair that could not be applied, a look's open question, which an edit or a
`dispute` answers in that look's session, or a look that judged nothing
(`context-mismatch`, or no verdict recorded), which `[]` resumes.

### 7. Completion

A fast completion reports the applied tree, measurements and model usage directly. It creates
no ledger or probe folder and needs no follow-up call. In your final reply, give the before
and after numbers for every `EDITED` function in `measurement` and every entry of `remaining`.
These are for reporting, not a reason to edit anything. For the normal pass,
completion is a state, with no call left: every probe passes, the
gate passes, no finding is open, and the code and folder are exactly those the final
advisor's second look judged clean, those its applied repair left, or those on which the lead's
fix closed its last finding. The reply that reaches it says so; open the final report
with its `finalReportBeginsWith`. Any other edit of code or folder continues the same
pass and returns to the second look.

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
