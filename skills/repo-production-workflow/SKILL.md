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
  For both `complete` and `resolve`, state any `unmet` notes in your final reply
  as requirements the change may not meet; edit nothing for them.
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

When a call returns anything but `complete` or `resolve`, read [FULL-PASS.md](FULL-PASS.md)
in full before acting. Also read it in full before editing the workflow itself.

A fast completion reports the applied tree, measurements and model usage directly. It creates
no ledger or probe folder and needs no follow-up call.

## Delivery

Then commit, push, and open/update the PR when intended for integration, following
[PR delivery](PR-DELIVERY.md) on the current head. Merge only with explicit
maintainer authorization; passing checks and reviews do not authorize merge.

When the completed work is intentionally not delivered as a PR — local-only
config, an estate sync, or work the user told you not to push — report the change
and its verification in the final response and name why no PR exists; no reviewer
gate applies. The pass remains until the next `begin` replaces it.
