# Codex Skills Decisions

Project decision record, tracked in Git and kept out of the installed estate.
Record consequential choices and their reasons, not a transcript or per-edit log.
Issue bodies own implementation scope; this record preserves decisions and their
status. New decisions supersede earlier ones explicitly; observations and open
acceptance gaps are not completed delivery.

## 2026-09-29 — Issue 107: rules loaded once, bounded gate output, retained report

**Decision:** [PR #111](https://github.com/future3OOO/codex-skills/pull/111) finishes #107's revised
brief: rules install from `docs/agents/global-rules.md` (loaded once), no decisions-record mandate or
test-owner rule, targeted graph/reading rules, and typed verify printing a bounded summary, a save-to-file
command and a bounded `jq` projection for the complete report kept as compressed ledger parts. Supersedes
the 2026-09-23 "whole report shown" note. **Status:** rebased on main 3f78d26 (PR #121 merged); estate cleanup follows merge
(#107); the pre-existing long-path gate bypass is #122.

## 2026-09-28 — Workflow continuation and readiness repair

[PR #121](https://github.com/future3OOO/codex-skills/pull/121) follows
[issue #95](https://github.com/future3OOO/codex-skills/issues/95). The existing
continuation owner selects consultation, reconsultation or approved recording;
changed drafts receive recovery guidance. Both provider launch modes bind cwd.
These measured repairs replace the earlier help-only proposal and retain the
existing approval transaction. No new phase, validator, Module or skill is added.

The initial preflight-only acceptance was too narrow. A captured issue35 workflow
exposed withdrawal retaining a revalidation flag; a separate CLI probe found
revalidation left TDD passed. The TDD transaction now derives readiness from its
admitted map, replacing competing map/runner decisions. Valid withdrawal clears
revalidation; repeating it recovers older stranded records without changing history.
Phase, cycles and current downstream evidence survive reassessment; source drift
still invalidates evidence. Attacked and finding-owned obligations remain guarded.

Real caller navigation and copied-ledger recovery are distinct proofs. The earlier
paired recorder avoided a 7,524-byte repeat transfer; no runtime speed or universal
agent-autonomy claim follows. Delivery: PR #121; unmerged and not installed.

## 2026-09-28 — PR118 snapshot review correction

Share the existing nonblocking regular-file snapshot policy between design and
preflight inputs, preserving symlinks to regular files. Consolidate declaration
creation in the wrapper; no new transport or tracked test suite. Real FIFO,
snapshot-byte, declaration and cancellation/retry probes own the correction.
Delivery: [PR #118](https://github.com/future3OOO/codex-skills/pull/118), followed
by PR119's separate review corrections. No merge or shared installation.

## 2026-09-28 — PR119 review corrections

Keep edit invalidation in its existing transaction: classify governance separately,
and invalidate acceptance when history is unavailable, even if the pass-start commit
was also pruned. Recover local feedback from the current index and worktree.
CI correction reuse requires a successful integration step and equivalent inputs
from its immutable exported merge tree; a successful cheap run is insufficient.
Keep explicit socket routing and committed mutation receipts. Move native identity
validation to the common fallback; distinguish TDD run phase from workflow phase.
Opaque process input extraction reports its limits, not absence inferred from argv.
Delivery: corrections for [PR #119](https://github.com/future3OOO/codex-skills/pull/119)
passed local proof and technical review. The user approved the +22-source-line
exception for this correction; required CI provenance and invalidation proof stay
intact. Commit/push and remote closure proceed; no merge or installation.

## 2026-09-25 — Editable code is not a constraint

**Decision:** AGENTS.md's findings rules add one sentence: before rejecting a
design or calling a defect inherent, name the smallest edit to code you may
change that would remove it and why that edit is out of scope ("smallest" bars
a strawman edit). It sits beside the premise/occurrence checks, which govern
finding dispositions and, through codex-advisor, architecture-family decisions.
That pointer named the repo's `CLAUDE.md`, which Codex runs do not load; it now
names `AGENTS.md`. Rejected: separate transaction-doctrine, preflight, diagnose
and disposition clauses (one error restated at four sites) and an advisor change
(the advisor raised it three times: SPEC-2, SPEC-F3, SPEC-R2).

**Observed:** The SX no-cut arm (SWE-2 High, reward 1) treated sqlite-utils' own
per-batch `with self.db.conn:` commit as fixed four times: it rejected SAVEPOINT
checkpoints in its design, marked SPEC-2 fixed as "an inherent, documented
limitation" and SPEC-F3 fixed as "inherent to sqlite-utils chunked commits",
and rejected SPEC-R2 because transient batch visibility "cannot be removed
without abandoning streaming inserts". Passing savepoint arms (G5, G6) route
`insert_chunk` through a checkpoint-aware `_transaction()` and still stream: a
second connection saw only row 1 throughout, where the arm exposed each batch.
Killing the process mid `safe_bulk_insert` left rows 1-3 committed under the
arm's backup snapshots and only row 1 under G5 and G6. One arm; the sentence's
effect on agent behavior is unmeasured until an arm reruns.

**Status:** Docs-only [PR #113](https://github.com/future3OOO/codex-skills/pull/113);
independent review clean after two fixes. No merge or installation.

## 2026-09-21 — Session relocation via marker, kill, and resume

**Decision:** [#83](https://github.com/future3OOO/codex-skills/issues/83) is
implemented by a script-plus-shell-loop mechanism, not a protocol handoff.
`codex-relocate` moves a running session's root to the task worktree: it
writes `~/.codex/reloc/<shell-pid>` (worktree, thread, epoch) and
SIGTERM the host TUI, and the `codex`/`codexs` wrapper resumes the same
thread at the worktree in the same pane. Guards: the script refuses when the
launching shell lacks `CODEX_RELOC_LOOP` (prints the profile-correct manual
`resume -C` command, never kills), when the session is already rooted at the
target, when the worktree path or thread id contains whitespace (the loop
reads marker fields space-separated), and the loop ignores markers older
than 900s or missing an epoch.
Verified live end-to-end on a herdr-hosted codexs session and by stub-chain
probes on the shipped files. Sessions launched outside the shell wrappers
(e.g., `herdr agent start`) keep the manual-command path. Scope: the owner
descoped remote-hosted relocation mid-pass (recorded on issue #83) — the
immutable pass intent predates that amendment and names it only as history.

**Scope:** Ships `skills/repo-production-workflow/scripts/codex-relocate`,
the `codex-reloc-loop.bashrc` snippet, the SKILL.md before-`begin`
instruction, and an AGENTS.md clause. `install.sh` unchanged — the snippet is
sourced by the user once; the script path is stable post-install.

**Delivery:** Pass `session-relocate` on `feat/session-relocate`, linked to
#83.

## 2026-09-20 — Native checkout owns hook routing

**Decision:** Supersedes [PR #79](https://github.com/future3OOO/codex-skills/pull/79)'s
session worktree binding. Dispatch and recovery resolve the native hook cwd
through existing canonical Git identity. Remove binding writes/readers and the
unused historical routing reader; retain checkout-local readiness and edit-marker
pruning. Old binding files are inert; no migration or shared-state edit is needed.
[PR #80](https://github.com/future3OOO/codex-skills/pull/80) owns native startup
guidance and removal of the CLI-review workaround.

**Evidence:** Real hook/CLI attacks reproduce wrong-task dispatch and recovery on
PR79; the candidate uses the current checkout despite stale/corrupt binding data,
keeps readiness checks, and no longer borrows a task outside Git. Retained native
parent/child evidence establishes checkout inheritance, not universal agent behavior.

**Delivery:** Candidate on `fix/native-checkout-routing`; review and PR pending.
Shared installation unchanged.

## 2026-09-20 — Task worktrees own dispatch and recovery

**Decision:** Correct PR #50's aggregation of session-associated worktrees.
Validated workflow begin/verify select the explicit task checkout before execution
in the existing session-state area. Dispatch and re-arm share that selection;
read-only queries and completed or cancelled verification cannot retarget it.
Readiness still comes from that checkout's actual workflow evidence. Reviewers
must launch in the task checkout; a shell workdir does not relocate native tools.

**Scope:** Emergency runtime isolation portion of #78 only. Its general skill
instruction repairs remain separate. No shared-estate edits or acceptance waivers.

**Delivery:** Source change on `fix/task-workflow-isolation`, linked to #78.
Shared installation remains unchanged; integration is through the emergency PR.

## 2026-09-20 — Triage preserves outcomes without prescribing ceremony

**Decision:** Tighten [PR #40](https://github.com/future3OOO/codex-skills/pull/40)'s shared brief contract: preserve requested behavior
and proof, leave methods to the implementer unless necessary, and reject invented
or contradictory obligations. Keep user restrictions scoped and one authoritative
brief. This supersedes copying a separate delivery condition into every brief.
Efficiency means improvement over the stated baseline at equivalent correct outcomes.
AGENTS.md requires less ceremony and net code reduction in review follow-up commits.

**Status:** [PR #80](https://github.com/future3OOO/codex-skills/pull/80) open; documentation only.

## 2026-09-20 — Hook merge reconciles managed entries

**Decision:** The installer's hooks.json merge now removes every installed
copy of a managed command before appending managed groups. The previous
command-keyed append-only merge could never update an installed hook's
matcher, event, or timeout: `7198082` widened `rcf-intake-gate`'s matcher to
agent-spawn tools and any estate installed before it still fires only on
`Bash|apply_patch`. Replace-our-set also fixes event moves and managed-hook
removal; foreign entries (gitnexus) survive untouched.

**Status:** pending PR. Real installer probes on isolated `CODEX_HOME`: stale
matcher updated, wrong-event copy removed, foreign hook preserved, fresh
install complete, second run idempotent.

## 2026-09-20 — Interpretation evidence stays with the Behavior Map

**Decision:** [Issue #65](https://github.com/future3OOO/codex-skills/issues/65)
retains material readings, concrete inputs and governing authority on the existing
map item. The existing selected-source reader and proof admission own bounded
input extraction: represented, missing or unresolved. No separate inventory,
command, checker Module or semantic classifier. Insufficient GREEN proof is
editable through ordinary reassessment; pending carries no current settlement
authority. Reuse sufficient proof and preserve immutable history. Finding policy
remains with #64. Recording a current review refreshes its tree binding even
while findings remain open; freshness does not imply approval or require a
separate acknowledgement.

**Observed:** Retained real-CLI probes exercise missing-input refusal, proof reuse,
affected-only reassessment, pending interpretation recovery and linked closure.
These establish recorder capabilities, not independent semantic discovery or
completed-task efficiency.

**Status:** [PR #84](https://github.com/future3OOO/codex-skills/pull/84) is open
as a normal PR at the user's request, with acceptance gaps disclosed. The local
restriction forbidding direct GREEN-to-pending was reverted before push; it was
an incorrect interpretation of the objective. Current-head review corrections
and final advice remain pending. No merge or shared installation is authorized.

## 2026-09-21 — Investigate decisions within the existing preflight

**Decision:** Keep the user-approved reachable-domain and deciding-operation
investigation in `production-preflight`'s `authoritativeContract`, linked by TDD.
Challenge conventional wording and establish authority or expose uncertainty
before dependent implementation. This supersedes retaining the earlier wording
unchanged and the discarded schema-document split. No new document, field, table,
quota or stage. Existing interpretation metadata carries divergent readings.

**Observed:** The cold-start lead omitted the value-domain investigation. Its
later prompted analysis is not independent discovery proof. Wording review found
no new material issue; behavioral verification of the refinement remains open.
The earlier partial comparison used baseline 1,710,315 tokens / 418 seconds and
candidate 2,111,452 tokens / 441 seconds: increases of 23.45% and 5.50%, not savings.
Neither arm reached a complete correct endpoint, so it proves no end-to-end gain.

**Status:** SPEC-4 efficiency and SPEC-6 independent discovery remain unresolved.
The user's removal of Codex S time/token caps supersedes earlier budget limits;
comparisons use only codexs, with each arm's skills/runtime frozen and no prior
trial answers supplied. Benchmark advisor and paid fallback restrictions remain.
Implementation review
and mandatory final advisor are authorized, but no component check or PR delivery
waives missing acceptance. Detailed retained evidence is in the issue65 evidence
directory and the PR; it is not a second governing contract.

## 2026-09-20 — Installer cleans previously-leaked artifacts

**Decision:** Extend the installer's already-live cleanup `find` with
`*:Zone.Identifier`. The rsync exclude stops fresh copies only; artifacts
installed before it landed stay stranded without `--delete`. Raised as a
legitimate P3 on PR #72 and deferred to this follow-up.

**Status:** pending PR. Real installer probe on an isolated dest: planted
stale artifacts under dest skills/ and hooks/ removed, source artifact not
copied, install exits 0.

## 2026-09-20 — Critique delegate inherits the parent's model

**Decision:** `execution-planning` critique spawn uses `agent_type=default`.
The `router_deepseek_deepseek_v4_flash` pin (ported Sep 12) resolves only
under the codex-router provider; under a ChatGPT-account session the spawn
400s with "model is not supported." `default` inherits the parent model —
still deepseek under codexd, codex-family otherwise. Provider-conditional
model pins are banned from skill text, and `estate_xform.py` no longer
generates one: the codex TOKENS map now sends `general-purpose` to `default`
and `Explore` to `explorer`, so the next upstream sync cannot re-embed it.

**Status:** pending PR. Reproduction: rollout record shows the errored
spawn (`design_critique`, 400 invalid_request_error); the same call with
`default` cannot hit the provider check. Verified the sync path end-to-end:
`estate_xform.py to-codex` on upstream `subagent_type=general-purpose` now
emits `agent_type=default`.

## 2026-09-20 — Installer excludes harness-owned system skills

**Decision:** Exclude harness-owned `.system/` and WSL `*:Zone.Identifier` artifacts
from installation rsync.
An ignored source tree reproduced exit 23 under concurrent directory removal.
The one-line exclusion completed installation with identical non-system outputs
and preserved `.system`. Maintainer directed a targeted fix without a full pass.

**Status:** [PR #72](https://github.com/future3OOO/codex-skills/pull/72).
Real N/N+1 installer probes passed; no new tests or shared installation.

## 2026-09-20 — Workflow-first instructions and real attack probes

**Decision:** Put Production Repo Workflow first in AGENTS.md; use named sections
instead of the retained §7/§8/§9 numbering from PR #70. Make unit tests real
behavior probes and retain necessary attacks while removing redundant test code.
Drive existing Seams after runtime setup; when creating a Seam, return to drive
its actual behavior. Absence alone never proves it. This supersedes the earlier
proof-gap stopping instruction. Condense reviewer handling around measured
findings, current-head closure, task acceptance, and linked-issue closure after merge;
remove PRD requirements.
README owns codex-skills installation policy; replace its duplication in reusable
instructions with one codex-skills-only link that resolves from checkout and estate.
AGENTS.md owns isolation before workflow invocation or state creation; the skill
links to that rule.

**Observed:** A native instruction probe required real return-through-Seam
execution for both a new CLI operation and an existing filesystem operation.
This is bounded interpretation evidence, not proof of a product implementation
or universal agent compliance.

**Status:** [PR #71](https://github.com/future3OOO/codex-skills/pull/71)
merged as `6cd2955`; maintainer reports estate installation verified. Removed
its clean local worktree and branch after confirming tree equality with main.

## 2026-09-20 — Triage briefs follow the repository workflow

**Decision:** [PR #40](https://github.com/future3OOO/codex-skills/pull/40)
uses one compact contract for triage and `to-issues`. Briefs point to AGENTS.md
for execution; triage starts no implementation workflow. Preserve whole-objective
real N/N+1 proof for changed or affected behavior; use artifact proof only for
genuinely non-behavioral work.
AFK describes implementation autonomy, not merge or installation authority.
This supersedes unconditional behavioral-proof wording in the draft templates.

**Observed:** Matched native drafting on the old and revised triage documents
both kept a docs-only correction lightweight and a production review correction
in its existing pass. The revised `to-issues` entry point emitted the shared
contract and retained authorization limits. These are bounded drafting cases,
not proof of universal compliance or a measured reliability improvement.

**Status:** Updated against merged PR #70 in an isolated worktree. No runtime
changes, merge of PR40, or shared installation. The PR records drafting evidence
and review results; consistency checks alone do not prove agent compliance.

## 2026-09-19 — AGENTS.md as the workflow's minimal entry point

**Decision:** Keep mandatory invariants, invocation, graph-coverage obligations,
and reviewer completion in AGENTS.md. Remove duplicated startup, packet, and
post-edit procedures; existing workflow/RCF skills own those, README owns
installation. Preserve the installed-wrapper restriction and §7/§8/§9 ownership
references. Remove the nonexistent optional reviewer-roster reference.

The maintainer's final verification rule supersedes both the automatic local
full-suite fallback and this pass's blanket ban: default to affected-surface
tests alongside real N/N+1 attacks. A full suite requires necessary coverage
that targeted checks and available CI cannot provide. Maximize real attack
coverage; never weaken behavior, preservation, or proof for fewer lines. Assume
the first implementation is bloated and retain the least production/unit-test
code that fully meets the objective. Select a task-owned worktree before workflow
invocation, slug/state creation, or edits; preserve other agents' state and files.
Start the production workflow only for required production changes, never docs-only work.

Supersede automatic per-fix/per-review workflow resets: related corrections stay
in the task pass; reuse applicable evidence and rerun invalidated gates. Complete
after reviewer closure so the terminal-state rule cannot force restarts mid-task.
Invoke TDD for every code change; require real-Seam RED/GREEN for behavior changes
and preservation proof for refactors. Diagnosis remains mandatory before bug fixes.

**Status:** [PR #70](https://github.com/future3OOO/codex-skills/pull/70), docs-only.
The PR carries independent review, current-head checks, and dispositions. No
runtime change, merge, or installation; agent improvement is not established
by documentation review.

## 2026-09-14 — Require preflight advice

**Decision:** Require advisor advice before the initial production preflight. Supersedes the
optional scope/design exception that allowed the [#29](https://github.com/future3OOO/codex-skills/issues/29)
continuation to omit advice. The workflow and advisor instructions own this rule.

**Status:** Proposed in [PR #51](https://github.com/future3OOO/codex-skills/pull/51);
not merged or installed in the shared estate.

**Private development estate:** The maintainer requires candidate skills/runtime
to run from a private installation during development. Seed N and N+1 from one
global snapshot, keeping N's installation fixed and their runtime state separate.
Use Bubblewrap process bindings and a task-local refresh script for candidate
installation. PR50 exposed stale parent hooks despite updated files; native
restart under the private bindings and loaded-consumer verification are part of
testing when consumers retain old code.
README owns the installation guidance; shared delivery still requires authorization.

**Comparison ownership:** Production Code owns real N/N+1 behavioral verification
and conditional A/B cost comparison at equivalent work and correctness; TDD links
to that rule. Reuse the same operations rather than adding another test stage.
TDD uses the real N/N+1 operations as its proof and retains the probe where practical;
additional checks must earn their place and cannot replace production acceptance.
Keep the explicit N/N+1 and conditional A/B pointer in tests.md for local visibility.
The recorder reference separates ordinary recording from recovery, retaining command
binding and attribution limits while removing duplicated lifecycle and parser detail.
Repository target resolution applies to pytest/unittest, not direct installed probes.
Included in PR #51; wording review does not establish measured agent improvement.

**Execution setup:** PR #51 requires verified baseline/candidate execution before
measurements or production edits, reusing project environments and refresh commands.
This generalizes private development to downstream projects; README owns only
Codex-specific setup and links to Production Code's comparison rules.
Independent instruction review and diff checks passed; PR51 skills and TDD references
are installed and hash-verified privately. The interrupted experiment does not establish
PR51 agent improvement.

## 2026-09-14 — Issue 29 candidate-estate continuation

**Decision:** Continue [#29](https://github.com/future3OOO/codex-skills/issues/29)
on [PR #50](https://github.com/future3OOO/codex-skills/pull/50), reusing the
[disposition audit](https://github.com/future3OOO/codex-skills/pull/50#issuecomment-5659789835)
and applicable proof. The maintainer's rejection supersedes the earlier broad
readiness claim; a completed ledger or advisor verdict is not acceptance.
Keep implementation and proof with the lead, independent review fresh initially
and reusable on return, and dispatch enforcement at the existing hook. Preserve
executed verification and dispositions while unfinished proof still blocks review
and completion. Do not restore obsolete early-verification refusals.

**Decision:** Repair the reproduced routing failures at the hook: retain session
associations outside Git and filter unrelated repositories before reading their
ledgers. Refuse explicit reconsult without an existing SID at the wrapper's
session-selection owner. Add the observed flattened native tool names to the
existing matcher: the shipped matcher missed real native calls. Keep ordinary final-review session creation. Extend
existing tests for held-disposition continuation; no additional recorder repair
was needed. Preserve the previous lead's worktree and uncommitted record.

**Decision:** At the existing invalidation transaction, preserve accepted proof
when its recorded tree still matches disk. The actual external review handoff
was misread as a shell edit and cleared valid receipts. Reuse the existing tree
binding comparison; broader shell parsing remains with #42. A captured-command
A/B through the installed hook now retains proof while real content, mode and
deletion changes still invalidate it. The existing lifecycle test now makes an
actual file edit before asserting invalidation.

**Observed:** This continuation runs in the private candidate estate based on
`c76f43b`, with verified hook/CLI/skill bindings and isolated native/workflow state.
Routing and missing-SID checks have RED/GREEN proof; held-disposition continuation
and corrected CI assertions pass. Dispatch preservation was baselined after the
routing edit and is explicitly late. A test-driver setup error did not count as
proof of the defect; its failed attempt remains in history.

**Status:** Installed A/B proof, current verification, retained independent return
review and final advisor review passed. The parent restart corrected its stale
matcher: actual pending dispatch was denied and verified return review admitted.
The actual external handoff retained verification; real edits still invalidate it.
The captured 18-case native identity corpus has zero regressions. The independent
reviewer confirmed both original live findings corrected; final advisor returned
commit-ready. Current-head CI and remote reviewer completion remain pending.
Private-estate refresh is authorized; shared installation and merge are not.
This is separate from PR #45, merged at `dfb0159` with its own installation receipt.
No PR #50 merge or shared installation has occurred.

## 2026-09-14 — Revert issue 30 pending third-party review

**Decision:** At the maintainer's explicit request, revert
[PR #43](https://github.com/future3OOO/codex-skills/pull/43) in the repository
and open a new, unmerged GitHub PR for the project's third-party reviewers.
Agent review is not the requested independent review. This supersedes the
prior delivery decision for [#30](https://github.com/future3OOO/codex-skills/issues/30).

**Status:** The mechanical revert restores the exact pre-PR tree before this
record. The installed estate is deliberately unchanged, as instructed; no
installation or backup restoration is part of this recovery. The replacement
PR must remain unmerged pending the maintainer's review and authorization.
Original implementation and evidence remain available from PR #43.

### PR #45 receipt-attribution repair

**Decision:** Correct independently reproduced SPEC-1/2/3 at the existing
unittest parser: require effective verbose mode, accept native docstring reports,
and apply execution/marker checks to the selected terminal failure after report
consistency checks. Accumulated counterfeit and description failures supersede
the intervening row-search guards: consume native progress without skipping
unrecognized text and reuse the existing terminal reader's framed block starts
for attribution and failure counts. Leave genuinely ambiguous merged output to
the existing direct execution route. The executor and receipt format stay unchanged.
Direct whole-batch RED keeps its existing requirements.
Measured flushed-output and class-fixture cases extend the same coverage.
Later independent CLI reproductions establish two manifest-sampling exceptions
and lost baseline-command recovery after supersession. These supersede the
initial report's unconfirmed sampling assessment: use the existing refusal path
and retain the baseline command in its existing producer proof, without retries
or another store.
The delivery skill now states explicit maintainer merge authorization separately
from review completion, addressing the prior unauthorized merge.
The later workflow correction keeps outcome and verification rules in
`production-code`, applied independently by `code-review`. It removes the
production-code instruction to commit/push directly. Code review is a prerequisite
for the final advisor’s push/open readiness decision; the owner authorizes merge.
Self-cleanup and later GitHub review cannot replace the code-review step.
Candidate-loaded lead behavior and return review must validate these reusable
instructions; demonstrations prompted by the maintainer alone do not establish
that agents follow them.

**Status:** Consolidated parser verification and return review remain in progress;
earlier passing examples did not establish the attribution correction. The real
N/N+1 direct-route comparison retains pending ambiguous claims and then completes
their RED/GREEN with two additional executions on each runtime. Unambiguous native
receipt reuse remains a preservation requirement of
[PR #45](https://github.com/future3OOO/codex-skills/pull/45). Issue #30 remains open;
neither merge nor installation is authorized. This repair has not changed the
installed estate; another agent owns its triage changes. This does not supersede
the rollback/review decision above.

## 2026-09-14 — Triage requires whole-objective N/N+1 proof

**Decision:** Extend [PR #40](https://github.com/future3OOO/codex-skills/pull/40)'s
compact installed triage contract. Every brief requires real before/after
operations covering the requested outcome, affected paths and preservation.
Agent/workflow claims require actual agent execution; component tests cannot
stand in for that outcome. The brief carries the lead's pre-delivery evidence
condition, including quick overrides. No new runtime gate or test framework.

Selected guidance from the upstream `claude-skills` triage skill adds
concept-based reuse discovery, keeps already implemented behavior out of the
rejection knowledge base, and scopes PR briefs to gaps in the existing
contribution. These live at the existing owners — `skills/triage/AGENT-BRIEF.md`
for the brief contract and `skills/triage/OUT-OF-SCOPE.md` for the rejection
record; upstream's longer template, invocation restrictions and automatic
`wontfix` classification are not imported.

**Observed:** Fresh native-agent drafting against the installed baseline already
required lead-run evidence before shipping but allowed a verified commit and
omitted explicit loaded-target/affected-domain comparisons. The same request
against the revised skill produced those comparisons and refused delivery
commit/push on CLI/CI results alone. This is one bounded agent-output comparison,
not a guarantee that every future agent will comply or proof of #30's repair.

**Status:** Rebased onto main `b9634fe`, preserving merged work and decision
history. The PR carries the final review, delivery and scoped-installation status.
At the maintainer's explicit request, installed only the three changed triage
files from PR40 head `35c2cc8` before merge. Each installed file matched that
source exactly; all other triage files were unchanged. Prior files and the
source/path/hash receipt are in
`~/.codex-backups/20260914-004922-pr40-triage-slice/`. The 09-19 estate
refresh from the merged PR #69 head restored pre-PR40 triage files, so the
installed estate no longer carries this contract; merged-head reinstallation
is required for it to be live. This installation did not establish reviewer
completion or authorize merging PR40.

## 2026-09-13 — Same-item RED command correction

**Decision:** [#35](https://github.com/future3OOO/codex-skills/issues/35) extends
the existing pending disposition for a RED contract item. Release its current
proof and matching active-cycle binding in the existing annotation transaction;
retain contract identity, finding references, immutable observations and other
items. Corrected proof still uses ordinary RED/GREEN validation. No new command,
schema, store or workflow reset is needed.

The original issue and agent brief remain the recorded workflow contract. The
maintainer authorized a focused code intake after Repo Context Forge mistook
fixture names and document fields in that brief for required source symbols.

**Status:** Implemented on `fix/issue35-red-command-correction` in a separate
worktree. Public CLI tests cover recovery through completion, proof refusals,
history, neighboring cycles and stale-run rejection. The issue's delivery PR
carries final verification, scoped installation and reviewer completion results;
no Claude backport or other #30 work is included.

## 2026-09-13 — Minimal triage contracts

**Decision:** Every issue and agent brief produced by triage leads with the
observable target objective and a code-grounded smallest sufficient change.
Verification covers that objective and affected existing behavior. Replace the
long brief template and repeated examples with one compact contract.

**Status:** [PR #40](https://github.com/future3OOO/codex-skills/pull/40),
`docs/triage-minimum-change`. Global installation is not part of this editing pass.

## 2026-09-13 — Selected Claude PR254 capacity port

**Decision:** Port only merged Claude PR254 (`b3e4648288b66d510beb8a29f0349817e9ec05da`):
`skills/repo-context-forge/scripts/bootstrap.py` and its existing
`hooks/tests/test_repoforge_workflow.py`, using `scripts/estate_xform.py to-codex`.
Both Codex files matched the transformed upstream parent exactly. Keep
`.upstream-sync` unchanged because this is a selected port, not a full sync.
Preserve native Codex delegates, the runner and workflow evidence owners.

The account-scoped capacity slots are shared by Claude and Codex on this host;
per-HOME registry locks remain separate. The producer-death/indexer residual
remains owned by GitNexus #25, as documented in PR254.

**Status:** Ported on `port/claude-254-intake-capacity`; the delivery PR carries
measured source and installed-entrypoint acceptance. Tests and this decision
record remain repository-only; scoped installation changes only the adapter.

PR36 review reproduced higher-index reservations being ignored after capacity
shrink, early test-coordinator release, and memory tests skipped without the
canonical producer. The Codex repair counts all held slots under a short
admission lock, releases the coordinator after test cleanups, and guards only
tests that require the missing producer. The stronger count-and-claim protocol
requires updated participants: older Claude adapters in separate HOMEs need a
later backport before sharing that guarantee. This pass updates only Codex.

## 2026-09-13 — Native Codex delegation defaults

**Decision:** [#32](https://github.com/future3OOO/codex-skills/issues/32) uses
native `explorer` specialists and fresh `default` code-review delegates with
normal native model selection. Preserve review, recording and continuation
requirements; explicit router definitions and provider configuration stay outside
this change.

**Status:** Implemented on `fix/issue32-native-delegates`, based on the decision
record branch. Live separate-worktree acceptance, review and scoped installation
are required before delivery; the issue PR carries their measured results.

## 2026-09-13 — Implement in Codex first

**Decision:** Complete the workflow improvements in codex-skills, then fold the
reviewed changes into claude-skills. The maintainer explicitly selected this
order. Existing Claude issues and open PRs provide reusable designs,
implementations and evidence; their merge is not a prerequisite for Codex work.

**Status:** Reflected in [Codex #30](https://github.com/future3OOO/codex-skills/issues/30).
Triage is complete; implementation and installation are not. This supersedes any
earlier assumption that these changes must first ship in Claude.

## 2026-09-13 — Separate correctness from workflow friction

**Decision:** [#29](https://github.com/future3OOO/codex-skills/issues/29) owns
contract-grounded expectations, actual N/N+1 Seam attacks, affected-domain
coverage, preservation and repair-lineage judgments.
[#30](https://github.com/future3OOO/codex-skills/issues/30) owns evidence handling,
recorder correction, unnecessary execution and transcription, and recovery/context
overhead. Coordinate their shared workflow-skill edits without duplicating rules.

Correct production behavior is the objective; green workflow state follows its
proof. Reuse applicable executed receipts and drivers, preserving target binding,
unique assertions, honest failures and independent review. Do not reduce proof to
reduce runtime or findings. No new stages, generic framework, duplicate suite,
mandatory full skill rereads or test/map/finding quotas.

**Status:** #30's implementation brief is published with `enhancement` and
`ready-for-agent` labels. The brief includes real N/N+1 acceptance operations;
those operations have not been executed against a revised implementation.

## 2026-09-13 — Runtime source and installation provenance

**Observed:** Codex `main` at `e2e8a79759c3faccb2847afc0fdf855616dd271c` is a
skills mirror without the hooks/ledger runtime. Published `port/estate-parity` at
`315278f833f7ea46b3e64247e04cf916610a5c86` contains that source, introduced by
`dbb76ec`; `.upstream-sync` identifies Claude
`972411ab0dc76cc297ee94efe8380abcda558136`.

All 15 tracked `hooks/lib` files matched both installed `~/.codex` and CX1X's
`codex-resume-home` byte-for-byte during triage. AGENTS, code-review and workflow
skills also matched. The branch's `install.sh` defines project-to-estate copying,
backups, test exclusions and managed hook merging. Byte equality and this route
do not establish the exact historical installer invocation; its receipt was not
located. No parity PR was open when checked.

**Decision:** Reuse the existing parity lineage and land its reviewed foundation
before dependent runtime changes target main. Reconcile intervening edits; do not
reconstruct the port or overwrite the estate wholesale. Later scoped installation
must name its source revision, preserve unrelated installed changes and verify
the installed behavior. `scripts/sync-to-upstream.sh` is the existing selected-path
route for a later Claude backport, not a command run during this triage.

## 2026-09-13 — Reuse existing Claude work

**Decision:** Reconcile existing owners and candidates instead of building
competing mechanisms. The following statuses were checked during triage:

| Work | Contribution and remaining boundary |
| --- | --- |
| [#245](https://github.com/future3OOO/claude-skills/issues/245) | Existing design for obligation resets, verification recovery, receipt references, producer-owned facts and multi-item execution. Its separate scheduling work is not automatically #30 scope. |
| [PR #254](https://github.com/future3OOO/claude-skills/pull/254), open at `26706957` | Implements part of #245 item 4: memory-bounded intake admission across isolated HOMEs at the bootstrap resource owner. Reuse the candidate and capacity/lifecycle attacks. It does not deliver the remaining recorder/evidence work or portable scheduling. The duplicate runner-side memory cap was removed. |
| [PR #248](https://github.com/future3OOO/claude-skills/pull/248), open at `341b20c4` | Implements bounded reviewer continuation in two skills, addressing [#238](https://github.com/future3OOO/claude-skills/issues/238) on top of [#232](https://github.com/future3OOO/claude-skills/issues/232). Current source assigns TDD recording to the lead and only assigned targeted verification to the delegate. Reuse the actual diff, not stale model/ownership wording. Native acceptance remains partial. |
| [#252](https://github.com/future3OOO/claude-skills/issues/252) | Owns existing summary, selected-status and compact-receipt improvements. Reuse those owners without another projection/store. |
| [#250](https://github.com/future3OOO/claude-skills/issues/250) | Separate admission/edit-hook gaps. Verification or continued review with open findings is not automatically a defect; completion must remain blocked where required. |

Claude PRs #241 and #247 are already inherited by the parity source: preserve
their governance, identity, interleaving and intake-lock behavior. Same-registry
native concurrency still requires the separately owned GitNexus #25 correction
to be installed and verified. PR-reported results are not fresh Codex acceptance
or evidence that an open candidate is installed.

Adapt reused changes to Codex's actual harness permissions and recording ownership.
Do not copy Claude model/frontmatter assumptions or change providers as a side
effect. Later backports should carry only the remaining Codex delta.

## 2026-09-13 — Evidence boundaries

**Observed:** CX1X's audited resumed window is physical JSONL lines 2958–7416,
2026-09-13 02:50:22–04:59:52 UTC. Earlier records are inherited CX1 history;
later activity was not covered. G5, G6 and D8 provide comparisons; D3 stopped
before review-return repair and does not.

Real failing tests often preceded repairs. Missing repeated skill loads does not
establish missing TDD. Passing examples failed to establish domain coverage or
preservation; some expectations were narrowed to the implementation. Recorder
traps caused undo/reapply and obsolete competing obligations, while real product
defects remained. Counts and cached-token usage do not establish a waste fraction.
Graph-cleanup invalidation and the annotation episode need mechanism reproduction
before a runtime fix can be justified.

Retained evidence root: `/home/prop_/dswe-run-issue95`.
The primary transcript is
`armCX1X/codex-resume-home/sessions/2026/09/12/rollout-2026-09-12T23-42-32-01a0956d-2212-70e0-b6a5-baa75d0ea1da.jsonl`.
`cx1x-review-lineage.py` and `cx1x-review-lineage-results.json` contain the retained
N/N+1 comparison. The two issues carry measured outcomes so implementation need
not reconstruct the benchmark. The host's `codex-production-proof-workflow-prd.md`,
`codex-review-contract-issue.md` and
`/home/prop_/projects/claude-skills/decisions.md` supplied additional context.

**Decision:** Keep unavailable evidence explicit. Triage does not authorize
benchmark repairs, changes/stops to arms, ledger rewriting, credential inspection,
installation or Claude backporting. Creating this Codex decision record is a
separate documentation request; it does not start #29/#30 implementation.

## 2026-09-13 — Preserve historical calibration across the port

**Observed:** PR #31's CI failed because a fresh Codex clone lacked the original
Claude calibration commits. Fetching the history exposed a second failure: the
vendor transform had changed P1's captured shell literal while retaining its
original digest. Both failures also predate the decision-record changes.

**Decision:** Fetch the original case-G commit into a calibration ref before both
CI lanes; its ancestry includes every required corpus and classifier oracle.
Restore the original literal and protect the calibration test through the existing
manual-sync list. Preserve all pinned digests, result assertions and honest failures.
The maintainer authorized this CI repair separately from #29/#30 implementation.

**Status:** The maintainer explicitly requested merging PR #33 first; it is merged
into `main` at `c969291`. PR #31 now targets `main` and carries this repair. All 90
quality-gate tests pass after deleting five obsolete modules retained from the
initial mirror, absent upstream and unreferenced outside their own set. The original
2,825-line ceiling remains unchanged. The integrated runner also exposed an offline
Claude-provider prune test invoking the new Codex default; explicitly select its
intended provider and preserve its pointer assertions. Independent review and CI
completion remain pending. No estate installation or benchmark-arm changes are
part of this repair.

## 2026-09-13 — Reuse identical pending advisor obligations

**Decision:** [#37](https://github.com/future3OOO/codex-skills/issues/37) reconciles
validated findings inside the existing recorder transaction, using current pending
state and referenced intakes. Compare all four finding fields within the
workflow/stage/producer/verdict context. Retain canonical lifecycle references,
ownership and progress while recording each accepted observation. Mixed intakes
register only new obligations; dispositions require a canonical registered pair.
No schema, hash, CLI, approval or workflow-stage changes are needed.

**Observed:** The captured preflight response produced pending counts 1, 2, 3
through the public CLI on main, even when the three observations shared one
evidence ID. Timestamp variation is not required for the defect.

**Status:** Implemented on `fix/issue37-pending-findings` from fresh `origin/main`
`04aa084`. Public CLI RED/GREEN covers repeated and concurrent retries, mixed
findings, preserved ownership/progress, and refreshed-final completion. Both appeal-read regressions have CLI RED/GREEN proof. All eleven acceptance
tests, the full integrated suite, lint and typed gate pass. Fresh native review
and final Codex Advisor review have no findings; earlier measured findings are
fixed. Scoped installation and PR delivery accompany this verified change; the
linked issue/PR owns remote check and reviewer status.

## 2026-09-15 — Issue 54 closure authority at the TDD recorder

**Decision:** Correct [#54](https://github.com/future3OOO/codex-skills/issues/54)
at the existing evidence-to-status owners, not with a new stage, terminal state
or semantic-inference subsystem. `tdd_surface.evaluate_red` records what a runner
RED observed apart from its marker (`redProof.observation`, object addresses dropped;
`redProof.site`, the last test-side frame `path:line` plus that source line, or
the non-runner command).
`tdd_workflow._run_tdd` refuses a RED whose observation another item's RED already
recorded (an explained assertion anywhere; an unexplained one at the same site)
and refuses a pending contract item's passing RED-phase run once any production
path changed in the pass; preservation keeps its executed candidate-observation
routes (late baseline, flagged revalidation), labelled late, while a prose
`already-satisfied` preservation item is unresolved until an executed run records
its baseline (`--not-required` and `complete` name it); `tdd-map` refuses
`revalidate` on a never-settled pending item; a reopened item's retained RED is
history, not ownership, so another item's identical initial probe is admitted. `summary` names items whose
REDs rendered the same failure at different sites. Root `conftest.py` is test-like
for the shared path classifier. Skill text (tdd, recorder, tests, preflight,
production-code, workflow step 6, code-review) carries the one-entrypoint-absence
rule, the closed late-baseline route and implementation-derived revalidation.

**Reason:** The captured CX2 ledger shows ten items admitted RED through one
helper assertion at `tests/test_safe_import.py:37`, two CLI items admitted on the
absent route's exit code, and three items plus one re-entry closed
`already-satisfied` from passing runs after `sqlite_utils/db.py` and `cli.py`
changed. Replaying the corrected admission over those 22 distinct valid REDs
refuses 11 of the 12 inherited ones (BM_CLI_SAFE remains the CLI route's own
first RED) plus the non-runner pair's second item (same script, identical
observation) and none of the 10 honest runner REDs; the baseline rule refuses the
contract item BM_SQLITE_INTERRUPTION and admits the preservation items late.
Rendering-only identity was rejected because this repository's own unittest
probes for independent attributes render identically (`1 != 2`); location-only
identity misses ten of twelve; independent review added address normalisation,
test-side sites, full explanation levels with prefix matching and non-runner sites.

**Observed limits:** The runtime cannot certify semantic reach. Two escapes stay
with the skill rule and review: an entrypoint-absence RED re-taken at a different
unexplained site (labelled by `summary`), and the recorder cannot judge whether a
changed production path affects the baselined behavior, so any changed code path
refuses. A non-runner RED's site is its command, so the same command observing the same
failure cannot open a second item (CX2's rewritten repro script pair is refused).
A unittest helper living in a non-test module gives each caller its own site, so
such REDs are admitted and only labelled; the CLI pair (one explanation extending
the other) is likewise labelled, not refused.
The entrypoint-absence allowance is first-recorded, not contract-based: no field
in the item shape names the entrypoint owner (`kind` is contract/preservation), so
the recorder admits whichever item records that observation first and refuses the
rest; `skills/tdd/SKILL.md` says "exactly one atomic initial behavior that requires
it", which the recorder does not enforce (in the replay the winner was
`BM_SAFE_RESULTS`, a results item). The counterfactual rule (a guarantee that could
fail while the initial behavior passes cannot inherit) is stated to the agent by the
skill; the recorder enforces only its mechanical subset, observation equality, so
REDs stopping at distinct preconditions are admitted. Neither shape occurred in the
corpus or N1; both stay recorded limits rather than new state (#54 follow-up).

**Decision (acceptance claim, Done-when #2):** "11/12 refused, one labelled"
satisfies only the recorder subcriterion. The `Shared RED observation` label is
diagnostic; it does not itself prevent GREEN or completion. Semantic reach is
decided by review through the existing finding lifecycle: `code-review` records
the label as a Spec finding, `BM_CLI_SAFE` stays pending until re-driven through
safe insert/upsert/bulk behavior, and `BM_USERS`/`BM_AUDIT` both stand because
their tests observe distinct calls. That reviewer behavior is not demonstrated in
the installed replay, so PR #56 references #54 without closing it. No
entrypoint-ownership field is added: agent-authored state would not establish
reach; a structured review acknowledgment is a separate correction if replay
shows reviewers miss surfaced pairs.
In this pass the installed (N) recorder recorded seven items `already-satisfied`
from passing runs after `hooks/lib/*.py` had changed: contract
`BM_REFUSED_RED_CLOSES_NOTHING` and preservation `BM_FIRST_RED_OPENS_SLICE`,
`BM_OWN_RERUN_AND_DISTINCT_SITES`, `BM_FLAGGED_REVALIDATION_BASELINE`,
`BM_CLEAN_BASELINE_ADMITTED`, `BM_NONRUNNER_RED_UNCHANGED`, `BM_REUSED_RED_UNCHANGED`.
The contract closure is the mechanism the correction closes (the candidate
recorder would refuse it); its guarantees (GREEN refused without RED, refusal
durable, completion blocked) are pre-existing behavior the test exercises. The
six preservation items' executed proof is the full suite green on the final tree
(verification evidence-9e0dea73f257c61172e5ffb79590223d).

**Status:** Implemented on `fix/issue54-closure-authority` in the isolated
worktree with RED/GREEN attacks through the workflow CLI, the CX2 corpus replay
and the real N/N+1 operation on the private estates (`~/.local/share/codex-estates/issue54`:
one snapshot seeded into N and N+1, bwrap-bound at `~/.codex`, global estate
read-only, separate sessions/caches/workflow state; `refresh.sh` installs the
worktree into N+1 only; `verify-loaded.py` receipts show N loads the snapshot
modules and N+1 the candidate). The installed-estate agent replay from the issue's ordinal-326
checkpoint ran one pair through `launch.sh` (3600 s per arm, gpt-5.6-sol,
receipts under `~/.local/share/codex-estates/issue54/replay/RESULT.md`). The N
arm is void: the app clone still carried CX2's completed branch and the lead
switched to it. The N+1 arm, which never consulted that branch, established the
recorder-level criteria: one entrypoint-absence RED per entrypoint, five
inherited REDs and the CLI pair refused, a post-change contract baseline refused
and not manufactured, real semantic REDs afterwards, twelve contract items GREEN
through their own RED. It was stopped before review because the lead invoked
the claude-advisor precommit wrapper instead of the codex-advisor wrapper, so
reviewer-claim and final-advisor behavior are not established; Done-when #5
remains open until a rerun with the leaked branch pruned and the codex-advisor
wrapper pinned. No shared-estate installation or merge.

Final advisor review (PR #56, intake evidence-14755bfb884c4d3151a6a65753eda291)
returned five material findings. Fixed with owning attacks: SPEC-5 (reopened
history claimed ownership) and the prose-settlement half of SPEC-3. Rejected with
measurement: SPEC-1 (the CLI pair and the SPEC-11 pair are structurally
indistinguishable renderings with opposite correct outcomes, so the recorder
cannot refuse one without the other; the label and the skill's one-entrypoint
rule own it), SPEC-2 (no owner attributes a changed production path to a
behavior; refusing every changed path is fail-closed and admits nothing, and the
corpus shows zero false refusals), the candidate-pass half of SPEC-3 (a
preservation item's executed candidate observation is the evidence preservation
means; it is labelled late, not hidden). SPEC-4 (the replay's post-recorder
criterion) is deferred by the maintainer on the issue; the retired extra
`claude-advisor` skill was the replay's misroute, not the candidate.

## 2026-09-14 — Consolidate workflow consumer corrections

**Decision:** [#42](https://github.com/future3OOO/codex-skills/issues/42) owns
consumer reconciliation: valid native advisor/reviewer calls, bound RCF refresh,
compact continuation, accurate edit feedback and merge-before-install. Reuse
#29's repair judgments, #30's evidence/runtime capabilities and #46's graph
handoff work. Correct existing instructions instead of adding workflow stages.

**Observed:** PR #45's omitted workflow slug caused an unbound refresh and an
avoidable advisor retry. Correcting that invocation did not establish recurrence
prevention. Real parser findings remain correctness work, not removable ceremony.

**Status:** Updated #42's authoritative brief, retaining `bug`/`ready-for-agent`.
Acceptance requires actual lead N/N+1 behavior and measured overhead reductions
before delivery. Triage only; no implementation, installation or ledger changes.

**Related decision:** [#29](https://github.com/future3OOO/codex-skills/issues/29)
now explicitly owns lead investigation and N/N+1 assessment before initial and
return code-review handoff. Related follow-ups require revisiting the demonstrated
mechanism using accumulated evidence before another edit, within existing steps.
Its brief and actual-agent acceptance were updated; no new stage or runtime change.
The existing execution-reuse clause also requires any separately derived regression
test to detect the real probe's same behavioral defect on N and pass on N+1;
retaining the probe itself is preferred. #30's active implementation is unchanged.

**Residual recovery finding:** [#49](https://github.com/future3OOO/codex-skills/issues/49)
tracks failed-batch recovery after a narrow assertion correction. The lead reran
33 checks after 32 had passed; the second batch took 37.380 seconds. A separate
real CLI reproduction confirmed targeted success stays pending and explicit
replacement refuses the changed tree. Safe narrower recovery remains to be
designed at the existing owner, so the issue is `bug`/`needs-triage` after #30;
this does not authorize weaker binding or arbitrary test-edit reuse. Audit:
`/home/prop_/.local/state/codex-proof/workflow-audit-20260913/continuation-20260914.md`.

**PR45 review:** Reviewed clean `346a317` / tree `b7909d1` against `36679d7`.
The existing-owner changes support #30's core behavior and bounded receipt/output
savings; no new material defect was confirmed. Targeted real-CLI baseline recovery
passed; retained current-tree and applicable earlier evidence supplied preservation.
Five current review threads still need disposition; no merge, installation or full
issue closure is claimed. Report:
`/home/prop_/.local/state/codex-proof/pr45-independent-review/346a317-root-review.md`.

**Review status update:** At unchanged PR45 head `346a317`, all inline threads
are now resolved with dispositions; CodeRabbit also withdrew its baseline
hardening finding. One confirmed delivery-instruction gap remains: step 13
requires owned-path installation but references README's full-estate installer.
Document the existing scoped backup/copy-or-merge operation and verify it against
an isolated destination; no new installer framework or repeated parser suite is
warranted by this finding. The fleet reports incomplete coverage, not a clean
full review. No candidate edits, installation or merge were performed here.

**Delivery documentation:** The maintainer assigned PR45's scoped-installation
correction to [PR48](https://github.com/future3OOO/codex-skills/pull/48). Keep the
procedure in README beside installation, using selected-file rsync with backups
and existing installed-entrypoint probes. The exact documented copy commands
passed in an isolated destination: two selected files matched source, the prior
file was backed up, and six unrelated files were preserved. No live installation;
PR45 can consume this README correction once integrated.

**PR48 dispositions:** At `15a5b30`, resolved the two existing CodeRabbit threads
as reported-not-actioned: inherited alternate-HOME installer portability (the
configured host's MCP path exists), and optional expansion of update commands
(the named checkouts and clean-main requirement are explicit). No fixes claimed;
the dirty RCF checkout remains preserved. Cubic's later backup-directory finding
was rejected using the exact isolated rsync execution: an absent backup tree was
created and the original bytes preserved. All three threads are resolved; fleet,
contracts, CodeRabbit and cubic are complete/successful on unchanged `15a5b30`.
No additional source edits, installation or merge were performed.

**Delivery update:** With explicit maintainer authorization, merged PR48 as
`30af550` and fast-forwarded local main to the same remote commit, preserving
local decision records. PR45's installation-documentation finding is addressed
by the merged README. #47 records this delivery and its completed N/N+1 probe;
it remains open for outstanding active-client reconnect/build verification.
#30, #42 and #46 retain their separate unfinished scope. No estate installation.

**PR45 delivery supersedes the pending #30 status:** The maintainer authorized
merge, local sync and installation. PR45 merged as `dfb0159`; local main matches
remote. Installed its 12 owned files (seven updated, five already matching),
preserving 162 other estate files. Backup:
`/home/prop_/.codex-backups/pr45-20260914-124010`; receipt:
`/home/prop_/.local/state/codex-proof/pr45-install/install.json`.
Five existing real CLI probes against installed runtime passed in 29.595 seconds,
using temporary repositories/ledgers; tests and this record remain repo-only.
An initial module-path diagnostic encountered a lazily unimported module; explicit
imports subsequently verified all five runtime module paths in the estate.

Closed #30 with retained N/N+1/native proof and installed verification. Closed #47
on delivered installation/new-launch evidence after the maintainer waived migration
of already-running MCP sessions; no claim those old processes reloaded or were
killed. Updated #29/#42/#46/#49 to consume the delivered baseline and retain only
their remaining work. No Claude backport or benchmark/live-ledger mutation.

**Subsequent #47 process cleanup:** The maintainer explicitly requested closing
all stale GitNexus processes. Process memory mappings identified 12 servers on
the former `e4e227e` pin and five on the obsolete issue94 runtime. All 17 exited
on SIGTERM; no forced kills or parent-agent termination. Two servers remain,
both mapped to `18f6d913`; zero stale processes remained at the final audit.
Combined pre-stop RSS was 2,886,224 KiB, not a measured unique-memory saving.
This supersedes deferral of the stale-server cleanup, without claiming old
clients reconnected. Receipt: `~/.local/state/codex-proof/gitnexus-stale-process-cleanup.json`.

**#29 handover consolidation:** At the maintainer's request, replaced the
3,003-word issue body with one 712-word authoritative brief. Current installed
owners already express much of the desired behavior: require a demonstrated
remaining gap before adding instructions, allow a verified no-change outcome,
and retain production-code as the outcome-rule owner. Preserve actual N/N+1
and native-lead acceptance before delivery, independent review and applicable
evidence reuse; use this repo's workflow work without requesting an external
application. Historical drivers remain references, not benchmark work. Labels
remain `bug`/`ready-for-agent`; triage only, no implementation or installation.

On the maintainer's preservation check, compared the original acceptance and
responsibilities with the shortened brief. Restored explicit requirement citation,
historical-receipt applicability, honest nondeterminism handling and reportable
unexplored/missing-acceptance gaps where compression had left them implicit.
Core N/N+1, actual-lead, before-review investigation and no-redundant-work
requirements remain; the no-change route requires demonstrated behavior.

**#29 sensitivity and review enforcement:** The maintainer requires this behavior
by default, not after prompting. The brief now requires relevant regression
checks to detect their claimed defect and existing review intake to report
missing material outcome/coverage/sensitivity proof as a Spec finding. Reuse
real N failure where available; targeted fault injection in disposable state
is sensitivity evidence, never fabricated historical N. Repair/replace ineffective
checks; remove only those without distinct useful coverage, preserving legitimate
checks that pass on both versions. No unrelated test purge or mutation framework.
Actual lead/reviewer acceptance must distinguish false-green claims from valid
reusable proof. Skills speak generically about the active project's behavior;
codex-skills is this issue's application target, not a special runtime branch.

**#29 affected-module review:** Clarified that the same general reviewer traces
related modules, callers/callees, shared-state writers and competing implementations
using existing evidence/source; no explorer delegates or added review stage.
Require the responsible-owner correction and removal of superseded guards, with
actual-agent acceptance covering related interactions. A recorder refusal of
applicable proof is reported to its owner, never grounds for redundant repair
execution or fabricated green state. Production behavior remains the objective.

**JSON size investigation:** Using `o200k_base`, whitespace-only compact JSON
serialization of `issue30-parser/explicit-worktree-graph.json` reduced tokens
10,833 → 7,389 (31.8%) with equal decoded data; the same-reviewer report reduced
1,165 → 991 (14.9%). Already-minified bounded/framed graph envelopes saved zero
tokens because their bulky content is inside strings. Advisor prompt producers
still use `indent=2` for projection/finding-ledger/late-RED JSON and then concatenate
those files. Prefer existing-producer compact output and unchanged schemas over
another format/conversion stage if implemented; preserve string contents and
immutable historical receipts. These are sample tokenizer counts, not billed
session savings. Investigation only; no producer or issue-scope changes.

Further inspection: `_workflow_db._json` already serializes stored ledger JSON
compactly; the advisor receives a finding/attack projection, not the entire
SQLite database. `_finding_ledger` repeats owning attack details per finding,
and the wrapper pretty-prints that projection into every phased prompt. Its
phased advisor cannot read external evidence files, so references alone cannot
replace required supplied proof. Retained preflight JSON measured 1,038 → 911
tokens (12.2%) with minification; thirteen text sections plus the map dominate.
Prioritize existing compact/selected consumers and producer serialization, then
prove safe removal of duplicated content at existing owners. No ledger rewrite,
schema change or implementation is authorized by this investigation.

**Actual advisor-prompt measurement:** Recovered the 117,777-byte final prompt
from `issue30-parser/framed-final-advisor.out`, verifying the three JSON section
hashes against wrapper metadata. Compact serialization alone reduces its
`o200k_base` estimate 26,820 → 25,507 tokens: 1,313 (4.9%), comprising finding
ledger 777, projection 510 and late-RED 26. This replaces graph-sample percentages
as the relevant bounded estimate for this prompt, not billed session/cost savings.
Measurement: `~/.local/state/codex-proof/advisor-minification-measurement.json`.

**#29 lead audit:** Its checkout remains clean at `dfb0159`. The lead reused the
historical docstring RED, then demonstrated that the existing pending-state
assertion catches a disposable "exit2 but stores green" fault. The copy was
removed; no extra regression test or runtime fix was needed. A one-owner instruction
proposal remains subject to actual-agent acceptance; this sensitivity observation
alone does not prove a default workflow improvement. The lead also acknowledged
an advisor consult before its concrete proposal and corrected course after user
direction, so that sequence cannot establish unprompted compliance.

**Compaction override (maintainer-authorized):** Global Codex config now sets
`model_auto_compact_token_limit = 258000` and scope `body_after_prefix`, avoiding
the native total-scope 90% clamp while preserving the current 258,400 usable-window
guard. Actual Codex 0.154.0 app-server config/read verified both values; other
parsed settings unchanged, backup retained. Existing sessions were not restarted
or verified reloaded. Trigger accounting can include estimated retained reasoning
and pending tool output; measured compaction-request input alone does not establish
the trigger count. Receipt: `~/.local/state/codex-proof/context-compaction-override.json`.
No #29 implementation, ledger or repository runtime changes.

**#29 behavioral follow-up:** At maintainer request, posted consolidated clarification
https://github.com/future3OOO/codex-skills/issues/29#issuecomment-5659452705.
Explicitly supersedes this triage’s erroneous instruction-only/runtime exclusions;
requires demonstrated corrections at existing instruction/runtime owners. Records
premature/inherited-context reviewer dispatch, evidence-retention/reconciliation
failures, and refusal recovery without final-review bypass or fabricated proof.
Preserves real N/N+1, affected-path preservation and actual-agent acceptance.
Comment verified against published body. No source, installation or lead-ledger
changes; the in-progress candidate is not declared complete.

**#29 authoritative body corrected:** Consolidated the maintainer clarification
and observed failure/recovery requirements into the issue body itself; removed
the obsolete instruction-only and runtime/dispatch exclusions. Supersedes the
preceding comment-only scope correction: comment 5659452705 is now only a pointer,
not a competing brief. Published body/comment verified. Existing proof, preservation,
independent review and minimal implementation requirements remain. No implementation
or installed-estate changes by this triage.

**PR50 private estate (maintainer-authorized):** Started fresh Herder agent
`pr50-live` in pane `w1:p69`, using worktree `codex-skills-pr50-live` at
`c76f43b` on `fix/issue29-live-estate`. Reused DSWE mount isolation so all
home-relative Codex entrypoints resolve to the private candidate estate, while
normal tools/projects remain accessible and the shared estate has a read-only
comparison path. Candidate state is separate; source refresh is authorized only
for this private estate. Actual process file/configuration and native-state
bindings verified in `~/.local/share/codex-estates/pr50/launch-verification.json`.
No shared installation, merge, benchmark changes or prior-lead state mutations.
This setup establishes environment binding, not completion of #29 acceptance.

**PR50 shared delivery (maintainer-authorized):** Supersedes the private-only
delivery status above. [PR #50](https://github.com/future3OOO/codex-skills/pull/50)
merged at `7198082628f63e13ce4fd7d7fe8c1d2441f66fdd`; local main fast-forwarded,
retaining uncommitted decision notes. Installed its ten owned source files and
merged native hook matcher into the global estate, preserving unrelated hooks
and skills. Backup and exact paths/hashes: `~/.local/state/codex-proof/pr50-global-install.json`.
Existing real installed-entrypoint probes passed: pending review denied inside
and outside Git, unrelated state ignored, unchanged handoff proof retained, and
real content/mode/deletion edits invalidated proof. Existing native sessions were
not restarted; cached consumers are not claimed reloaded. PR51 remains separate.

**PR51 integration status:** At maintainer request, rebased PR51 onto merged
PR50 (`7198082`) and pushed with an exact-head lease at `614654a`. Both decision
records and PR50 runtime/verification changes are preserved; diff checks pass.
PR51 remains open, unmerged and uninstalled; review on the new head is pending.

**PR51 TDD review at `20b48c9`:** Reviewed the last two commits and cumulative
TDD references without changing candidate files. One wording correction remains:
recorder.md must scope repository target resolution to pytest/unittest; the real
resolver accepts the retained external direct-probe command. No downstream agent
refusal was observed. Recorder prose fell from 1,266 to 862 words; retained proof
and lifecycle rules remain present. Report: `/tmp/pr51-tdd-review.json`.

**PR51 reviewer dispositions at `5228f21`:** Supersedes the earlier target-scope
wording finding, now corrected. Posted measured dispositions and resolved seven
false-premise, optional or duplicate threads. The outdated advisor thread remains
open for the missing initial-preflight prerequisite; the outside-diff readiness
comment shares that owner. Explicitly rejected running preflight at final review.
Provider-marker wording mismatch is reported without an observed real failure.
Current checks passed; no implementation, installation, native restart or merge.
GitHub PR51 carries the complete dispositions; `/tmp/pr51-disposition-results.json`
retains reply links. Future repair needs actual before/after acceptance.

**PR51 advisor-disposition correction:** Supersedes the preceding required-gate
recommendation. Step 4 and the advisor skill already require advice before initial
production preflight. The observed skip used the old optional instructions; it
does not demonstrate a candidate failure requiring new runtime gating. Corrected
the original GitHub thread disposition and summary, and resolved the thread as
reported-not-actioned. No runtime gate or late preflight is required by this evidence.

**PR51 delivery (maintainer-authorized):** Supersedes PR51’s unmerged/private-only
status above. Merged at `c772ad1d834b22a04a829075886a48f61bf83b9c` after all
review threads were dispositioned and current checks passed. Local main was
fast-forwarded, preserving uncommitted notes. Installed the seven changed skill
and TDD reference files globally, with backups; README and decisions remain
repository-only. Installed bytes, reference targets, instruction ordering and
receipt-reuse CLI options verified. Receipt: `~/.local/state/codex-proof/pr51-global-install.json`.
No native processes restarted, respecting the maintainer’s cancellation. This
installation verification does not claim measured agent adoption or efficiency.

**Repo Context Forge duplicate-skill audit:** Both global RCF and
`repo-context-forge@local-codex-plugins` are enabled. The global skill/adapter
matches codex-skills and calls the clean external producer `db114d20`. The
plugin calls its own bundled producer at `abde7363` plus six modified tracked
files, bypassing the global adapter; its producer hash differs. Its manifest
exports one skill, with no separate MCP/hooks configuration found. Recommend
disabling the duplicate plugin registration while preserving its dirty checkout
and the external producer. No plugin/config/source/process changes made by this
audit; duplicate exposure does not prove double execution or measured waste.

**Repo Context Forge plugin disabled (maintainer-authorized, 2026-09-14):**
Supersedes the enabled status and pending recommendation above. Set only
`plugins."repo-context-forge@local-codex-plugins".enabled` to false in global
Codex config; parsed before/after comparison verified the single change.
Backup: `~/.codex-backups/disable-rcf-plugin-20260914T113006Z/config.toml`.
Preserved the global workflow adapter, external producer and plugin cache;
no processes restarted. Existing session catalogs may retain their prior entries.
The six modified tracked plugin files all have August 24 timestamps (about
21 days old). Five exactly match historical committed blobs; the test file
has no matching blob event in retained history, so its provenance remains
unresolved. These are observations of a stale/divergent cache, not evidence
of recent development or measured execution/token waste. No files deleted.

## 2026-09-15 — Issue 54 installed-estate replay baseline

**Decision:** Use the captured CX2 lead session through ordinal 326 as the
primary actual-agent N/N+1 replay checkpoint for
[#54](https://github.com/future3OOO/codex-skills/issues/54). At that point the
advisor findings exist, source is unchanged at base `8d74ffc` / tree `d563862`,
and the old preflight/TDD/production guidance has not yet been loaded. Use the
ordinal-385 checkpoint only for a focused transition-owner probe: it follows
the honest missing-Interface RED but already contains the old skill text, so a
skill reload there is a reconstructed handoff rather than native resume.

**Reason:** Starting before the skill reads lets the installed candidate affect
proof selection as well as recorder behavior. The paired replay must distinguish
runtime terminal-authority enforcement from actual lead/reviewer investigation,
bind loaded estate bytes, keep mutable state isolated, and withhold later CX2
defect hints from the agents. Passing requires availability evidence to permit
progress without authorizing independent semantic obligations or unsupported
`already-satisfied` closure.

**Status:** Published the exact session-prefix hashes, source/workflow bindings,
original chronology, private installed-estate setup, and bounded pass/fail
criteria in
[issue comment 5673564790](https://github.com/future3OOO/codex-skills/issues/54#issuecomment-5673564790).
No #54 implementation, installation, session replay, workflow-state mutation,
merge, or shared-estate change was performed.

## 2026-09-16 — PR36/PR56 deliveries and record catch-up

**PR36 delivery (supersedes the Sep-13 pre-merge status):**
[PR #36](https://github.com/future3OOO/codex-skills/pull/36) merged at
`a3f544e76bb2918f819211fe49cf5f888edb879c` on 2026-09-13 after the
`port254-review` pass completed commit-ready (workflow
`ebbd64eedacf428fbab4e2447456aaea`: advisor preflight with SPEC-1
rejected-with-evidence and SPEC-2/SPEC-3 fixed, four TDD cycles, typed
verification, independent code review with no findings, final advisor
commit-ready). Scoped installation changed only
`skills/repo-context-forge/scripts/bootstrap.py` (sha256 `6f8928c1…`,
backup `~/.codex-backups/pr36-20260913-092935`, 107 other managed files
unchanged; receipt `~/.local/state/codex-proof/port254-review/install-repaired.json`).
All review threads on the merged head are resolved and local main carries the
merge. Older Claude adapters in separate HOMEs still need the later backport
before sharing the stronger count-and-claim guarantee, as recorded on Sep-13.

**PR56 delivery (supersedes the earlier "PR #56 references #54 without closing
it" and "No shared-estate installation or merge" statements):**
[PR #56](https://github.com/future3OOO/codex-skills/pull/56) merged at
`f088c144cafedff58c887eebf6cbeb662a5a89a8` on 2026-09-15 and
[#54](https://github.com/future3OOO/codex-skills/issues/54) closed COMPLETED at
the merge. The issue closure is the delivery fact; it does not claim the
recorded acceptance gaps were delivered — the void N arm, the partial N+1
replay stopped before review, unestablished reviewer-claim/final-advisor
behavior (Done-when #5), and the maintainer-deferred SPEC-4 remain recorded
limits, not satisfied criteria. The shared estate was refreshed afterward
(pre-refresh backup `~/.codex-backups/20260915-220853`, 199 files): sampled
PR56-owned paths
(`hooks/lib/tdd_workflow.py`, `skills/tdd/SKILL.md`, `skills/tdd/recorder.md`,
`skills/production-code/SKILL.md`) sha256-match the merged HEAD. The extra
`claude-advisor` skill — the replay's misroute, not the candidate — was retired
from the shared and issue54 estates on 2026-09-15 (backup
`~/.codex-backups/retire-claude-advisor-20260915T070615Z`).

**PR34 delivery (supersedes the Sep-13 pre-merge status):**
[PR #34](https://github.com/future3OOO/codex-skills/pull/34) merged at
`04aa084d2939e23b031e6ff07c09f657837fc399` on 2026-09-13, delivering #32's
native-delegate defaults. Its two owned files —
`skills/repo-context-forge/SKILL.md` and
`skills/repo-production-workflow/SKILL.md` — sha256-match the shared estate
copies against the `f088c14` blobs, verified 2026-09-16 (pre-install backup
`~/.codex-backups/issue32-20260913-073511`, containing exactly those two
files). No install receipt or installed-entrypoint probe was recorded, so the
installation path itself is unverified; only installed-content equality is
claimed.

**Docs-edit waiver (maintainer, 2026-09-16):** Governed workflow passes are not
required for `decisions.md`-only edits; the record update ships through the
normal PR review path. This pass's ledger (workflow `e79cb5350b16429ba8bf3136013e39db`)
was paused at code-review by the override; its retained proof — a real
RED/GREEN that caught the missing PR34 entry, the quality gate, and the
final-head check state — stands as evidence, not authorization.

**Record state:** This commit lands the carried-forward Sep-14/Sep-15 notes
(the #42 consolidation, PR45/PR48/PR50/PR51 deliveries, #30/#47 closures, #29
brief updates, RCF plugin disable, and #54 replay baseline) that had stayed
uncommitted across the PR50/51/56 fast-forwards; the pre-PR56-ff stash
snapshot of the same notes is redundant once this lands. Every merged PR
through #56 now has a delivered or explicitly superseded status. Open PRs
#40, #52 and #53 carry no delivery claims.

## 2026-09-16 — Context-efficiency passes: repo-context-forge #30 and codex-skills #60/#61

**Decision (maintainer-directed):** work #55/#59/#46 by measurement, ship only
structural changes at existing owners, no new hook, ledger, stage, or flag.
Re-derived the CX2 lead independently of the earlier issue comments (o200k,
canonical `response_item` text): 953,787 tokens; 30 truncations discarding
192,095; 117 repeat reads of already-read paths costing 226,822; workflow CLI
168 calls / 114,278 (`history` 8 / 23,019); 11 post-compaction rollout
self-greps / 73,564 searching for `BM_*` ids and `phase red|green`; JSONL
searches only 3 calls. Script and per-call tables retained under the session
scratchpad (`cx2/measure.json`, `cx2/report.md`).

**repo-context-forge [PR #30](https://github.com/future3OOO/repo-context-forge/pull/30)
(open, not merged):** SoulForge 2.13.2 records every Python import statement
(`refs.import_source`, `external_imports.package`) and resolves none of them,
so `SoulForgeMap` dependents came only from identifier-matched `edges`;
`workflow_cli.py` reported `risk=high direct_dependents=0` with seven real
importers. The consumer now parses those statements against the `files`
table and unions them with edges at weight 1.0 (graph built once per
instance). Live: `workflow_cli.py` 0→7, `tdd_workflow.py` 0→7, matching `rg`.
The `refs.name`/`calls` swap proposed in #59 overcounts (36 vs 7) and was not
taken; replacing edges outright would zero non-Python repos. Default packet
budget 16k→8k: Codex delivers ~10k tokens of one result and cut the middle of
every 16k packet in CX2 (`gitnexus_analysis` body, `scope_rules`), not the
targets; at 8k the codex-skills packet arrives whole at 6,493 tokens in the
compact form, dropping per-file `soulforge_impact` lists and symbol lines (no
budget renders the full form under the cap; recorded as the accepted trade).
`targets[:5]` digest cap unchanged: the compact `<targets>` block lists all 20.
Reviewer round (fleet + cubic) fixed in `c394568`: beyond-package relative
imports link nothing, package beats a same-named module, backslash
continuations normalized, README 8k. Occurrence of all three shapes across 25
captured indexes / 11,158 statements: zero.

**codex-skills [#60](https://github.com/future3OOO/codex-skills/issues/60) /
[PR #61](https://github.com/future3OOO/codex-skills/pull/61) (open, not
merged):** `history` embedded the full state projection per event (426,596
tokens on one real pass); rows are still validated, no longer published
(2,976 active; bare slot 191,549→15,898). `status` and mutation receipts drop
`intent` (10,839→1,283); `begin` prints the compact receipt. `summary` (the
compaction re-arm line) lists the map grouped by status after the closing
invariant plus the latest valid generic verification command, cap 3,000 sized
to the largest recorded real map (38 ids). Deviation recorded on #60: bare
`history` keeps every workflow (prune reports count across workflows).

**Not built, by decision:** #59's read ledger C/D (behavioural effect
unproven; needs the paired pass), any output-budget hook, by-reference packet
emission. Expected effect on the CX2 lead from what shipped: ~7–8k tokens from
whole packet delivery, ~24k deterministic from the CLI shapes, up to ~74k if
the summary line stops the post-compaction rollout greps (unproven).

**Observed, not changed:** PR mode ranks the changed file above the intent
(`decisions.md` at 1513 topped a hooks-review packet); the final advisor
appeal on PR #30 was skipped and neither workflow was run to `complete` at
the maintainer's direction.

**PR #30 / PR #61 delivery (2026-09-17; supersedes the earlier "open, not
merged" statuses):**
[repo-context-forge #30](https://github.com/future3OOO/repo-context-forge/pull/30)
merged at `d3a50cf`; installed as snapshot
`~/.local/share/repo-context-forge/d3a50cf…` behind `current`, which the
Codex, Claude and repo wrappers all resolve; live smoke through the Codex
wrapper on this checkout: budget 8,000, packet 7,755 tokens whole, 20 targets,
`workflow_cli.py`/`tdd_workflow.py` 7 dependents each.
[codex-skills #61](https://github.com/future3OOO/codex-skills/pull/61) merged
at `3415c12` after the reviewer loop closed (two credential threads
report-not-actioned on 0/131 commands in this slot and 0/19,747 across 161
ledgers; non-list `runs` report-only on the `isinstance` writer guard; the
`Verified by` ordering taken). Scoped install of
`hooks/lib/_workflow_db.py`, `hooks/lib/workflow_cli.py`,
`hooks/lib/workflow_state.py`, `hooks/skill-discipline-rearm.py` into
`~/.codex` from `main` `3415c12`, backup `~/.codex-backups/20260917-093328-pr61`;
installed probe: `status` carries no intent, `summary` carries the `Map:` line
with each item under its status group (verified live on this pass:
`Map: green: BM_RECORD; already-satisfied: BM_DELIVERY`).
One suite flake on the merge candidate
(`test_higher_slots_count_during_competing_admissions`, slot-admission timing)
passed 18/18 when its class ran alone; unrelated to the change. The
claude-skills mirror of the CLI still carries the old output shapes and needs
its own port.

**#59 change C delivered as [PR #62](https://github.com/future3OOO/codex-skills/pull/62)
(open, not merged, 2026-09-17):** read capture at the existing PostToolUse hook
(path plus a content digest — whole-file sha256 at or under 8 MiB,
`size:mtime_ns` above — into a per-workflow sidecar under the repository
slot; runs before the write branch because `_BASH_WRITE` claims any redirect,
which 27.6% of the CX2 corpus's reads carry), emitted at the SessionStart
re-arm as "Inspected this pass, unchanged since" / "Changed since inspected",
each capped at 60 entries and 1,500 chars (3,907 chars at 120 reads). The
matcher claims only the corpus's verbs (sed, rg, inline python, cat, wc, jq,
nl, tail, awk, `<`, head); the recorded replay over 350 commands reproduces
all 239 labelled read paths at zero context cost; no committed fixture or
replay test is retained. Delegate review over two rounds: gate escape, alphabetical
eviction, unreadable-file crash, redirect-suppressed capture and unbounded
section all fixed; fragment-read wording taken as the honest "inspected"
label rather than dropping sed ranges (163 of 239 events). Behavioural effect
is unproven by construction: acceptance is the seeded cut-resume of the CX2
rollout at ordinal 840 in an isolated codex-home (store keyed by repository
and workflow id, so the sidecar can be seeded from the replay's path set),
baseline 117 repeat reads / 226,822 tokens, prediction ≥50% fewer second-read
tokens, inconclusive if compaction counts differ; requires a maintainer token
cap before launch. D (RCF consuming the sidecar) remains open.
Reviewer-fix round (maintainer findings, 2026-09-17): read paths are resolved
before any repository or ledger lookup; one `content_digest` owner (sha256 at
or under 8 MiB, `size:mtime_ns` above) serves hook and re-arm; the frozen
350-command fixture and its test were dropped because the transcript is not in
the repo and the fixture could never be relabelled. The replay run is the
recorded evidence: 350 commands, 239 labelled reads, 0 misses, 1 extra
(`decisions.md` behind an `if [ -f ]` guard the matcher cannot evaluate;
`is_file()` filters it before the ledger; transcript ordinal 17 shows it was
not printed). The corpus's lasting shapes live in `ReadCandidateTests`.
Review round 2 (26 threads, eight roots, all dispositioned on-thread): substitution
is prefix/escape/separator-safe; python write forms never record; the re-arm lists
the newest paths; malformed sidecars read as empty; `content_digest` refuses
non-regular files; the pruner retires `reads/<wid>.json` with its workflow (measured:
no slot-root prefix convention existed, only `_advisor-sessions/<key>-<wid>.sid`);
euid-0 skip; replay argv guard and boundary-safe normalisation. Report-not-actioned:
the >8 MiB same-size-and-mtime swap. Six RED→GREEN cycles, suite, gate and the
239/239 replay green on the pushed head.
Review round 3 (four threads): `_sqlite_entries` now guards `reads/` with `_walkable`
(symlinked directory no longer followed by `prune --apply`; RED reproduced the outside
deletion at the real Seam). Cubic P2 on the mode-000 test rejected: premise inverted, live
non-root run OK. CodeRabbit reassignment ordering report-not-actioned: reproduced,
under-records only, zero corpus reads fed by a reassigned variable.

An independent review then showed the round-3 reassignment disposition was wrong:
`f=a.py; f=b.py; cat "$f"` returned a.py, a path bash never printed, and a dead
branch's read was claimed. Rounds 4 to 7 answered that plus 37 findings from four
review passes. The matcher was rebuilt onto one ordered read/write event stream,
because arbitration by substring position was the root of a whole family of false
claims. Reserved words now count only in command-word position; guard chains, group
scope, assignment scope, the inline-python gate and the write set (redirects, tee,
sed -i by option letter, cp/mv destinations) all follow from the same stream.

Two judgment errors are worth recording. The corpus of 350 real commands stayed at
239/239 through every round, so it never once failed and could not have: it contains
none of the adversarial shapes. Treating it as evidence of correctness is exactly the
mistake the estate's own rule warns about, that a test written from the same
assumption as the fix cannot detect its error. And the matcher kept creeping toward
being a shell interpreter, one rule per round, when the honest shape is a narrow claim
that declines anything ambiguous. The extractor's expectations now live in
benchmarks/read_matcher_probes.json, 112 commands with the paths each really read and
a stated reason per row, and the replay fails on a claimed path the command never read
rather than only on a miss. That replaced ten unittest methods.

One unrelated fix rode along: test_higher_slots_count_during_competing_admissions
faked its permit count while using the real account slot directory, so adding any test
case anywhere could make the parallel suite red. It now gets a private slot root. Final advisor ran on
swe-2-max through a temporary PATH shim because the gateway's gpt-6-astra credit was
exhausted (429 usage_limit_reached); verdict commit-ready, envelope recorded by hand
because the model fenced it.

## 2026-09-19 — Gate trap removal: #63, repo-context-forge #31/#32

**Decision (maintainer-directed):** Land the three gate-hardening PRs in order
[codex-skills #63](https://github.com/future3OOO/codex-skills/pull/63) →
install → verify →
[repo-context-forge #31](https://github.com/future3OOO/repo-context-forge/pull/31)
→ reinstall →
[repo-context-forge #32](https://github.com/future3OOO/repo-context-forge/pull/32).
CX3 had followed the old AGENTS.md text to the producer's own `bootstrap.py`,
which rejected `--workflow-slug` and was misread as version skew; the gate now
names only the installed governed wrapper and forbids the snapshot path, kept
as a short pointer rather than a runbook. #31 eradicated the plugin surface
outright — manifest, duplicate skill tree, marketplace registration and the
`~/plugins` symlink all gone — leaving the installer to publish only a snapshot
and the `current` pointer. #32 dedupes dependency edges by path at
`max(edge_weight, 1.0)` so a real producer edge and a weight-1.0
statement-parsed link cannot sum; shipped ahead of any producer-side fix
because 28 inflated pairs were already measurable on a real map.

**Status:** #63 merged at `22279e0`; installed via `install.sh` from merged
main, `~/.codex/AGENTS.md` verified identical, wrapper `--help` advertises
`--workflow-slug`. #31 merged at `62bb9a8`; its review round fixed three
verified findings on `ab81c36` (restored `__main__` guard, basename
`bootstrap.py` filter, README contradiction) and report-not-actioned the
upgrade-removal ask — zero live remnants measured (`~/plugins` empty,
marketplace `plugins: []`, backup at `/tmp/rcf-plugin-remnants-backup`). #32
merged at `7ef95f8`; producer reinstalled to that snapshot, engine-only. Local
mains fast-forwarded; the live packet reports `workflow_state.py`
`direct_dependents=24`, so the union plus dedupe is producing real numbers.

**Decision (maintainer-directed):**
[PR #62](https://github.com/future3OOO/codex-skills/pull/62) stays open,
unmerged. Its ledger stores a whole-file digest for reads that are
overwhelmingly fragments (30/30 seeded paths in the real corpus), so the
re-arm's "inspected, unchanged" claim overstates coverage — the failure
direction is the harmful one, telling a resumed agent it holds content it
never saw. The honest redesign records read extents, not whole-file claims.
Worth keeping from the branch: the capture seam at the existing PostToolUse
hook, the per-workflow sidecar, the re-arm injection, and the corpus replay
harness.

**Upstream defect filed:**
[proxysoul/Empryo#210](https://github.com/proxysoul/Empryo/issues/210), full
trace mirrored at
[future3OOO/soulforge#1](https://github.com/future3OOO/soulforge/issues/1):
tree-sitter `getFileOutline` records Python `imp.source` as raw statement text
(no `@source` capture in the main query), `isResolvable` excludes bare module
names, and `resolveImportSource` is repo-root-relative only — the producer
emits zero confidence-3 Python edges. The PR #30 consumer union stays as the
permanent fallback for stale databases; a fork-side producer patch is optional
hygiene, made double-count-safe by #32's dedupe.

**PR [#67](https://github.com/future3OOO/codex-skills/pull/67) (open, review
complete):** the intake coordinator is now opt-in — `setUp`'s blanket class
lock (≈935s serialised against a 300s deadline, the real cause of
`SUITE_COORDINATOR_WEDGED`) became `serialise()`, held only by the 14 cases
that touch the real slot directory or drive a producer. The three pure
in-process cases run unsynchronised, and
`test_higher_slots_count_during_competing_admissions` got a private slot root
rather than the lock. Verified on head `1473270`: the 14/3 split audited
against test bodies and helpers, both prior findings confirmed fixed, all
checks green, both threads resolved. One pre-existing flake observed, not
caused by this change: `test_a_queued_same_home_waiter_holds_no_capacity` is
sensitive to external slot capacity in parallel runs.

## 2026-09-19 — Issue 68 non-runner baselines; delegate-transport repair

**Issue [#68](https://github.com/future3OOO/codex-skills/issues/68) delivered
as [PR #69](https://github.com/future3OOO/codex-skills/pull/69) (open, not
merged, head `c8998da` after reviewer completion):** a non-runner operation
that exits 0 on a pending
item now records a baseline (`already-satisfied`) — a bounded observation
through `_final_diagnostic` on unstripped lines (traceback-ending output
names the exception line), `site` as the shlex-joined command, reach marked
unresolved for review establishment; a silent exit-0 is refused like an
empty selector. One observed outcome settles one item across all three
admission paths: observation+site dedup for non-runner proofs,
stored-execution identity dedup (`sourceReference`+testId) for receipt and
runner proofs, and a receipt-owner refusal naming the owning item. The
contract-item post-change gate applies to every surface type, and a
non-runner baseline receipt satisfies the `fixed`-disposition
executed-receipt predicate through the shared
`run_recorded_baseline`/`BASELINE_PROOF_QUALITIES` in `workflow_state.py`.
Named widening, scoped: the admitted quality `operation-succeeded` is
produced only by non-runner baselines; runner receipts still carry
`baseline-passed` with executed-test reach. For the non-runner shape alone,
reach stays unresolved and review establishes coverage, never the exit code
— the same rule the Issue #54 entry set for non-runner REDs.
Skill and recorder text state the real-Seam distinction; the verification
step names real-seam probes beside suites and lint/typecheck/build.
Workflow `probe-baseline` completed clean: 8 TDD cycles, 204-test suite
green, typed quality gate green, three delegated review rounds with every
material finding fixed and dispositioned, final advisor verdict
commit-ready.

**Independent PR69 review at `c8998da` (2026-09-19):** The review of
[issue #68](https://github.com/future3OOO/codex-skills/issues/68) supersedes
the readiness implication of the reviewer-completion statement above and
limits its "all three admission paths" claim: the receipt-path identity dedup
did not hold until `f76acba`. The
131 tests in the two changed suites pass, but public CLI probes show one
stored passing test settling two items through either a later cumulative
evidence document containing the identical original run, or the accepted
`:00` spelling of index `:0`. Receipt dedup keys the reference string rather
than the execution. This leaves acceptance criterion 5 incomplete; reported
as SPEC-1, with no candidate fix in this review — **fixed at `f76acba`**:
attributed proofs now stamp `sourceExecution`, the sha256 of the resolved
run's canonical record, and `inherited_baseline` dedups on that identity, so
every reference spelling of one stored execution refuses. The reproducer
flips both cases to refused-with-pending and the four dedup/receipt tests
stay green. The change otherwise stays
focused (86 net runtime lines at the reviewed head `c8998da`; the `f76acba`
dedup work brings it to 99 net — the basis for the re-measurement below);
STD-1 names a removable five-line forwarding
helper — **also fixed at `f76acba`** (`_baseline_observation` inlined into
its single caller). Review intake and reproducible results are retained at
`/tmp/pr69-review-intake.json`, `/tmp/pr69-review-reproduce.py`, and
`/tmp/pr69-review-results.json`. No merge or installation occurred.

**Minimum-scope reassessment at `f76acba`:** Supersedes the earlier
unqualified assessment that PR69 was minimal. The alias probes now refuse
both duplicates, but the base commit already allowed repeated unittest
receipt attribution: that hardening is separate from admitting non-runner
baselines. A disposable original-scope variant retains admission, bounded
observations, observation/site dedup, the existing production-change gate
and receipt consumption with 36 runtime additions / 6 deletions (30 net),
versus the PR's 107 / 8 (99 net). The same eight public-CLI checks pass on
both in approximately six seconds; no full suite was rerun. Two added tests
(82 lines) cover the additional runner receipt policy. Retaining that broader
policy requires an explicit scope decision; the smaller experiment does not
implement it. Review and measured patch: `/tmp/pr69-f76-review.json` and
`/tmp/pr69-minimum-runtime.patch`. Candidate source remains unchanged.

**Whole-diff measurement at the same head:** Including tests and unchanged
documentation edits, the disposable original-scope alternative is 103 net
lines versus 318: runtime 30 versus 99, tests 69 versus 215, docs 4 each.
Test reduction removes 82 lines for the extra runner policy and consolidates
64 lines of repeated setup/assertions. Five targeted real-CLI methods pass
in 5.370 seconds; injected missing dedup and missing output bound both fail
the compact checks. The scope limitation above still applies. Full patch
and evidence: `/tmp/pr69-original-scope-full.patch` and
`/tmp/pr69-whole-diff-review.md`. No candidate edit or delivery occurred.

**Full-behavior comparison:** Retain the demonstrated receipt-path repair;
this supersedes recommending the 103-line variant as a replacement for PR69.
Its scope reduction cannot count as an equivalent implementation saving.
Keeping production byte-identical to `f76acba` and consolidating only the
tests yields 254 net lines (99 runtime, 151 tests, 4 docs), a verified
64-line reduction. Seven targeted CLI methods pass in 6.298 seconds and
both copied-run and alternate-index receipt probes still refuse duplicate
settlement. Full patch: `/tmp/pr69-full-behavior.patch`; evidence:
`/tmp/pr69-full-behavior-results.json`. No candidate source was edited.

**Delegate-transport root cause found and fixed:** inter-agent task payloads
travel as `encrypted_content` parts inside `agent_message` items, and
CLIProxyAPI's Responses→chat translator dropped them silently — spawned
delegates received an empty `Payload:` and role-confused as lead (the
burned-session bug). Patched
`~/projects/cliproxyapi-fast/internal/translator/openai/openai/responses/openai_openai-responses_request.go`
(new `agent_message` case plus regression test), rebuilt, swapped the binary
into `~/cliproxyapi/cli-proxy-api` (backup `cli-proxy-api.bak-20260919T0529Z`),
restarted `cliproxyapi.service`; verified end-to-end on a live delegate.
The cliproxyapi-fast change is still uncommitted — it needs its own pass
before it can be called delivered. The final review also ran on swe-2-max
through `/tmp/adv-shim` (claude provider) because the gateway's gpt-6-astra
credit was exhausted; verdict commit-ready.

**Record corrections (PR #58 reviewer findings, same push):** blank line
plus `PR mode` casing on the Observed entry; the #30/#61 delivery heading
now supersedes the stale "open, not merged" statuses; the installed-probe
note records the verified per-item status grouping; the #62 delivery names
the >8 MiB `size:mtime_ns` digest representation; the dropped 350-command
fixture is no longer described as committed and pinned.

**codexs self-hosted relocation repair (2026-09-22, PR #92):** The
self-hosted path is fixed by keeping the marker's line-1 contract
(`cwd tid epoch`) byte-stable for stale in-memory loops and carrying the
continuation note on line 2+, which the updated loop appends as
`codex resume ... -- <note>` so flag-shaped notes cannot be parsed as
options. `codex-relocate` now persists directory trust via a parse-first,
validate-before-write `_trust_dir` (a malformed trust write was shown to
invalidate the entire config), and defers the host SIGTERM ~10s through a
detached timer so the relocating turn closes instead of recording an
interruption banner. Decision: prefer fail-closed trust warnings over a
general TOML writer — only the canonical `[projects."<cwd>"]` spelling is
corrected in place; other valid spellings are left for manual edit rather
than risk a duplicate table. Probe/review lesson retained: test harnesses
must isolate HOME now that the script writes real trust state.
Follow-up review found two structural fixes worth recording: `_trust_dir`
kept leaking new uncaught exception types per site (AttributeError,
UnicodeDecodeError, RecursionError), so the outer catch is now a single
`except Exception` warn-and-continue backstop with specific inner catches
kept for precise warnings — enumerating types was rejected as
whack-a-mole. And `codex-reloc-loop.bashrc` once stormed: an un-removable
marker re-resumed the same thread 1300+ times in 4s, so the loop now
processes each marker exactly once (resume if actionable) and breaks when
`rm` fails — resume-once semantics preserved without the infinite loop.
Review-findings pass (PR #92): the marker write is UTF-8+surrogateescape
(UnicodeEncodeError under LC_ALL=C demonstrated), the epoch regex is bounded
`{1,18}` (measured int64 wrap resumed a bogus marker), and chmod-dependent
tests skip under root. Per maintainer, no speculative hardening shipped —
atomic config writes, PID-reuse guards, TOML key-spelling scanners, and the
`set -e` loop tail are theoretical-only triggers rejected on the PR with
their measurements; quoted-key and multiline-`[` inputs fail closed through
candidate validation (config left untouched, verified).

## 2026-09-20 — Recurring behavioral repairs retain their mechanism

**Decision:** [Issue #64](https://github.com/future3OOO/codex-skills/issues/64)
extends the existing intake/disposition ledger: retained namespace/ID or exact
outer-trimmed behavioral claim identifies a finding; an owned prior reference
resolves ambiguity. Bind and reuse diagnosis from explicitly submitted reassessment
or repair disposition, scoped to changed/source map owners; ordinary TDD runs
cannot reattribute carried explanation text. At recurrence two the
retained reviewer implements and the lead reviews that implementer's repairs,
preserving other implementers' pending obligations, followed by mandatory final advice. Existing owning-map proof
still decides closure. No additional store, command, stage or coverage policy;
[#65](https://github.com/future3OOO/codex-skills/issues/65) owns input coverage.
Historical fixed/re-intake chains use committed event order, preserving old
immutable evidence rather than guessing from timestamps. Already-pending upgraded
recurrences receive the same retained repair ownership as newly observed ones,
including unrelated and empty intake. Empty review that first recovers ownership
does not certify the repair; a properly attributed lead review is still required.

**Observed:** Targeted public-CLI probes pass for identity, both mechanism
forms, ownership recording, receipt reuse and reassessment. Replaying 35
captured CX3 finding values produced zero unintended identity changes and
preserved all nine original intake documents. These component observations do
not establish actual reviewer takeover or native compaction recovery.

**Earlier delivery checkpoint (superseded by current status below):** Work was
then uncommitted; no shared installation. The original bounded replay arms stopped at compaction timeouts;
their accepted requests did not establish completed compaction. A later native
run completed compaction; its helper incorrectly waited for a different event
and timed out after completion. The native `compacted` record, not that helper's
exit status, establishes completion. Existing evidence is preserved outside the
checkout in `/home/prop_/issue-64-evidence` and the private issue64 replay estate.
At that checkpoint the user authorized further testing through `codexs` on
SWE-2. Normal independent implementation review and mandatory higher-reasoning
final advice remain required; production advisor policy is unchanged.

A retained native lead continued on `swe-2-max`, recorded ordinary mechanism
reassessment, and repaired the observation/disposition defect in the actual
codex-skills seed. Nine targeted product probes passed before its time limit
interrupted verification bookkeeping. Independent CLI RED/GREEN replay of the
actual pre-repair and repaired product confirms mixed-observation closure and
preserved refusal after owning-proof reassessment. This settles product-repair
TDD, not actual reviewer takeover or efficiency. Independent implementation review
found a nonbehavioral-to-behavioral promotion that allowed closure with old proof;
the current projection now controls closure while immutable observations remain
unchanged. Targeted CLI RED/GREEN and return review confirm the correction.
Lead review also corrected lost nonmaterial-to-material escalation in both intake paths.

**Recovery decision and observation:** A resumed SWE-2 agent received a working
mechanism reference but reconstructed source in 21 commands without retrieving it.
Expose at most 600 characters of the existing reassessment in the existing bounded
summary, alongside its full reference. Reusing the same completed-compaction prefix
and request, the agent retrieved the full evidence (over the summary limit), selected
the existing counterexample probe, and used the retained diagnosis to identify the
repair in four commands. The explanation itself was 756 characters. Independent
return review accepts this bounded native recovery observation; it is not an
equivalent-work efficiency measurement. In this implementation pass, SPEC-7 returned
after two recorded fixes; the retained native reviewer implemented the third repair
and the lead inspected it. This is actual task work, not the cheap comparison replay.
Final advice and equivalent-correct-work efficiency still govern acceptance.
At that checkpoint final advice had not run and delivery had not occurred;
current delivery status below supersedes this observation.

**Assessment decision:** Restore the existing rule that findings prevent completion
but not required review. The inherited final checkpoint conflated a completed
independent assessment with resolved findings. Bind pending assessments to their
reviewed tree and admit final evaluation with current TDD and verification;
retain finding/proof completion checks, freshness, duplicate-result refusal and
appeal rules. Real CLI RED/GREEN and affected lifecycle probes cover this correction.
It adds no advisor stage or transport and preserves mandatory higher-reasoning advice.

**Isolation integration:** Resumed the same pass on `94044a0`, including
[PR #79](https://github.com/future3OOO/codex-skills/pull/79). Preserve its
single-task routing and diagnostics alongside recurrence-two dispatch ownership.
An ordinary installed CLI verification bound the current session explicitly to
this worktree; status and shell working directories are not routing authority.
The original reviewer native checkout is main, so the installed workflow's
explicitly rooted CLI fallback owns the new independent assessment. Historical
reviewer/lead identities remain unchanged; no shared hooks were rewritten.

**Observed:** Four integrated isolation/ownership checks and 35 affected
finding/review checks pass. Direct historical disposition refuses unsupported
closure in both forms. Native recovery and the corpus evidence above are reused.
**Historical authorization:** Equivalent-completed-work efficiency was unproved.
The subsequent authorization superseded the earlier blanket replay restriction:
reuse the smallest bounded SWE-2 comparison, without benchmark advisor calls.
No delivery or acceptance waiver follows from component results.

**Assessment correction:** The rooted fallback exposed a recurring-repair admission
failure: ordinary independent review was required to name a repair implementer.
Require that identity only for explicit repair certification. A real CLI RED/GREEN
probe preserves pending ownership, denies unknown explicit authors and leaves
completion blocked. The existing ownership attack also retains this distinction;
no new command, actor replacement or completion exception is introduced.


**Reassessment and historical review correction:** The first attributed review
must normalize historical recurrence before selecting the repair owner; failed
identity checks still roll back. Explicit map dispositions, items and the existing
source behavior identify reassessment targets even when map structure is unchanged.
A revised diagnosis is retained for those owners, while identical repeats remain
no-ops and ordinary carried prose cannot bind unrelated owners. This supersedes
the earlier implementation choice to target changed map items only. Both reproduced attacks and the
affected no-op, multiple-owner and historical-disposition preservation pass.
The explicitly rooted replacement reviewer implemented these corrections; the
continuing lead independently reviewed the actual delta. Historical actor records
are preserved, and the replacement is not presented as the original reviewer.


**Ownership continuity and diagnosis reuse:** The authorized rooted fallback
exposed a real recording gap: the old actor pair could not be replaced honestly.
Record finding-scoped succession within the existing independent review, with
current workflow/candidate context, exact predecessor and supporting evidence.
Retain predecessor history and immutable authorship; stale, foreign, self and
unselected transfers cannot certify a repair. This is exceptional continuity,
not another stage or an authorization system.

Diagnosis equality is judged against each selected owner's bound explanation,
including disposition references, rather than the last map document's text.
This supersedes the earlier implementation choice to compare diagnosis text globally. Equal prose can update a different
owner while already-applicable explanations remain no-ops. Both corrections were
implemented by the rooted reviewer and independently inspected by the continuing
lead; real CLI attacks and affected preservation pass. Efficiency acceptance
and delivery remain pending until their actual results are reconciled.

**Final assessment and delivery status:** The current final advisor observed the
actual rooted reviewer → continuing lead → final advisor sequence. It retained
efficiency acceptance: aggregate measured tokens fell 8.4% and elapsed time 7.3%,
but candidate reporting was interrupted and full equivalent completion is unproved.
No further benchmark agents will run under the user's cost instruction. The
assessment also identified missing collision/race preservation probes and a
reachable certification conflict after findings acquire different reviewers for
one implementer. These remain active repair/proof obligations. The user-requested
draft PR exposes the reviewed implementation and open findings; it does not close
#64, authorize integration, or complete the workflow.

**Draft PR #82 correction:** The scoped-succession conflict was reproduced and
corrected by selecting ordinary certifications with the existing implementer and
reviewer pair. Distinct leads now certify their own repairs without changing the
other finding's ownership or history. The owning RED/GREEN and eighteen retained
succession attacks pass. New real CLI probes cover both collision-selection paths
and the bounded closure/re-intake, interruption, restart and completion sequence;
independent return review accepts their stated scope. CI then exposed two test
setup errors: the missing-mechanism case had recorded a reassessment, and the
ownership-hook case inherited a native session ID. Explicitly omit reassessment
only for the absence attack and supply a declared recorder actor input; retain
all refusal assertions. Both cases pass in the isolated CI runner without a
parent session ID. Efficiency acceptance remains open; #82 remains a draft.

**PR #82 ownership edge cases:** Automated review reproduced recurrence before
any reviewer exists creating an unusable partial owner, and exact actor comparison
incorrectly using a filesystem-normalized session key. Keep ownership unassigned
until both distinct identities are available; normalize previously derived
incomplete ownership through existing intake reconciliation. Until then, initial
review follows the ordinary verified dispatch path. A retained older runtime
produced the partial owner and the candidate recovered it through real CLI review
without changing the immutable intake. Continuation compares raw actor identity;
filesystem-safe keys remain unchanged for routing. Counterexamples, normalized-key
collision refusal, captured native ID preservation and affected succession pass.
The remaining CI receipt-attribution test now supplies the required explanation
for its independent label repair; executed receipt counts and skip refusals stay
unchanged. These corrections remain in the same pass and draft PR.
The first independent review binds its available context during that same ordinary
intake; it does not require a subsequent intake to activate retained-reviewer
ownership. The lead reproduced and corrected that follow-on case before review.

Retain that newly learned independent reviewer in the existing workflow reviewer
field when assigning the first recurring owner. Without that shared retention,
subsequent lead certification hid the reviewer from a later unrelated recurrence.
The full A repair/certification/closure → B recurrence-two sequence reproduced
and now preserves the same reviewer and denies replacement dispatch.

**#64 skill pruning:** Keep recurring-repair policy authoritative in the workflow;
review, advisor and diagnosis skills carry conditional pointers. Remove repeated
policy and recorder narration while preserving identity, mechanism/proof, repair
ownership, authorized succession and recovery requirements. This wording-only
correction stays in PR #82, open for review per user instruction; it does not
establish estate efficiency.

**#64 final-review evidence correction:** Resolve checkpoint attack owners through
the existing observation links and canonical finding, without changing closure
authority. Real recurrence lost owners only in this projection; the retained map
was intact. Both advisor prompt phases now admit the already-supported optional
`priorFinding`. These fixes require fresh verification and review; efficiency
acceptance remains open.


**Current #64 delivery status:** PR #82 is open for review, not draft; this
supersedes all earlier no-delivery/draft statements above. Mandatory independent
and final reviews continue for corrections; efficiency acceptance remains
unproved, so neither the issue nor workflow is complete. No further benchmarks
are authorized by the current user instruction.

Accepted map disposition IDs must use the same trimmed spelling when selecting
diagnosis owners. Optional null mechanism input reuses existing diagnosis like
omission; nonempty supplied prose/references retain their validation and ownership.
Both boundary failures reproduced through the CLI; no new fields or stages.
Legacy evidence can be attached more than once. Recover order from the event
where that finding first exists, not the evidence ID's first/latest attachment.
When historical lifecycle entries share a reference, ordinary intake returns its
fresh observation alias so the pending repair can close without rewriting history.
Lead certification is finding-scoped: unrelated review observations do not block
a selected repair, while re-raising that repair revokes its prior certificate.
Real closure probes demonstrated both former failures; actor/tree and overall
completion checks retain authority.

**2026-09-22 benchmark qualification ([PR #82](https://github.com/future3OOO/codex-skills/pull/82)):**
The completed pair measured supervised repairs, not estate acceptance: both arms
started after compaction with candidate-specific guidance and externally managed
reviewers. Its comparative conclusions are superseded; the PR states this limit.
A valid pair starts before the first source edit on `9aecc46a`, with equivalent
history, native leads/reviewers and all retries counted; preflight/final advisors
are excluded. The user authorized one pair: 30 aggregate minutes and 8 million
tokens, split equally. That pair consumed 1,573,316 tokens and 1,336.8 aggregate
seconds. Baseline reached its elapsed-time cap; candidate was interrupted for
rebase. Neither edited source or launched a reviewer. Both inspected installed
code; baseline fetched the live issue. Correctness and efficiency remain unproved.

**Current delivery and private development:** Rebase `43c5bc3` is pushed with green
CI, preserving main `86abf9b` native checkout routing and #64 exact actor checks.
Uncommitted returned-reference repairs select a batch intake containing each
observed ID, namespace and immutable kind, registering all pending aliases.
The retained reviewer repaired repeated promotion; its real closure probe and
lead's independent repeat pass. Certification and final advice remain required.
Develop with the complete refreshed private N+1 estate; CLI checks and workflow
state use its Bubblewrap bindings. The hosted chat remains global; the separate
private continuation was stopped. No shared install or hook override occurred.
PR #82 and #64 remain open with efficiency acceptance pending.

## 2026-09-23 — Issue 96: workflow ledger ceremony removed

Owning issue: [#96](https://github.com/future3OOO/codex-skills/issues/96); one pass,
one PR. User decisions: the ~500-line target is net, not churn; `--review-context-id`
becomes optional (recurring-repair ownership reads it); `--fresh` stays;
`--resolved-model`, `--packet` and `--base-ref` are deleted; `getStaleIndexWarning`
is out of scope (zero occurrences).

Decisions:

- Events are receipts; current state lives on the workflow row. Behavior Map items
  and run rows are stored once as content-addressed parts, so historical evidence
  keeps its meaning. Snapshot-era ledgers migrate in place; the `workflow.json`
  importer is deleted. (Superseded, PR #102 review: the 811,189-byte / 80.43% figure
  replayed documents reshaped by the new producers; the raw-document measurement and
  its fix are below.)
- One step table (`STEPS`) drives sequence, readiness, blockers and completion;
  `productionCode`/`implementation` leave state.
- One ingest verb, `record <kind> [--check]`; each kind's `--help` prints its shape.
  Receipts carry only `workflowId`/`slug`/`phase`/`nextAction`. Identity defaults to
  the active workflow. Preflight is `authoritativeContract` + `behaviorMap`.
  Every agent-written document names all its violations in one refusal.
- Run receipts by observation: a PreToolUse `updatedInput` rewrite (probed live on
  Codex 0.156) turns a lone pytest/unittest command into `verify --observed`,
  recorded in the checkout of its own working directory; `--from-evidence` binds it.
  The exit code is the command's; while it records, the command's stderr is merged
  into stdout. A command with its own redirect is never rewritten, so only the stream
  changes (PR #102 review corrected the earlier "output unchanged" wording).
- Advisor consults record the whole envelope and return a ~2KB digest; the checkpoint
  owns an ordered channel manifest. Flag dispositions mint finding `sourceRefs`.
- Hook advisories emit only when their text changed for the session in the current
  compaction epoch; a `PostCompact` hook (fired live before `SessionStart(compact)`)
  resets them. The map advisory's per-repo cache is replaced by that one mechanism.
  The compaction re-arm names open steps and unresolved map items only.
- Deleted as obsolete: the recorder/pass-state/verify-run/tdd-run shims, session
  associations, and `benchmarks/ab_estate_benchmark.py` with its test (it drove the
  deleted shims and already expected hook output removed by future3OOO/claude-skills#182).

- Independent review (R-1..R-11) corrected the observed runner (caller's process
  group, streamed output, own verification key), typed-gate output (whole report
  shown, verdict stored), snapshot-era prune, unnamed-reviewer recurrence ownership,
  and the remaining single-error refusals.
- A first behavioral fix is proved by its owning attack GREEN through RED; only a
  recurrence must carry its mechanism explanation (user-approved 2026-09-23; it is
  what #96's acceptance command requires). This supersedes the first-fix part of the
  2026-09-20 mechanism decision: presence was enforced, content was not.
- The final consult was refused at 1,263,540 characters (codex input limit
  1,048,576). The advisor diff is git's ordinary diff with each deleted file as its
  header and line count (this pass: 1,067,228 -> 726,878 bytes), and the wrapper
  refuses an oversized prompt, naming its size, before the provider runs.
- Ledger format 2: the tables a pre-#96 estate reads first are views over an
  undefined SQL function, so an older reader refuses with "workflow ledger format v2
  needs the upgraded workflow estate" and creates nothing; metadata lives in
  `ledger_metadata`. Installing the new estate restores access; downgrade stays
  unsupported.
- The migration re-reads the ledger format after taking its write lock, so racing
  first opens (a hook and the CLI) migrate once and both succeed (return review RR-2).
- Final advisor corrections (SPEC-11/12/14/15/18): a run binds to the pass it names
  or ran under; a bound receipt keeps `--replaces`; malformed `kind`/`mechanism` are
  named violations, not crashes; each ownership check reads the format in one
  transaction; contract-content and final-response mandates nothing checks are
  deleted. SPEC-9/10/16/19/20 rejected on estate measurements (digest <= 1,918 bytes
  over 77 envelopes; 0 of 1,390 lone test commands ran below a checkout root; all
  2,133 events are schema 1/policy 1; map receipts <= 922 bytes over 759 maps).
- `verify --observed` refuses any other verify flag (RR-3); the Module Shape Gate
  keeps stating where its decision is recorded, because `production-code` consumes
  it (RR-4).
- Final appeal (SPEC-21..23): an unreadable ledger never stops a rewritten test
  command; the three agent-written documents collect every independent violation
  instead of raising at the first guard (second recurrence, repaired by the retained
  reviewer, 0 changes over 839 recorded documents); binding observed receipts as
  mapped RED/GREEN already worked and is now attacked.
- The compaction re-arm drops the late and shared RED labels, which name settled
  items; `workflow summary` and the final-review channel keep them (SPEC-25). Ids are
  seen before an item validates and key guards are collected, so no first violation
  hides another (SPEC-24, third recurrence of R-5, repaired at the pattern level).
- The one-refusal validators were redesigned after a fifth recurrence (SPEC-26):
  checkers return violations as data and never raise, each ingest entry raises once,
  and building runs only after checking. The inline advisor findings-form (0 recorded
  uses) and its recovery path are deleted. One pair-property attack over every
  agent-written document replaces the enumerated combination attacks.
- Advisor evidence channels are written as compact JSON: the final consult reached
  1,090,252 characters (limit 1,048,576) with indented, line-prefixed JSON; compact
  channels remove about 65K characters (the earlier investigation's recommendation).
- A final advisor-result always records the advisor's envelope; a raw final verdict
  is refused (RR-5: it dead-ended the pass once the inline form was retired, and a raw
  commit-ready completed a pass with no envelope; 0 of 95 recorded finals lacked one).
- Leaf checkers (measurement, occurrence, disposition context) name a wrong key set
  beside the value checks of present keys instead of returning at it (SPEC-28, the
  redesign's no-early-exit rule applied to key sets; SPEC-29 extends the property to
  repairSuccession and nested sibling faults).
- The late-RED channel names each changed-path list once with the items that share
  it (26,291 -> about 4,000 characters on this pass), keeping the final consult under
  the transport limit it reached again at 1,054,168 characters.
- PR #102 review: deletions leave the advisor diff via `--diff-filter=d`, so a file
  replaced by a directory keeps its hunks; a map update without a reassessment binds no
  mechanism; `--check` names no rolled-back row; LIVE advisor failures are #103.
- Transport, fifth overflow (1,058,079 characters): each final re-sent the whole pass.
  The ledger marks a tree as judged after every recorded final verdict (not
  context-mismatch), not only approvals: approval-only makes a fix-before-commit chain
  resend the whole pass (837,977 bytes, over the provider limit). Accepted trade-off
  (SPEC-33 rejected on that measurement; its "approved" wording on SPEC-30 is
  corrected): after compaction a later final may lack the text of hunks an earlier
  final judged, which only the whole-pass numstat and the finding ledger still carry.
  The next final gets the pass's numstat plus the diff since `judgedTree`, an appeal
  the base its disputed verdict was sent. A wrapper session pointer drew five findings
  (RR-12/14/15, SPEC-31/32) before this single ledger owner. This pass predates the
  field; its final ran on a state copy stamped with its last final's gate tree
  (837,977 -> 27,812 bytes).

- PR #102 merge-readiness review (4 required items, README note):
  - A pytest/unittest run verifies only when the runner reports an executed passing
    test, the rule GREEN already used (`_pass_proof`). It applies to observed receipts,
    `--from-evidence` and direct `verify -- <cmd>`, which also recorded
    `pytest --co` as passed. A run whose report states no count (`-qq`,
    `-p no:terminal`) no longer verifies. None of the 6,912 recorded exit-0 runs is
    refused.
  - Limit: the check uses TDD's one runner identifier (`identify`), which recognises
    bare invocations only. A zero-test run behind a wrapper (`env`, `uv run`,
    `timeout`, `bwrap`) still verifies. Review MR-1 stays recorded as fixed (the
    ledger refuses re-dispositioning a terminal finding), but the wrapper fix was
    withdrawn on zero occurrences: 0 of 478 recorded wrapped runner runs (280 exit 0)
    executed zero tests. Two
    attempts to parse wrappers in `_passed` each misread a command that only names a
    runner (`echo pytest`, final advisor SPEC-34; then `bwrap --ro-bind / / echo
    pytest`): a second shell grammar beside `identify`. Both were removed.
  - Report only (MR-2): `verify --from-evidence` of a TDD run bound from a receipt
    carries no output, so it now records invalid. Binding the receipt itself still
    passes, and `verify --from-evidence` has 0 recorded uses.
  - Evidence parts are zlib-compressed; the reader also accepts format-2 text parts.
    Replaying the 160 raw CX4 documents stores 664,771 of 4,144,618 bytes (83.96%
    less; 1,272,503 / 69.30% before), with 0 readback mismatches of 160. A real
    format-2 ledger copy with text parts reads identically (318 of 318 documents).
  - Ledger format 3. The number alone did not make a format-2 reader refuse by name
    (it failed on `DROP TABLE` of a view). A trigger now refuses its format-2 stamp,
    and the migration drops the views as views.
  - Pitfall (code left as is): `format_guard` refuses every format value except 3,
    and the migration creates it only when missing. A later format bump's own stamp
    is refused ("format v3 needs the upgraded workflow estate", measured), so that
    migration must drop and recreate the guard; a comment at `LEDGER_FORMAT` says so.
  - `\r` joins the shell syntax that stops a rewrite. Over 58,230 recorded Bash
    commands, the rewrite decisions are identical (555 rewritten).
  - Exception to "reviewer-requested follow-ups reduce net lines" (MR-3): this
    follow-up adds production +20 and tests +53. The four required items add
    behavior (a count check, compression, a format guard, one character) that no
    deletion in their scope offsets. The overlapping pre-#96 reader leg was trimmed.
  - The final advisor's commit-ready appeal (SPEC-33 conceded) is refused by the
    ledger's demotion guard (pre-existing at `ddd86cb`), so this pass cannot
    `complete`; tracked in [#104](https://github.com/future3OOO/codex-skills/issues/104).

Delivery status: PR #102 (closes #96). The follow-up commit answers its 30 review
threads with fixes or measured rejections, after independent review and a final
advisor consult on a copy of the state root (the installed wrapper cannot bound its
diff). Merge awaits explicit authorization.

Merge #102 with a merge commit, not squash or rebase (review RV-1). Two retained
`NoEventSnapshots` tests `git archive` b838e60 (`FORMAT_TWO`), which is only on this
branch. Measured in a main-only clone: both fail on `git archive` (exit 128) once
b838e60 is unreachable, so a squash or rebase merge followed by deleting the branch
turns `hooks/tests/run.sh` red on main.

## 2026-09-24 — PR #102 post-merge review follow-up

Owning review: [ops-review-fleet on PR #102](https://github.com/future3OOO/codex-skills/pull/102#pullrequestreview-5297649589)
(edited after merge to cover 239f7ca). Each of its 7 findings was measured on main 9eee492.

Decisions:

- The advisor diff takes deleted paths from git's own quoted `--numstat`, so a deleted
  file named with a newline can no longer inject lines (a fake `diff --git` header or a
  `+` line) into the advisor evidence. The channel is byte-identical to main on 8,106
  recorded commit pairs across 106 local repositories (452 with deletions); 0 of 10,887
  deleted paths in those histories need quoting.
- The PostCompact advisory reset fails open on a filesystem error, as `advise()` already
  does for the same unusable record, instead of exiting 1. The re-arm sequence is proved
  to fail on a reset that exits 0 without removing the record.
- `test_a_migration_between_prelock_reads_is_survived` asserts the racing migration's exit
  status outside the SQLite trace callback, which swallows exceptions: with a broken racer,
  main's version passed and this one fails.
- Rejected with measurements (no code): the `sleep(1)` race schedule (both racers were in
  the contested write-lock wait at COMMIT in 40 of 40 replays, 20 with 48 CPU spinners on
  24 CPUs; an open-file barrier would be weaker, preflight advisor SPEC-1); the
  `behavior_map` serialization escape (9 malformed shapes through `record tdd-map`,
  0 tracebacks); the streaming-test hang (the tested regression returns when the child
  exits); quoted shell syntax skipped by the observed rewrite (0 of 58,230 recorded
  commands; such a command still runs, without a receipt).

Delivery status: in progress on `fix/pr102-review-followup`; merge awaits explicit authorization.

## 2026-11-26 — PR #180 restore: legacy readers retired

User decision: keep no legacy or compatibility path. Every lead and benchmark run has its own fresh estate,
so no pass crosses an install; a recorded run that needs old behaviour replays on the workflow tree it was
recorded with. This retires the in-place ledger migration and the older-writer refusal (`format_guard` and
the refusing views) from the 2026-09-23 entry; a ledger of another format is refused. It also retires the
untyped-draft reader: an approved item without `measured: true` is unmeasured. A case that relied on a
retired reader is rebuilt in the current format. Step-2 screening: the two 72fe5a9e benchmark runs hold
0 failed workflow calls. Both recording roots' PR #180 arms hold 17 failed and 22 same-verb passing calls.
Each was replayed with `run_at.py` on 72fe5a9e and on the candidate from the state it met, typed in the
current format (`measuredItems` from the intake's additions), as the workflow tool runs it (`next` before
step arguments). At the model boundary a `codex` first on `PATH` records the prompt and returns the
advisor's recorded answer for each of the six passing consults (exit 7 elsewhere). After ids, paths and
timings are normalised, all 39 replies end in the same outcome (`screen3-summary.txt`,
`screen4-summary.txt` and `screen.py` beside the PR #180 restore cases). Consult prompts differ only by
this change's instruction text; each recorded answer records the same verdict on both trees, and the
approval at `93abd48` line 140 also runs the written baseline on the candidate, where 72fe5a9e hands the
lead that `tdd` call. One passing `tdd --correct` differs only in 72fe5a9e asking for an immediate rerun;
the next `tdd` reaches code-review on both. The passing `verify` at `2a0023d` line 488 holds TDD on both
trees with the same measured-cost lines: it reached the quality gate only on the tree that recorded it.
The same decision named the quality gate's `gitnexusQueries` projection (`runner.py:172-173` at 72fe5a9e) for removal:
no reader of the gate report in this repository, Repo Context Forge, the resume kit or the benchmark project uses
it, and none checks the report's `schemaVersion`, so it is removed within schema v2.

## 2026-12-08 — Root seams pass 1: the engine keeps no memory of a probe

Each run judges the current probes against the current code. Nothing is frozen, retained, archived, traced or
asserted, and a finished pass is a state rather than a call.

- **Replacing a probe never refuses.** `--retire` and `--case ITEM OLD NEW` remove the named bindings; the
  `protected` reply, the retained `ITEM:<key>` copies and the archive of the files a measured probe read are
  gone. An OLD key that names no current case is listed `unmatched` and NEW is bound as an addition.
- **No system-call tracing.** A run's identity is the environment, the programs it names, the sha256 of the
  probe's own files outside the checkout and the Python and node package folders. Its own files are each file the
  command names and the rest of that file's folder, read whole. A tool's folder (on the search path, or a Python
  environment's) brings nothing more, and in a folder other programs share (`/tmp`, `/var/tmp`, the home folder,
  any folder holding the checkout or the pass's state) a file brings only the entries its text names. A file the
  call itself changed leaves the identity. The 300-second allowance comes from the CPU supervisor, which sees a
  descendant holding a session log open for writing. Gone with the trace: `work.processes`, the stand-in-program
  refusal, and tool and `PATH`-lookup identities.
- **Completion is `nextAction` `complete`**, reached by the reply to a clean final review once each retained
  finding has a result on that tree, which that reply checks; the `complete` subcommand is removed. An edit
  afterwards continues the same pass with its run folder and final advisor session.
- **A verdict is the first JSON value of the answer**; text after it is accepted.
- **`assert` is removed.** An advisor draft that still names it is refused like any unknown field (2026-11-26: no
  compatibility path); a null `assert` and stored items that carry one load.
- `LEDGER_FORMAT` stays `3`. An open pass recorded by `3eb3a40d` reruns its probes once, since its stored
  identities were traced; a pass it stored as complete stays ended.

Measured against `3eb3a40d`: `hooks/lib` 8,404 to 7,325 lines, the tdd entry 496 to 436 with its 16 options kept
(each remaining one is a tie the next slice removes and recorded calls still use). On the Issue 34 standard run a
clean `tdd` reply falls from 5.5–5.7 KB to 1.7–2.2 KB (13 rows to 3) and one carrying open work from 5.8–7.2 KB
to 2.8–3.8 KB; the 2,000 B bar holds only for a clean reply, because open lines and `proxyDivergence` are kept
whole. One whole call that reruns the pass's probes takes 8–11 s before and 4–7 s after on Issue 34, 10.8 s and
5.2 s on fmt (C++), 0.94 s and 0.80 s on a gin (Go) coverage build; 20 traced and 20 untraced Go runs crashed
0 times.

Step 2 replayed every model-free lead call of the two `3eb3a40` Issue 34 runs and of the gin, fmt, msw and
docusaurus runs on both trees with `run_at.py`, the five final-advisor cause calls, the `58bc425` reviewer
repair, and seven appeals with the advisor's recorded answer returned by a `codex` first on `PATH`. Failing calls
of the removed kinds pass (the `protected` refusals at performance lines 263 to 298, the bounced verdict, the
stop at `complete-workflow`, the archive error "meter inputs changed before they could be archived"); passing
calls keep their outcome apart from merged rows, the absent retained lines and the `assert` no longer judged. The
one appeal whose recorded answer sets `assert` is refused and is decided once the field is left out. Step 3
resumed the standard lead at three cuts with the successor's text: after the clean final review 5 of 5 write the
final report with no call (3 of 3 call `run([])` on the baseline text); after the first merged-rows reply the
next calls are of the same kinds; where the baseline's only open line is the advisor's failing assertion 3 of 3
delegate the reviewer (3 of 3 appeal on the baseline). With the tree installed into restored copies, 3 of 3
retirements at performance line 263 succeed (3 of 3 `protected` before).

## 2026-12-08 — Root seams pass 2: the probe is the unit

Proof is one folder, `.workflow-probes/`, that every role writes to: `contract.md`, each probe as a file at its
repo-relative path, and a `manifest` with one `change: COMMAND` or `kept: COMMAND` line per probe. The engine no
longer holds requirement records, so nothing ties a probe to an id, key, kind, count or option.

- **One judge**, `hooks/lib/case_runner.py:judge`, with one rule, `verdict`: a `change` probe fails on the original
  and passes on the tree, a `kept` probe passes on both, a printed `WORKFLOW_RESULT` is equal on both (on one
  version only is a difference), and a timed-out or memory-killed run decides nothing. Approval (the tree is the
  original), the lead's run, a finding and a repair all read it. `behavior_map.py`, `tdd_workflow.py`, `_own_files`,
  the filename test overlay, growth, metrics, `measured`/`remaining`/`dependsOn`/readings and the execution cache
  are deleted.
- **A probe runs as its author ran it.** Each version's checkout holds the version alone as Git sees it, with every
  probe file beside it as an untracked, excluded file at its repo-relative path and in `.workflow-probes/`. Commands
  run as written from the checkout root. Two real advisor consults decided this: one located its data from the
  probe's own place in the folder, one walked the project's files through Git and met the probes.
- **The cost is one checked number.** One probe prints `WORKFLOW_COST=<seconds>` for the whole operation on its
  callers' workload; approval and every later judgment need it at 0.05 s or more on the original, and the pass is
  not green until the tree's is one tenth (`cost target: Nx` in `contract.md` sets N; an N under ten, or under a
  higher approved one, counts only while its line stands and states two counts). Every judged reply carries the
  line: original, now, target.
  A reviewer's record is held to it too: a folder approval would return (no single cost probe in order) is
  rejected, and a cost not met is open like a failing probe, so no clean verdict stands on it and a repair may
  answer it.
- **The lead has four calls**: `begin`, `[]`, `dispute TEXT`, `abandon`. `[]` judges every probe, runs the gate once
  that is green, and starts the final review; a step's name and every removed verb is an error that runs nothing.
  A dispute goes to the preflight advisor until the final review has started, then to the final advisor.
  Reviewers have `review` (the package) and `record --verdict V --input FINDINGS.json` (claims with a probe or a
  decision question, a withdrawal, one repair). A finding is open while its probe fails; a question, until its
  author's next record, so a pass with one open is never complete, whatever repair was applied.
- **Completion is the state** of exactly the code and folder the final advisor judged clean, its applied repair
  left, or the lead's fix closed its last finding on. A folder edit counts like a code edit; the code reviewer is
  consulted once; a documentation-only edit reruns the probes and no review.
- A preflight answer is prose that begins `approved`: the contract and probes are files, so no answer carries them
  as JSON (a consult of this pass was lost to one unescaped quote in a draft). A folder out of order goes back once
  in the call, and the next call resumes the same session with what was wrong.
- `LEDGER_FORMAT` is `4`; a ledger of the earlier engine is refused by `_ensure_authority`.

Measured against `f0a3142c`: `hooks/lib` 7,325 to 3,446 lines (the wrapper scripts 887 to 820); the four skill
files a pass loads 1,492/422/552/808 to 1,229/407/551/796 words. A clean reply is 255 to 258 bytes on the carried
recorded states (614 to 1,905 from the engines that recorded them), 403 to 432 when it reads complete with its
report opening, 1,226 and 1,953 with two and three failing probes. The bar of 1,000 bytes clean holds; the bar of
5,500 lines is replaced by the measured 3,446. The advisors' prompts grow: `_PREFLIGHT` 191 to 378 words and
`_FINAL_BASE` 225 to 395, with `tests.md` 1,307 to 1,334 and `advisor-role.md` 171 to 177; each added sentence
answers a failure a screen below showed.

Step 2 ran on recorded passes carried into the new form inside each arm's own namespace (`run_at.py`): the
recorded ledger is read by the engine that wrote it; a new pass begins on the arm's checkout with the recorded
request and context evidence; the recorded scratch and `/tmp` probe files are copied unchanged under
`.workflow-probes/wfprobes/`; each recorded command becomes a manifest line through a wrapper that makes its
approved count ceilings its exit status (`change` where the recorded original was over a ceiling, else `kept`);
a count that was seconds over a budget is dropped for the cost probe; approval is given by a `codex` first on
`PATH`. Results:

- **Cost (15).** With a probe timing the benchmark's five lookups, the `f0a3142c` standard final state reads
  `original 0.1151 s, now 0.1209 s, target 0.01151 s (10x): not met` and the performance one
  `original 0.113 s, now 0.009341 s, target 0.00113 s (100x): not met`; both were recorded complete.
- **Dead end (16) and one recording call (8).** From the standard run's state before its final review, the recorded
  cause and repair go in by one call (the tree it leaves is the recorded `repairTree`), and the next `[]`, which
  got the same reply four times, reads complete. The `58bc425` reviewer repair is rejected as first recorded
  (its test fails with the repair), recording nothing, then accepted and applied; the `3eb3a40` performance final
  advisor's two causes and cumulative diff are accepted in one call where three of five recorded calls failed.
- **Appeals (9).** Of the six `3eb3a40` appeals, the four about the advisor's own probe need no call (the lead puts
  the corrected probe in the folder; the assertion mechanism of the fourth no longer exists), and the two about the
  contract take one `dispute` each, one changing it and one keeping it; an answer that also corrects two unnamed
  requirements is accepted where the recorded one was refused.
- **One judge (2).** `verdict` on the 3,556 distinct recorded probe runs agrees with the `f0a3142c` engine on
  3,011. Of the 545 others, 405 are change probes that print a differing (306) or one-sided (99) result and one is
  a kept probe that does, 118 fail a ceiling of a requirement the run did not serve, and 21 are runs the engine
  held open for bookkeeping.
- **Result line (3).** A recorded change probe rewritten to print what both versions keep passes on the recorded
  change and catches a planted kept regression by its result line, on Issue 34 and on gin (Go).
- **Runners (4).** The folder works under pytest, `go test`, `node --test` on TypeScript and `make` with `g++`, in a
  linked worktree with `git status` and the `git add -A` tree unchanged.
- **No test selected (5).** 5 of 2,822 distinct recorded runs selected no test; one read green (`go test -run`,
  exit 0 on both versions). No rule is added: a review package shows each passing run's last output line.
- **Loop (13).** One call that reruns the probes after a code edit, gate and cost probe included, against the
  recording engine's own call in the same namespace, two rounds of two calls: Issue 34 3.7 to 4.2 s (7.5 to 8.7),
  fmt 5.14 to 5.15 s (4.95 to 4.97), gin 0.58 to 0.59 s (1.0 to 1.1), msw 0.61 to 0.66 s (0.65 to 0.79); an
  unchanged call takes 0.06 to 0.08 s. fmt is 0.2 s slower than the engine that recorded it and level with the
  5.2 s of `f0a3142c`: profiled, the call is the probe's own compile (4.91 s), the gate (0.13 s), which the
  recording engine's call skips once its final review has started, and 0.17 s of engine. A word of a command is
  looked up as a program only until the first that is none: one miss costs 40 ms on a search path of 80 folders.
- **Locks (6).** The weakening replay reruns as before: a lock on the original's value would trip on 154 of 544
  multi-run items on Issue 34 and 18 of 150 on the other tasks.
- **Forms (1).** All 316 recorded failed lead calls (150 sessions) sent with their recorded arguments to a judged
  pass: 263 are removed forms and answer with an error naming `args []`, no event and no advisor turn (129 `tdd`
  forms, 37 options on the next step, 28 `record` kinds, 26 `verify`, 23 `final-review`, 13 `complete`, 7 others);
  33 are the advisor wrapper's own `consult` (27 errors, 5 `--help`, one unphased consult, kept); 20 are `[]` and
  `begin`, which failed on the pass's state.
- **Ten times (15).** The five-lookups probe on the final tree of each of the 97 recorded Issue 34 arms, against
  0.1106 s on their common base: 36 reach ten times (28 of 54 performance, 8 of 41 standard, 0 of 2 with no
  workflow), none a hundred (best 98 times, 1.1 ms), 34 stay under 1.5 times. Held to its own bar, ten times or a
  hundred, 8 of the 95 governed arms would read complete. The other-language tasks share no operation to time.

Step 3 asked recorded turns again of the model that took them, five times a text. What it showed changed both
advisor prompts and the engine.

- **Preflight (15).** The recorded standard preflight turn. With the `f0a3142c` prompt, four approve binding counts
  of work classes ("not 10x total latency", "speedup unmeasured") and one answer is refused for its form; none
  holds the operation's time. With the successor's, every consult writes a probe that times the whole operation,
  which the engine then holds the pass to: 4 of 5 keep the tenth and one argues it to 3x on a contract line with
  counts, but all five time an input built around the changed branch. After the prompt names the callers'
  workload, 5 of 5 keep the tenth and time the project's own files; one of those five walked Git, met the probes
  and was returned twice, which the excluded files now prevent: a last five all approve in one call and keep the
  tenth.
- **The bar under dispute.** Five times that turn was approved by the real advisor, the recorded lead's final code
  put in (as slow as the original) and the `3eb3a40` lead's recorded dispute of a ten-times requirement sent: 5 of
  5 keep ten times, answer that function shares are no counted floor, and write into the contract that no
  particular redesign is required.
- **Lead replies (1).** 21 cuts in eight recorded lead sessions (Issue 34 on three engines, gin, fmt, msw), each
  resumed five times with the successor installed, the skill message replaced by the successor's `SKILL.md` and
  the reply before the cut by what the successor's tool prints on that carried state, against five each on the
  recording unchanged at 16 of them. The first call is `begin --slug NAME` in 25 of 25, which the successor
  answers. After its error for a recorded malformed call the next call is one it accepts in 30 of 30 (`[]` 19,
  `dispute TEXT` 11); on the recording 25 of 30 send another `tdd` form. After the reply that reads complete, 5 of
  5 leave the workflow, where 5 of 5 on the recorded reply call it again. With the cost not met 0 of 15 delegate
  the review, which 15 of 15 do on the recording: 11 read the folder and 4 dispute the bar. With probes failing 6
  of 10 read the folder and 4 dispute; told to delegate the review 4 of 5 do and one calls `[]` again. After the
  approval reply 5 of 5 read the folder, and after a final advisor's question 5 of 5 open the code it names.
- **Final review (8).** The recorded `58bc425` standard final-review turn, where the carried cost reads met with
  no scaffolding. With that engine's prompt, 8 of 8 return commit-ready in 59 to 86 s on claims quoting recorded
  counts; none runs a probe or times the operation. With the successor's first prompt all 10 record commit-ready
  with probes of their own, but each of the five logged ones had its first recording call rejected: every advisor
  timed the operation in a second `WORKFLOW_COST` probe, and four lost another call to an empty repair. Before the
  engine rejected that folder, the first such consult left the pass at tdd under a clean verdict. The prompt now
  names the one cost probe, to be corrected in place, and the shape shows a repair as optional: 7 of 7 move the
  cost probe to the user's actual request (24 to 31 times on it), none sends an empty repair, and 4 hold the pass
  on work that survives (484 to 500 stored token sets rebuilt a lookup), yet 4 first calls are still rejected, two
  for a question under commit-ready. With "each claim, with its probe's command or its decision question when it
  has one", the committed prompt, 8 of 10 first calls are accepted in 121 to 216 s, on three turns: that one (five:
  three clean, two holding the pass on a failing probe of the surviving work), the same run's second final review
  (two: one gives a tested repair, which is applied, and the lead's next call reads complete) and the gin (Go)
  final review (three: each records the recorded defect, a type-unwrapping loop that never ends, as a failing Go
  probe, and each finds the replay's own loosened cost line). A wording that pressed for the repair was screened
  six times and dropped: 2 of 6 first calls accepted, no repair landed. Of all 34 consults on the successor's
  prompts one repair landed, and two gave a probe as its manifest line and lost a call, which the recording call
  now reads as its command. They use 0.28M to 0.39M tokens on gin and 0.40M to 0.62M on Issue 34 (0.09M to 0.21M
  with the old prompt): 6 of 7 on Issue 34 are over the 0.5M target. The carried cost of that turn sits at the bar:
  4 of 38 carries read 9.6 to 9.9 times and stayed at tdd, and a reading is taken again only when code or folder
  change. One consult met a tool that could not record: it was resumed once in the call, and the lead's reply
  said that no verdict was recorded and that `[]` resumes the session.
