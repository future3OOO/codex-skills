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
test Interface. Apply the same rule when editing the workflow itself: reuse valid
source-bound evidence instead of repeating project verification at each stage.

## One stable workflow

Follow AGENTS.md's Production Repo Workflow section for isolation.
After the required relocation confirms the task checkout, begin a new task with the
workflow tool, `args` `["begin", "--slug", "<task>"]`; the same call runs the context
bootstrap. Reuse its slug and pass for related corrections, including after review.

In a fresh session `begin` records the opening message verbatim; add `--intent-file`
with the verbatim body of a document it names. Deep in a session, or outside Codex,
pass the task's exact requirements, in the user's words, with `--intent-file`.

The repository-scoped SQLite event ledger remembers accepted transitions, evidence, phase, and next action across restarts; its active projection rebuilds from that history. Workflow state is continuity only — never an attestation, approval, or Git boundary.

## Continuation

Each operation's result names the next step. Where `next.tool` is set, call that
tool with `next.args` as its `args`, filling the `<…>`
placeholders `next.input` describes: it runs the step to its end and returns the
result, so there is nothing to wait on or poll. Without a tool, `next.input` names
the judgment or delegation still needed; the ledger retains all evidence IDs.
Resume the same pass. When the user drops it, `args` `["abandon"]` asks them, through the host, to confirm; it ends the pass only when they accept, and leaves it open on a decline or when the host cannot ask.

## Mandatory order

### 1. Repo Context Forge

`begin` returns the context packet. Stop on packet blockers. The packet fixes the
initial target and coverage surface.

### 2. Task contract

Derive verification from the user's intended production behavior using
[Production Code's outcome verification](../production-code/SKILL.md#lowest-cost-implementation-decision).
The lead owns correctness and performance for every task, through implementation
and repair; the independent reviewer challenges it. Use the packet to trace affected paths, state skipped and
preserved surfaces, and establish review-budget fit.

### 3. Packet-scoped GitNexus

The bootstrap already ran and recorded the packet's graph checks. Before editing, run
AGENTS.md's GitNexus checks on what the packet's rows leave unanswered.

### 4. Draft and advisor review

Draft the two fields with `production-preflight`; the draft owns the contract and planned attacks.

Submit the exact draft as the next step's `--preflight-file`; after `--`, pass only user
instructions given after `begin`, each line verbatim after `> `.
The advisor investigates the same operation, finds further savings, and finalises and approves the draft in that one call.
The lead builds the approved draft: its first implementation meets every approved remaining count on the whole operation.

### 5. One recorded preflight

Related corrections stay in this pass; reuse untouched proof.

### 6. Exercise the first decisive slice

Invoke `tdd --behavior-id ITEM [ITEM ...]` (or `tdd`) on the smallest decisive public behavior before editing under
AGENTS.md's Real-Seam proof and Attack probes first invariants. Record its original baseline once and reuse it as the first edit takes shape; one slice can cover several requirements in one execution.

### 7. Production code

Invoke `production-code` for its standards and baseline gate. Reuse the existing Module and remove the machinery the change replaces.

### 8. Implement and compare

Continue TDD's [required probe loop](../tdd/SKILL.md#required-probe-loop): edit code or its executable test and re-run the active slice against the cached baseline, letting each result guide the next edit; run bare `tdd` for the full affected set before review. The runner executes bound workloads once per source and supplies observations to every requirement; TDD owns one verdict per requirement (including dependencies) and settles passes automatically while returning deterministic failures to code, reusing recorded observations when inputs are unchanged, and existing verification confirms gains on the full workload. Local probes may aid iteration but never authorize dropping a required field or job.

The lead resolves named-case obligations against the original and request, then verifies and obtains the existing independent review. After final review starts, targeted repair returns to that final advisor.

### 9. Verification

Assess the intended outcome against step 2's verification. Reuse current real
comparisons; run missing or invalidated operations and required lint, type checks
and build. The typed quality gate and retained findings must pass on the current
candidate. Follow the receipt for stale comparisons, failed checks and continuation.

### 10. Delegate code review

When verification passes and its receipt says `code-review`, delegate immediately: the
host runs no other call first. Afterwards reopen work only for a specific uncovered
outcome or an invalidated result, reusing current test and performance evidence.

Before final advisor review, obtain independent `code-review` of the original
objective and current candidate. Lead self-cleanup and later GitHub review do not replace this
step. For initial non-trivial review use a fresh native Codex background
delegate (`spawn_agent`, `agent_type=reviewer`, `fork_turns="none"`, normal native
model selection) in the lead's native task checkout. Supply the target and correction delta; instruct it to apply `code-review`,
which loads the request, contract, comparison outcomes and diff itself.
Wait for it in one `wait_agent` call with `timeout_ms` 1800000, without editing the candidate; on timeout, wait again rather than re-tasking. The reviewer records executable findings and
its source-bound verdict through the existing workflow command, then returns its
Standards/Spec report and receipt references. Follow the runtime continuation.
For genuinely trivial work, use the runtime's existing not-required operation.

Retain the reviewer agent and finding identities. Do not reload unchanged skills or repeat
valid execution solely for handoff. The lead owns repairs, TDD and verification;
the reviewer owns its evidence and verdict. Start a fresh reviewer only when its
context is unavailable or scope/architecture makes it unusable, naming the reason.

Required behavior stays fixed. The runtime owns acceptance and rechecks retained findings after
repair, including reopening when waste returns. For a missing request promise,
reconcile the requirement and extend affected coverage before implementing it.
After an incomplete verdict, finish the code fixes and proof corrections together.
Use TDD as needed during repair. While a named check still fails, readiness returns
it to the lead to repair and rerun with zero extra consultations; when all named checks
pass, TDD closes that finding mechanically. Reconsult only on a semantic dispute or
materially new evidence for an open decision finding. Every map item closes before review.

### 11. Final Codex Advisor review

Before the consult, reconcile known material obligations using step 2's verification
and the delegate's findings. Reference the applicable observations and unresolved
acceptance gaps; load only missing evidence, not the verification history.

The final Codex Advisor investigates in the lead checkout using the recorded project executable and original source; its
causes are recorded through the workflow while it consults, which runs each cause's test and repair, returns the results and records a cause only when it holds; recording its verdict applies the tested repair while the checkout still is the reviewed tree. After the first final consult, a correction
needs the affected `tdd` rerun, verification for the new tree, and the final advisor's re-check. Reuse independent review and applicable evidence. Each retained finding runs once per tree, before the review that reads it. Once every
final finding is settled (`nextAction` `complete-workflow`), a requested
reassessment of the unchanged candidate runs the same `final-review` phase and records
as a fresh final result.

### 12. Delivery and reviewer completion

After the final advisor finds the candidate ready, commit, push, and open/update
the PR when intended for integration, following [PR delivery](PR-DELIVERY.md) on the current head. Merge only with explicit
maintainer authorization; passing checks and reviews do not authorize merge.
Keep the pass active through reviewer closure; corrections repeat only the
affected steps.

### 13. Complete the workflow

Complete after the current-head reviewer gate closes, or on the no-PR route below.

`complete` first checks the retained findings its candidate tree has no result for; current candidate proof covers maintained cases.

`complete` refuses inside its transaction unless every current probe has fresh passing comparison evidence, required phases carry producer evidence references, no binding code-review or final finding is open, `context-mismatch` is clear, and the working tree matches the reviewed manifest. It updates workflow state only.

When the completed work is intentionally not delivered as a PR — local-only
config, an estate sync, or work the user told you not to push — the no-PR
route is: complete the workflow, report the change and its verification in the
final response, and name why no PR exists. The completed state then simply
remains until the next `begin` replaces it; no reviewer gate applies.

## Failure semantics

Missing or corrupt workflow state is pending, never success. A genuinely unavailable
preflight advisor is recorded `unavailable` with the measured reason and approves nothing;
final review has no such exception.
Incoming findings can be recorded while verification is pending; that receipt
does not certify review. [Hook roles](WORKFLOW-MAP.md#hook-roles) owns edit observation
and documentation exceptions. Use the task repository as the tool workdir.

Locate the file or symbol first; read the returned path, never a filename inferred
from its concept. Retain that owner path with its supported command across resumes.
Keep searches separate from independent actions; handle expected no-match results
explicitly. Serialize ledger mutations and stop dependent batches on unexpected
failure (`set -euo pipefail`; Python `check=True`).
