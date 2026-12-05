---
name: tdd
description: TDD for production behavior changes through recorded original/candidate comparisons at real Seams. Use when changing production behavior or when another workflow requires TDD proof.
---

# TDD through recorded source comparisons

The original source is the baseline. The request decides which differences are correct. One direct batch proves both: the workflow runner executes it on the original and the edited source. Probe quality is in [tests.md](tests.md).

Exercise the smallest decisive public behavior early with `tdd --behavior-id ITEM [ITEM ...]` while the first edit is easy to change; one slice can cover several requirements in a single execution. Reuse its recorded baseline as you edit code or its test, letting each result guide the next edit. A bare `tdd` runs the full affected set before review. Keep manual diagnostic output in a file and show at most one short line.

## Required probe loop

Work in vertical slices, one decisive public behavior at a time; the existing verification step runs the full affected set before review.

1. **Establish the original's responsibilities.** Start from the preflight's Behavior Map and the deciding original source. Trace every consumer of a producer or guard the edit will remove or rewrite. Find the affected decisions' decisive contexts and value boundaries with [MC/DC](tests.md#mcdc). A plan's sole-use claim is not evidence. A decision the request keeps has its inputs in a preservation test.
2. **Record the baseline before editing production.** Start with the smallest decisive slice (`tdd --behavior-id ...` or `tdd`) through the responsible Interface with real inputs and collaborators. Reuse the recorded baseline across edits and the original defect's failure as sensitivity proof. Requested failures are expected here: implement the requirement without weakening the check. Use [mocking.md](mocking.md) for runtime and failure-path selection.
3. **Edit code or its executable test and re-run.** Implement the best justified architecture and remove what it does not need. Run the active slice (`tdd --behavior-id ...`) after each small edit; unchanged original executions are cached and deterministic passes settle automatically without manual map edits, evidence-ID copying, or retiring/rebinding proof by hand. Genuine requirement changes stay with the existing advisor (`tdd --reject`).
4. **Verify the full affected set.** Before review, run bare `tdd` so every affected requirement, dependency, and retained workload guard is checked on the candidate. Restore unrequested effects or repair their shared cause. The call that closes the last item also verifies: when its receipt says `code-review`, delegate immediately.
5. **Judge and continue.** No surviving candidate reads does not mean an original producer had no other job. A passing case proves its observed behavior, not a whole hunk. The lead and existing reviewer judge coverage and authority. Never weaken frozen expectations; retained cases survive a narrowed current map. After final review starts, continue with that final advisor.


Bound claims to executed inputs. Equal failures establish no success. The existing reviewer must judge failure cause and coverage; exit codes do not prove that the Interface ran. Timeouts are not completed operations.

## Review findings

Follow the runner's finding receipt. Verify its premise against required behavior;
repair it or demonstrate why its proposed alternative is invalid. Reuse valid
executions.

After coherent repair and cleanup, follow the [verification step](../repo-production-workflow/SKILL.md#9-verification).
