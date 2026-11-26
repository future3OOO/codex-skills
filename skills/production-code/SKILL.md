---
name: production-code
description: Enforce production-only implementation standards for this repo. Use when implementing, refactoring, fixing bugs, reviewing code, or tightening tests where the outcome must have the minimal whole-system cost for the required behavior, be direct, duplication-averse, fail closed, strictly typed, boundary-validated, cleanup-safe, and fully verified before being called complete.
---

# Production Code

Apply this skill before writing any repository code or file content change, keep it active while implementing, and run its bundled gate before finalizing.
Use the production-preflight skill first on before-edit turns that require explicit preflight. `code-quality` owns the seven quality principles and wins on conflict; this skill extends them with implementation procedure.

The repository workflow owns phase order and the typed quality gate. Use its
continuation for commands. Load [gate-policy](references/gate-policy.md)
only for a failing gate or a hard rule marked incomplete; warning-only incomplete
telemetry needs no action.

## Execution Checklist

- Complete the Lowest-Cost Implementation Decision before writing code in any file or worktree, including scratch and generated source.
- After a coherent edit, execute TDD's [required probe loop](../tdd/SKILL.md#required-probe-loop)
  before verification or review. TDD owns constructing, extending and comparing the
  batched direct probe; these standards govern which observed changes are authorized.
  Exercise cross-owner recovery through its real owner and independently observe the durable
  continuation when that responsibility is affected.
- For a duplicate or owner-competition warning, keep one owner and delete the copies or competing surface, or call the survivor; one left unresolved is unfinished work. For owner-competition warnings, inspect the named regions' callers/callees with GitNexus MCP or local search before deciding; distinct authorities, real adapters, and genuinely different lifecycles are the legitimate negative cases the disposition contract records.
- Treat the gate as changed-scope evidence, not as a substitute for the repo's own lint, typecheck, tests, build, and domain-specific quality gates.
- Reconcile closure through the Lowest-Cost Implementation Decision. Compare the final diff against the preflight module shape; delete or inline shallow wrappers/helpers and verify tests cross the public interface.
- Do not mark work done while blockers, follow-ups, dead-letter gaps, retry gaps, or state-regression risks remain.

## Lowest-Cost Implementation Decision

Maximum justified performance at fixed required behavior is an acceptance criterion
of every production task: demonstrated avoidable work in the requested production
path is a release blocker. The lead drives it from the first draft. The advisor's findings are a floor; the lead is
free to find a cheaper correct design. When avoidable work is identified the lead owns
the investigation, and its default is to implement the cheapest correct removal, verify
behavior and measure the result.

The burden of proof sits with keeping a cost. Before code review, show the saving in
the candidate or give evidence specific to that cost showing why keeping it is required
or cheaper. "Unverified" means investigate. A scope assertion, a passing behavior test,
the size of the change or a constraint the lead wrote into its own draft closes nothing;
the reviewer blocks a demonstrated omission.

Establish contract authority before adopting a corrective assertion or edit. Trace
supported inputs, callers, callees, lifecycle paths and shared-state interactions
before choosing probes. Tests and historical behavior inform that investigation;
neither defines the requested outcome. On a related follow-up, use the accumulated
findings and inputs to explain the missed mechanism before editing again. The lead
must investigate materially wrong behavior the declared assertions would miss and
assess the real results before initial or return review.

For behavior changes, verify which
production implementation each operation loads, its inputs and environment; inspect
results, persisted effects and cleanup. Disclose unavailable comparisons; never undo/reapply
a repair to manufacture a failure. A cause witness fails on N and passes on N+1 at the deciding Interface; a catch,
retry or default that merely hides the failure cannot satisfy it. Preservation
assertions stay unchanged on both sources; requirement changes remain visible for review against the request.
For sensitivity, reuse that N failure or plant only the relevant defect in a
disposable copy: the clean candidate passes and the unchanged assertion rejects
the defect. A setup failure proves no sensitivity; mutation proves no oracle.
Ground expectations in the frozen evaluation before judging sensitivity. Missing material acceptance remains unresolved,
regardless of passing examples, suite totals, CI or recorder readiness.

For workflow changes, also observe the actual lead following the candidate
instructions during real work and return review. Distinguish that observation from
scripted stand-ins and maintainer-directed demonstrations. Runtime tests establish
capabilities; they do not establish that agents use them to achieve the objective.

Simplify the responsible decision rather than adding symptom guards. Separate
intentional contract changes from regressions and reconcile recorded obligations
with observed outcomes; behavior the requested operation does not run through stays outside the repair. The
[implementation loop](#execution-checklist) tests the responsibilities exposed by
the actual edit before independent review.

Use the request/map already in context; load missing evidence once at implementation entry and refresh only on material change. An edit-hook reminder cannot supply reasoning for already-generated edit arguments.

Resolve ownership placement inside that decision:

1. Reuse an existing Interface when real evidence verifies the required behavior and cost; otherwise implement the best justified design found.
2. Choose the responsible owner using preflight's Module-shape reasoning. When the turn required no preflight, deepen the existing Module; proposing a new Module or Seam requires preflight first. Delete every surface the change supersedes.
3. Inside that owner, reuse a capability whose Interface already owns the required semantics, invariant, or failure policy: standard library; native platform, runtime, datastore, or protocol; or an already-installed dependency. These are peers; choose by authority, not list order.
4. Ship the smallest maintainable size (`delivery-governance`) that delivers the required behavior, justified performance, and necessary proof. Delete superseded code. Keep added code only when removing it would lose one of those outcomes. Preserve required behavior, immutable proof, surviving tests and necessary regression coverage. Moving complexity or compressing formatting does not count.

Implementation mechanism never chooses placement: a library or native capability does not justify a new Module or Seam. Every choice must preserve required behavior, boundary validation, security, accessibility, data-loss protection, cleanup, and affected-surface proof.

The decision is complete only when one outcome is recorded:

- Existing behavior: name its owning Interface and real test-surface evidence; plan no production change.
- Change required: name the responsible owner, preflight's Module-shape decision when preflight ran, Interface and test surface, existing capability to reuse or why custom Implementation is required, lowest-cost changed surface, and every superseded surface to delete.

## Core Standard

- Remove dead code instead of hiding it behind flags or wrappers.
- Do not add orchestration layers, control-plane hops, or indirection that the requirement does not need.
- Prefer readable, direct code over verbose generated patterns.
- Prepare coherent multi-hunk edits per file and batch independent edits in one message; consecutive single-line edits to one file are the smell this rule prevents.

## Non-Negotiable Rules

- Keep private helpers behind the existing module interface unless preflight justifies a new public seam.

## Data, Types, and Boundaries

- Validate untrusted inputs at the boundary.
- Treat network, HTTP, env, Firestore, Pub/Sub, Chat, Gmail, Cloud Tasks, and third-party payloads as `unknown` until validated.
- Validate once at the boundary with one consistent schema path, then convert to typed internal DTOs.
- Re-check invariants at state-mutation boundaries.
- Do not pass raw provider payloads deeper into the system.
- Do not silently default required fields.

## Stack-Specific Rules

For TypeScript or JavaScript changes, load and apply [references/typescript.md](references/typescript.md). Do not load that reference for unrelated stacks.

## State Mutation Discipline

- Keep business rules separate from persistence calls.
- Do not spray ad-hoc persistence updates through handlers.
- Route critical state changes through dedicated transition helpers or structured service methods.
- Enforce preconditions and postconditions inside each transition helper.
- Use transactions for critical multi-document state changes when needed.
- Update `updated_at` on every successful transition.
- Make failed transitions observable in logs and audit paths where appropriate.

## Transaction-Sensitive Work

Load [references/transaction-doctrine.md](references/transaction-doctrine.md) for transaction-sensitive changes. Its canonical proof requirements are part of the Lowest-Cost Implementation Decision, not a separate repair or review stage.

## Retries, Cleanup, and Dependencies

- Bound every retry by attempts or time.
- Make retries observable with logs and counters.
- Provide an explicit fail path or dead-letter path for retry loops.
- Leave no orphaned temp state, leaked leases, or silent leftovers.
- Keep startup, pre-task, and post-task cleanup deterministic.
- Treat a new dependency as a separate justified decision, never as reuse; do not add one when an existing capability satisfies the requirement cleanly.
- Do not introduce a second package manager or second lockfile.
