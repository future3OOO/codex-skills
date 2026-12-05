---
name: tdd
description: TDD for production behavior changes through recorded original/candidate comparisons at real Seams. Use when changing production behavior or when another workflow requires TDD proof.
---

# TDD through recorded source comparisons

The original source is the baseline. The request decides which differences are correct. One direct batch proves both: the workflow runner executes it on the original and the edited source. Probe quality is in [tests.md](tests.md).

Start with the smallest decisive slice (`tdd --behavior-id ITEM [ITEM ...]`) while the first edit is easy to change, reusing its baseline across edits. Bare `tdd` verifies the full affected set before review. Keep manual diagnostic output in a file (at most one short line).

## Required probe loop

Work in vertical slices; bare `tdd` verifies the full affected set before review.

1. **Establish the original's responsibilities.** Start from the preflight's Behavior Map and the deciding original source. Trace every consumer of a producer or guard the edit will remove or rewrite. Find the affected decisions' decisive contexts and value boundaries with [MC/DC](tests.md#mcdc). A plan's sole-use claim is not evidence. A decision the request keeps has its inputs in a preservation test.
2. **Record the baseline before editing.** Run the smallest slice (`tdd --behavior-id ...` or `tdd`) through the public Interface with real inputs and collaborators; reuse its baseline and original failure as sensitivity proof. Use [mocking.md](mocking.md) for runtime/failure-path selection.
3. **Edit and re-run the slice.** Implement the cleanest design, removing unneeded code. Re-run `tdd --behavior-id ...` after each edit; unchanged baselines are cached and passes settle automatically (use `tdd --reject` only for genuine requirement changes).
4. **Verify the full set.** Run bare `tdd` before review so all affected items, dependencies, and workload guards run on the candidate. The call closing the last item also verifies; when its receipt says `code-review`, delegate immediately.
5. **Judge and continue.** No surviving candidate reads does not mean an original producer had no other job. A passing case proves its observed behavior, not a whole hunk. The lead and existing reviewer judge coverage and authority. Never weaken frozen expectations; retained cases survive a narrowed current map. After final review starts, continue with that final advisor.


Bound claims to executed inputs. Equal failures establish no success. The existing reviewer must judge failure cause and coverage; exit codes do not prove that the Interface ran. Timeouts are not completed operations.

## Review findings

Follow the runner's finding receipt. Verify its premise against required behavior;
repair it or demonstrate why its proposed alternative is invalid. Reuse valid
executions.

After coherent repair and cleanup, follow the [verification step](../repo-production-workflow/SKILL.md#9-verification).
