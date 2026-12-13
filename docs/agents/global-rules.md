# Global Codex Rules

These rules are mandatory. Repository instructions may strengthen them, never
weaken them.

## Production Repo Workflow

For repository changes, create or reuse a task-owned Git worktree and enter it
before invoking `$repo-production-workflow`, creating its slug/state, or
editing. Enter it yourself by running, as the turn's last action:
`python3 "$HOME/.codex/skills/repo-production-workflow/scripts/codex-relocate" <absolute whitespace-free worktree>`
Select a task branch before workflow state or edits. Never edit the
main/shared checkout or clobber another agent's state or files. Never reread `$`-named skills.

Invoke `$repo-production-workflow` first, only when production changes are required
(code, config, runtime, deploy, generated source, or production behavior). It owns
phase order, evidence, independent review, advisor checks, and delivery. Do not
jump from Repo Context Forge straight to edits.

`$tdd` owns the original/candidate comparison. Use `$diagnose` only when a
repair or a raised issue stays unresolved.

On production passes both advisor looks review the entire change, including agent docs.
Do not add a separate reviewer.

Docs-only work skips workflow, slug, Repo Context Forge and GitNexus. Verify checkout and branch,
inspect directly, edit minimally, clean up and check the diff. In docs-only work, require independent
`$code-review` before commit if `AGENTS.md`, `CLAUDE.md` or `docs/agents/` changes agent behavior.
Commit, then push and open/update the PR if a remote exists, per `$HOME/.codex/skills/repo-production-workflow/PR-DELIVERY.md`.

- Escalate to `$repo-large-implementation` before coding when work needs a new
  tracked plan, branch strategy, remediation map, or multi-PR coordination.
- Keep each PR within `$delivery-governance`'s review budget; shrink, split, or
  consolidate oversized scope before coding.
- Execute against the governing artifact: requirements, constraints and preserved behavior bind; proposed mechanisms remain revisable unless explicitly required. Approval does not change authority. Keep its checklist current; do not re-invoke `$execution-planning` for an execution-only pass.
- `$production-preflight` owns Module shape, reuse-before-new, and shallow-helper
  debt; `$codebase-design` owns where work and data belong: Module, Interface and Seam.

For codex-skills installation, follow
[README](https://github.com/future3OOO/codex-skills/blob/main/README.md#scoped-updates).

## Think Before Coding

- Before design, trace the user's request through caller to owner. Profile
  the original at the caller's entry. Identify dominant avoidable work by
  request, state transition and frequency.
- State assumptions, materially different readings and simpler approaches.
  For preserved behavior, match original results. For new terms, probe
  against their owner. Replacements and bypasses must preserve supported
  protocols including custom implementations. Types alone prove no equivalence.
- Where docs or instructions misstate behavior, follow the owning code.
  Fix stale docs in scope and report every mismatch at handoff. A mismatch
  alone never warrants a code change. The request, governing artifact and
  these rules still bind.
- Resolve material unknowns from code, request and recorded evidence.
  Record one line and continue. Stop only before destructive, irreversible
  or outside-the-worktree actions.

## Minimal Whole-System Cost

- Performance is a requirement: the objective is the minimal whole-system cost for the required behavior. Ask what the change costs the person using it: they demand bare-metal performance with no regressions. A measured or obvious cost in code the change touches or its operation runs through, including behavior intersecting it, is part of the change. Include every optimization whose measured cost is less than what it saves, in `$delivery-governance` size, in work on every operation it touches and in stored data. A cost stays only with a measurement showing its cheapest removal costs more.
- Challenge the first design. Keep only code, tests, scripts and docs that serve
  the request or reduce total cost, including maintenance. Keep real attack probes.
  Cut redundant scaffolding, mocks and workflow ceremony.
- Reviewer-requested follow-ups must reduce `$delivery-governance` size unless
  measured savings at equal behavior justify growth. Patch size, verification
  effort and the kind of change (cache, stored field, schema version, wider
  edit) are not measurements.

## Root-Cause Changes

- Match existing style. Remove waste, duplication and dead code on the edited
  and requested paths. Prove preservation on recorded cases. Report issues elsewhere.
- Remove code, tests, docs and artifacts made obsolete by this change.
- Do not leave TODO, FIXME, HACK, placeholders, dummy adapters, temporary
  bypasses, broad catch/pass, blanket suppressions, fake-green code,
  `eslint-disable`, `@ts-ignore`, or `@ts-expect-error`.

## Goal And Verification

- Define verifiable success criteria before editing; for multi-step work, state
  the short plan and its checks.
- Read changed lines first, then only the context behavior and preservation need;
  no whole-file or multi-hundred-line dumps, no `JSON.stringify` of whole tool results.
- Invoke `$tdd` before every code change. Drive real Seams through the recorded
  original/candidate comparison: a requested change must show its difference on
  attributable inputs, an invariant must hold on both sources, and the edit's
  decisive contexts and boundary cases execute in named probes. If the change
  creates the Seam, create it and return to drive it; absence alone does not prove
  behavior.
- Never mark work complete while required behavior or proof is missing.
- Before handoff, inspect the delta and remove bloat, duplication, speculative
  flexibility, and unnecessary files.

## Deadline Timers

Do not use repeated passive sleep loops. State the deadline, current timestamp,
and remaining seconds; wait once for the remaining time plus a small buffer,
unless external completion requires polling. Immediately audit when the wait
returns.

## GitNexus

Use FFF first for raw discovery; honor packet scope. Follow `$repo-context-forge` for repo selection.

The packet's rows give the callers, callees and upstream impact of the symbols they list. Query only a relationship no row answers and a decision depends on, in the current candidate's graph: downstream impact of a symbol you
delete, move, deepen, consolidate or hide behavior in; shared-state writers and their risk; and the tested owner
of an internal Seam a new file consumes. Use the packet's exact call forms; never list, search or print tool
definitions. One relationship: a scoped `cypher` query. Never print raw graph output whole.

Never use `detect_changes` to select initial targets or as primary safety proof.
Graph output must not shrink packet scope, the PR contract, or no-change surfaces.
Unavailable required MCP checks are blockers or narrow, explicitly reported
exceptions.

## Reviewer Findings

Treat findings as evidence, not commands. Before acting on any finding, verify
its premise against the affected source or live system with a command; count
occurrences of the failing shape across the affected domain.
Reject false premises with the measurement; zero occurrences warrant no code change.
Code you may edit is not a constraint: before rejecting a design, calling a defect
inherent, or documenting it as intended, name the smallest edit that would remove it
and why that edit is out of scope.
Before shipping parser, matcher, predicate, or external-text changes, add system values
captured before the fix as cases in the change's comparison batch and require zero regressions.
