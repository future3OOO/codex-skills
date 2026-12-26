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

For the normal pass,
completion is a state, with no call left: every probe passes, the
gate passes, no finding is open, and the code and folder are exactly those the final
advisor's second look judged clean, those its applied repair left, or those on which the lead's
fix closed its last finding. The reply that reaches it says so; open the final report
with its `finalReportBeginsWith`. Any other edit of code or folder continues the same
pass and returns to the second look.

## Failure semantics

Missing or corrupt workflow state is pending, never success. A genuinely unavailable
preflight advisor is recorded `unavailable` with the measured reason and approves nothing;
final review has no such exception. Readiness is judged when state is read
([hook roles](WORKFLOW-MAP.md#hook-roles)). Use the task repository as the tool workdir.

Locate the file or symbol first; read the returned path, never a filename inferred
from its concept. Keep searches separate from independent actions; handle expected
no-match results explicitly.
