# Workflow ownership map

Single ownership prevents contract drift without hiding hard constraints from
an isolated delegate.

A contract belongs in this table only when it has demonstrated competing
ownership, observed drift, or cross-file consumption. This is not an index of
every ownership statement in the estate; an exhaustive registry would be a
second source of truth that drifts on its own.

| Contract | Canonical owner | Other consumers |
|---|---|---|
| Mock ban / real-Seam proof, including project probe selection | `AGENTS.md` Hard Production Invariants | Pointers: preflight probes, `tdd`, diagnose step 1, workflow step 5; the advisor's default launch rules deliver `proof-invariants.md` |
| Workflow coordination and evidence reuse | `repo-production-workflow/SKILL.md` (calls), `repo-production-workflow/FULL-PASS.md` (proof and evidence reuse) | Advisor wrapper; implementation owners: `hooks/lib/case_runner.py` (the folder and its one judge), `hooks/lib/workflow_state.py` (state and evidence binding), `hooks/lib/workflow_cli.py` (commands) |
| Imaginary-risk rule | `AGENTS.md` Hard Production Invariants | Local consequences; the advisor's launch rules |
| Root-cause-first | `AGENTS.md` Hard Production Invariants | `diagnose` owns the tracing procedure |
| GitNexus context/impact doctrine | `AGENTS.md` — GitNexus | The workflow supplies packet-specific facts |
| Execution sequence and phase order | `repo-production-workflow/FULL-PASS.md` | `AGENTS.md` — Production Repo Workflow owns only when skills fire |
| The post-edit comparison loop and MC/DC | `tdd/SKILL.md` (loop), `tdd/tests.md` (MC/DC) | The preflight advisor writes the first probes; workflow step 5 invokes the loop; the final advisor's looks judge against it; Production Code owns outcome authority; `hooks/lib/case_runner.py:judge` gives the one verdict that approval, the lead's run, a finding and a repair read |
| Review ownership | `repo-production-workflow/FULL-PASS.md` | The final Codex Advisor's two looks, each a fresh session, record their verdicts and apply their repairs; the lead answers their questions |
| Readiness, terminal state and post-completion drift | `hooks/lib/workflow_state.py` | `workflow.py` exposes the operator-facing Interface; every read judges what the pass holds against the live code and folder |
| Public workflow status JSON | `hooks/lib/workflow_state.py` | `workflow.py status` emits the canonical `schemaVersion: 1` projection; the re-arm hook and advisor automation consume semantic fields only |
| SQLite ledger schema and transaction mechanics | `hooks/lib/_workflow_db.py` | `workflow_state.py` supplies policy mutations; `state_prune.py` supplies estate retention decisions through the ledger's private inventory/apply Interface |
| The read-only compaction re-arm hook | `hooks/skill-discipline-rearm.py` | `hooks.json` binds it to `SessionStart(compact)`; `install.sh` retires earlier per-tool hooks |
| Repo Context Forge downstream contract | `repo-context-forge/SKILL.md` | `begin` runs the bootstrap; the packet owns the intake gate |
| Size and review budget | `delivery-governance/SKILL.md` | `AGENTS.md` — Production Repo Workflow refers to it |
| Advisor transport | `codex-advisor/SKILL.md` | The workflow retains the stable slug, phase, and terminal-marker contract |
| Transaction doctrine | `production-code/references/transaction-doctrine.md` | Preflight, production-code, and planning skills point to it |
| Quality-review vocabulary | `code-quality/SKILL.md` | `production-code` extends it for implementation |
| Module shape rules | `production-preflight/SKILL.md` | Deep modules, reuse-before-new, shallow-helper debt; `codebase-design` owns the vocabulary |
| Module / Interface / Seam vocabulary | `codebase-design/SKILL.md` | Architecture and preflight skills consume it |

A markdown owner owns the canonical description of a contract, never its
executable behavior. Where a row names both, code establishes what executes;
the user's contract decides whether that behavior is correct.

Workflow state records continuity only. It owns no Git, tree, attestation,
approval, or security contract.
