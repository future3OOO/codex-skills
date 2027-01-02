---
name: tdd
description: TDD for production behavior changes through recorded original/candidate comparisons at real Seams. Use when changing production behavior or when another workflow requires TDD proof.
---

# TDD through recorded source comparisons

The original source is the baseline. The request decides which differences are correct. A probe proves both at once: the workflow runs it on the original and on the edited source. Probe quality is in [tests.md](tests.md).

A probe is a file in `.workflow-probes/` at its repo-relative path, run from the
checkout root as written, with one `manifest` line: `change: COMMAND` fails on the
original and passes on the candidate; `kept: COMMAND` passes on both; `floor: COMMAND`
passes on the candidate (original decides nothing; cost rules live in `code-quality`);
optional `observe: COMMAND` runs a project shell command under the runtime's profiler
or counter with no check files laid into the checkout (raw output head and exit codes
forwarded). Behavior probes run every case and record each result, print
`WORKFLOW_RESULT=<JSON>` with the kept outputs (or the case names when nothing is kept),
then assert, reporting every mismatch together. Keep manual diagnostic output in a
file (at most one short line).

## Required probe loop

1. **Establish the original's responsibilities.** Start from the approved probes and the deciding original source. Trace every consumer of a producer or guard the edit will remove or rewrite. Find the affected decisions' decisive contexts and value boundaries with [MC/DC](tests.md#mcdc). A plan's sole-use claim is not evidence. A decision the request keeps has its inputs in a `kept` probe.
2. **Probe before editing.** Add what the approved folder lacks through the public Interface with real inputs and collaborators; a `change` probe's failure on the original is its sensitivity proof. Use [mocking.md](mocking.md) for runtime/failure-path selection.
3. **Edit and call the next step.** Implement the cleanest design, removing unneeded code. The workflow tool with args `[]` judges every probe on both versions; the original's runs stand while the folder is unchanged. A probe that is wrong is edited in place; what the contract requires changes only by `dispute`.
4. **Judge and continue.** No surviving candidate reads does not mean an original producer had no other job. A passing probe proves its observed behavior, not a whole hunk. The lead and existing reviewer judge coverage and authority. Never weaken an approved expectation: both reviews read every folder edit.

Bound claims to executed inputs. Equal failures establish no success. The existing reviewer must judge failure cause and coverage; exit codes do not prove that the Interface ran. Timeouts are not completed operations.

## Review findings

A finding is a probe in the folder, open while it fails. Verify its premise against required behavior; repair the code, or show why the probe is wrong by editing it, which the final advisor then reads.
