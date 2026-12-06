"""Repository-scoped production workflow policy and transactional commands."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from functools import cache
from typing import Callable, Sequence

from . import behavior_map
from ._workflow_db import (
    CHECK_ONLY,
    EvidenceWrite,
    _canonical,
    LedgerError,
    LedgerMutation,
    ManifestWrite,
    WorkflowError,
    evidence_write,
    manifest_write,
    mutation as _ledger_mutation,
    read_active,
    read_evidence,
    read_manifest,
)
from .case_runner import refresh_proof, revised_probe, remove_execution_tree, scratch_path as scratch_path
from .command_runner import compact_case_command, display_case_command
from .repo_identity import RepoIdentity
from .workflow_documents import ADVISOR_SHAPES, CASE, RECORD_SHAPES, validate_advisor_projection, validate_design_declaration, quality_candidates
from .state_store import (
    _EXECUTION,
    _candidate_matches,
    _flock,
    _git,
    _paths,
    active_candidate_tree,
    analysis_unchanged,
    comparison_scope,
    is_governance_path,
    is_reviewable_path,
    manifest_diff,
    repo_state_dir,
    tree_manifest,
    utc_timestamp,
)

JsonObject = dict[str, object]
STEP_STATUSES = {"pending", "in-progress", "passed", "not-required", "unavailable"}
FINDING_STATUSES = {"pending", "none", "addressed"}
LIVE_FINDING = {"pending", "rejected"}  # a recorded-again finding joins one of these
REVIEW_SOURCES = {"codex-advisor"}
FINAL_VERDICTS = {"commit-ready", "fix-before-commit", "context-mismatch"}
FIRST_DRAFT = ("Read code-quality once and apply it when choosing the first design. The preflight advisor profiles the original on its callers' real "
               "workload and binds that measurement to each cost as its case: write no profile or cost script, cite a valid measurement you hold. The "
               "first implementation must meet each approved remaining count on that case's whole operation. <current-draft.json> has shape ")

READINESS_FIELDS = ("measuredItems", "workflowId", "tddEvidence", "preflightEvidence", "codeReviewEvidence", "findingStates", "retiring")  # all a readiness derivation reads
WORKFLOW = [sys.executable, str(Path(__file__).resolve().parents[2] / "skills/repo-production-workflow/scripts/workflow.py")]
FINAL_ACTIONS = {"final-review", "re-consult-final-review", "complete-workflow", "address-review-findings"}  # the final advisor may judge
NO_INSTANCE_ID = "this state predates workflow instance identity and can no longer advance; begin a new workflow"
SLUG_MISMATCH = "--slug does not match the active workflow"
INSTANCE_MISMATCH = "--workflow-id does not match the active workflow instance"
PREFLIGHT_CLOSED = "governance revalidation permits only re-verification and review; preflight consults are closed"
TDD_CLOSED = "governance revalidation permits only re-verification and review; the Behavior Map is closed"
MANIFEST_MISSING = "review-manifest-missing"
MANIFEST_STALE = "review-manifest-stale"
QUALITY_GATE_MISSING = "quality-gate-tree-missing"
QUALITY_GATE_STALE = "quality-gate-tree-stale"
STEP_TOOL = "mcp__workflow__run"  # skills/repo-production-workflow/scripts/workflow_tool.py, as a lead's tool list names it


class WorkflowMissing(WorkflowError):
    """No active workflow exists for this repository."""


class WorkflowIncomplete(WorkflowError):
    """The workflow cannot transition to complete."""


def safe_slug(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-._").lower()
    return normalized[:80] or "unnamed-workflow"


def read_workflow(identity: RepoIdentity) -> JsonObject | None:
    try:
        return _effective(identity, read_active(identity), lambda evidence_id: evidence_document(identity, evidence_id))
    except LedgerError as exc:
        raise WorkflowError(str(exc)) from exc


@contextlib.contextmanager
def mutation(identity: RepoIdentity, **binding: str | None):
    with _ledger_mutation(identity, **binding) as transaction:
        _effective(identity, transaction.state, transaction.evidence)
        yield transaction


def _effective(identity: RepoIdentity, state: JsonObject | None,
               evidence: Callable[[str | None], JsonObject | None]) -> JsonObject | None:
    """Derive readiness from bound proof, including reusable evidence after a reverted edit."""
    if not state or state.get("phase") in {"complete", "abandoned"} or not (state.get("tddEvidence") or state.get("tdd") in {"passed", "not-required"}):
        return state
    readiness = _readiness_lines(identity, state, evidence=evidence, keys=True)  # judged, not printed: no command is rendered
    status = "in-progress" if readiness["open"] else "passed" if state.get("tddEvidence") else state["tdd"]
    restore_review = status == "passed" and readiness["reviewCurrent"] and state.get("codeReview") != {"status": "passed", "findings": "none"}
    if state.get("tdd") != status or restore_review:
        state["tdd"] = status
        if restore_review:
            state["codeReview"] = {"status": "passed", "findings": "none"}
        state["nextAction"] = _derive_next_action(state)
    return state


def _require_state(state: JsonObject | None) -> JsonObject:
    if state is None:
        raise WorkflowMissing("no active workflow")
    return state


def _commit(
    transaction: LedgerMutation,
    state: JsonObject,
    kind: str,
    *, evidence: Sequence[EvidenceWrite] = (),
    manifests: Sequence[ManifestWrite] = (),
) -> JsonObject:
    state["updatedAt"] = utc_timestamp()
    return transaction.append(state, kind, evidence=evidence, manifests=manifests)


def _evidence_ready(state: JsonObject, field: str) -> bool:
    """A producer-recorded passed: status alone is a bare claim."""
    return state.get(field) == "passed" and bool(state.get(f"{field}Evidence"))


def _review_ready(review: object, *, final: bool = False) -> bool:
    if not isinstance(review, dict) or review.get("findings") not in {"none", "addressed"}:
        return False
    if not final:
        return review.get("status") in {"passed", "not-required"}
    return review.get("source") in REVIEW_SOURCES and review.get("status") == "commit-ready"


# The one step registry, in workflow order: step -> (state field, readiness).
# Sequence, predecessors and nextAction,
# checkpoint requirements, summary and completion all derive from it.
STEPS: dict[str, tuple[str, Callable[[JsonObject], bool]]] = {
    "repo-context-forge": ("repoContextForge", lambda state: _evidence_ready(state, "repoContextForge")),
    "preflight": ("preflight", lambda state: _evidence_ready(state, "preflight")),
    "tdd": ("tdd", lambda state: state.get("tdd") in {"passed", "not-required"}),
    "verification": ("verification", lambda state: _evidence_ready(state, "verification")
                     and bool(state.get("qualityGateEvidence")) and bool(state.get("qualityGateManifestId"))),
    "code-review": ("codeReview", lambda state: _review_ready(state.get("codeReview"))),
    "final-review": ("finalReview", lambda state: _review_ready(state.get("finalReview"), final=True)),
}
SEQUENCE = tuple(STEPS)


def _allows_next(state: JsonObject, phase: str) -> bool:
    return STEPS[phase][1](state)


def _require_predecessor(state: JsonObject, phase: str) -> None:
    position = SEQUENCE.index(phase)
    if position and not _allows_next(state, SEQUENCE[position - 1]):
        raise WorkflowIncomplete(f"{phase} requires {SEQUENCE[position - 1]}")


def declined(state: JsonObject) -> set[str]:
    """The measured items whose decline its advisor has not judged yet."""
    return {record["target"] for record in state.get("rejections", []) if record.get("status") == "pending"}


def _derive_next_action(state: JsonObject) -> str:
    if state.get("finalReviewContextMismatchEvidence"):
        return "re-consult-final-review"
    if declined(state):  # its advisor judges a decline first
        return "preflight"
    phase = next((phase for phase in SEQUENCE if not _allows_next(state, phase)), "complete-workflow")
    if phase == "code-review" and _stage_unresolved(state, "code-review", "code-review", decisions=False):
        return "tdd"
    if phase == "final-review":
        review = state.get("finalReview", {})
        source = review.get("source") or "codex-advisor"
        if _stage_unresolved(state, "final", source, decisions=False):
            return "address-review-findings"
        if isinstance(review, dict) and review.get("status") == "commit-ready" and not review.get("checked"):
            return "complete-workflow"
        if state.get("finalStarted") and (review.get("status") == "pending" or review.get("findings") == "addressed" or not _stage_unresolved(state, "final", source)):
            return "re-consult-final-review"
        if isinstance(review, dict) and review.get("status") not in {None, "pending"}:
            return "address-review-findings"
    return phase


def begin(identity: RepoIdentity, slug: str, intent: str = "") -> JsonObject:
    normalized = safe_slug(slug)
    if normalized == "unnamed-workflow":
        raise ValueError("workflow requires a non-empty slug")
    now = utc_timestamp()
    head = _commit_oid(identity)
    if head is None:
        raise WorkflowError("workflow begin requires HEAD^{commit}")
    candidate = active_candidate_tree(identity)
    state = {
        "schemaVersion": 1,
        "repo": identity.as_dict(),
        "slug": normalized,
        "workflowId": uuid.uuid4().hex,
        "passStartOid": head,
        "activeCandidateTree": candidate,
        "intent": intent,
        "phase": "intake",
        "nextAction": "repo-context-forge",
        "repoContextForge": "pending",
        "advisorPreflight": {"source": None, "status": "pending", "findings": "pending", "reason": None},
        "preflight": "pending",
        "tdd": "pending",
        "verification": "pending",
        "codeReview": {"status": "pending", "findings": "pending"},
        "finalReview": {"source": None, "status": "pending", "findings": "pending"},
        "createdAt": now,
        "updatedAt": now,
    }
    with mutation(identity, expected_candidate_tree=candidate) as transaction:
        previous = instance_id(transaction.state or {})
        result = transaction.append(state, "begin", activate=True)
    if previous:
        _discard_execution_tree(identity, previous)
    return result


def _commit_oid(identity: RepoIdentity, ref: str = "HEAD") -> str | None:
    try:
        return _git(identity, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode("utf-8").strip()
    except RuntimeError:
        return None


def _is_commit_oid(identity: RepoIdentity, value: object) -> bool:
    return isinstance(value, str) and _commit_oid(identity, value) == value


def _bind_review_to_tree(identity: RepoIdentity, state: JsonObject) -> ManifestWrite | None:
    """Create the lead-review tree binding and reopen independent final review."""
    state["finalReview"] = {"source": None, "status": "pending", "findings": "pending"}
    state.pop("reviewManifestId", None)
    state.pop("reviewHead", None)
    try:
        document = tree_manifest(identity)
    except RuntimeError:
        return None
    if head := _commit_oid(identity):
        state["reviewHead"] = head
    write = manifest_write(state["workflowId"], "lead-review-tree", document)
    state["reviewManifestId"] = write.manifest_id
    return write


def _manifest_drift(
    recorded: dict[str, str], current: dict[str, str], *, stale: str,
) -> str | None:
    difference = manifest_diff(recorded, current)
    if not any(difference.values()):
        return None
    named = "; ".join(f"{kind}={', '.join(paths)}" for kind, paths in difference.items() if paths)
    return f"{stale}: {named}"


def _binding_drift(
    identity: RepoIdentity,
    state: JsonObject,
    binding: str,
    transaction: LedgerMutation | None = None,
    *, current_manifest: Callable[[], dict[str, str]] | None = None,
    ignore_final: bool = False,
) -> str | None:
    field, missing, stale = {
        "review": ("reviewManifestId", MANIFEST_MISSING, MANIFEST_STALE),
        "quality-gate": ("qualityGateManifestId", QUALITY_GATE_MISSING, QUALITY_GATE_STALE),
    }[binding]
    value = state.get(field)
    recorded = (transaction.manifest(value) if transaction is not None else read_manifest(identity, value)) if isinstance(value, str) and value else None
    if recorded is None:
        return missing
    if not ignore_final and state.get("finalStarted") and binding == "quality-gate":  # after the final advisor, the gate is not rerun
        return None
    try:
        current = current_manifest() if current_manifest is not None else tree_manifest(identity)
    except RuntimeError as exc:
        return f"{missing} (uncomputable: {exc})"
    return _manifest_drift(recorded, current, stale=stale)


def _clear_verification(state: JsonObject) -> None:
    """Invalidate acceptance while retaining the prior evidence for audit and drift reporting."""
    state["verification"] = "pending"
    state.pop("verificationEvidence", None)
    state.pop("verificationLatestEvidence", None)
    state.pop("qualityGateEvidence", None)
    state.pop("qualityGateManifestId", None)


def _apply_step(
    identity: RepoIdentity,
    state: JsonObject,
    phase: str,
    status: str,
    findings: str | None = None,
) -> ManifestWrite | None:
    """Validated policy mutation shared by every transactional command."""
    if status not in STEP_STATUSES:
        raise ValueError(f"unsupported workflow status: {status}")
    if phase not in STEPS or phase == "final-review":
        raise ValueError(f"unsupported workflow phase: {phase}")
    _require_open(state)
    if state.get("revalidation") and phase not in {"repo-context-forge", "verification", "code-review"}:
        raise WorkflowError(
            f"governance revalidation permits only context refresh, re-verification, and review; {phase} is closed"
        )
    state.pop("paused", None)
    # Retain executed verification while attack obligations remain pending.
    if phase != "verification":
        _require_predecessor(state, phase)
    manifest = None
    if phase == "code-review":
        if findings not in FINDING_STATUSES:
            raise ValueError("code-review requires --findings pending, none, or addressed")
        state["codeReview"] = {"status": status, "findings": findings}
        state.pop("codeReviewEvidence", None)
        manifest = _bind_review_to_tree(identity, state)
    else:
        if findings is not None:
            raise ValueError(f"{phase} does not accept findings")
        field = STEPS[phase][0]
        if phase == "verification":
            _clear_verification(state)
        else:
            state.pop(f"{field}Evidence", None)
        state[field] = status
    state["phase"] = phase
    state["nextAction"] = _derive_next_action(state)
    return manifest


def set_phase(
    identity: RepoIdentity,
    phase: str,
    status: str,
    *,
    findings: str | None = None,
    slug: str | None = None,
    workflow_id: str | None = None,
    expected_candidate_tree: str | None = None,
) -> JsonObject:
    with mutation(identity, expected_candidate_tree=expected_candidate_tree) as transaction:
        state = _require_state(transaction.state)
        _require_instance(state, slug, workflow_id)
        manifest = _apply_step(identity, state, phase, status, findings)
        return _commit(
            transaction,
            state,
            f"set-{phase}",
            manifests=[manifest] if manifest else [],
        )


def _record_stage_settlement(identity: RepoIdentity, state: JsonObject, candidate: str) -> ManifestWrite | None:
    """Close a review stage mechanically once TDD and verification pass and a pending finding closed on this tree."""
    if state.get("tdd") != "passed" or state.get("verification") != "passed":
        return None
    final = state.get("finalReview") or {}
    specs = ((("final", final.get("source") or "codex-advisor", "final-review-tree"),) if state.get("finalStarted") and not state.get("finalReviewContextMismatchEvidence") and final.get("status") != "commit-ready"
             else (("code-review", "code-review", "lead-review-tree"),) if state.get("codeReviewEvidence") and (state.get("codeReview") or {}).get("status") == "pending" else ())
    for stage, source, kind in specs:
        rows = [e for e in state.get("findingStates", ()) if e.get("stage") == stage]
        if rows and not _stage_unresolved(state, stage, source) and not any(e.get("status") == "rejected" for e in rows) and any(e.get("status") == "resolved" and e.get("settledTree") == candidate for e in rows):
            reviewed = manifest_write(state["workflowId"], kind, tree_manifest(identity))
            state["reviewManifestId"] = reviewed.manifest_id
            if stage == "final":
                state.update(phase="final-review", judgedTree=candidate, finalReview={"source": source, "status": "commit-ready", "findings": "none", "checked": True,
                                                                 **({"intakeEvidence": final["intakeEvidence"]} if final.get("intakeEvidence") else {})})
            else:
                state.update(phase="code-review", codeReview={"status": "passed", "findings": "none"})
            return reviewed
    return None


@comparison_scope()
def commit_tdd(identity: RepoIdentity, slug: str, workflow_id: str | None, summary_doc: JsonObject, *, expected_evidence_id=None,
               tree_before=None, selected_only=False, release: JsonObject | None = None,
               finding_updates: dict[tuple[str, str], JsonObject] | None = None) -> tuple[JsonObject, str, JsonObject | None]:
    """Atomically persist settled comparisons, judgments and evidence references; no workload replay runs inside the ledger lock."""
    with _ledger_mutation(identity, expected_candidate_tree=release and release["intake"]["candidateTree"]) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        if state.get("revalidation") and tree_before is None:
            raise WorkflowError(TDD_CLOSED)  # a rerun of the mapped items re-verifies; the map stays closed
        _require_predecessor(state, "tdd")
        if not state.get("preflightEvidence") or summary_doc.get("workflowId") != state["workflowId"]:
            raise WorkflowError("comparison requires this workflow's recorded preflight")
        if state.get("tddEvidence") != expected_evidence_id:
            raise WorkflowError("probe obligations changed during execution; retry against current evidence")
        previous_doc = None
        items = behavior_map.recorded_map(summary_doc) or []
        candidate = active_candidate_tree(identity)
        drift = None
        # The latest run on the measured tree; none when every case of the call was refused after an edit.
        if tree_before is not None and (run := next((run for run in reversed(summary_doc["runs"])
                                                     if run["candidateTree"] == summary_doc.get("candidateTree", run["candidateTree"])), None)):
            drift = _manifest_drift(tree_before, tree_manifest(identity), stale="candidate changed during comparison")
            if not _candidate_matches(identity, run["candidateTree"]):
                drift = drift or "candidate tree changed during comparison"
            if drift:
                run.update(valid=False, bindingError=drift)
                for entry in items:
                    if entry.get("comparison", {}).get("candidateTree") == run["candidateTree"]:
                        entry["comparison"].update(valid=False, bindingError=drift)
        if "evaluation" not in summary_doc:
            previous_doc = transaction.evidence(expected_evidence_id)
            summary_doc["evaluation"] = behavior_map.evaluation_map(state, previous_doc)
        runs = summary_doc["runs"]
        used = {case["comparison"]["runIndex"] for case in behavior_map.current_cases(items, runs)}
        used.update(entry["comparison"]["runIndex"] for entry in items if entry.get("comparison"))
        used.update(entry["runIndex"] for entry in summary_doc["evaluation"].values())
        used.update(summary_doc.get("comparedRuns", []))
        positions = {old: new for new, old in enumerate(sorted(used))}
        summary_doc["runs"] = [{**runs[old], "runIndex": new} for old, new in positions.items()]
        summary_doc["behaviorMap"] = [{**entry, "comparison": behavior_map.binding(proof, {"runIndex": positions[proof["runIndex"]]},
            {command: positions[index] for command, index in proof.get("caseRuns", {}).items() if index in positions})}
            if (proof := entry.get("comparison")) else entry for entry in items]
        summary_doc["evaluation"] = {key: {**entry, "runIndex": positions[entry["runIndex"]]}
                                     for key, entry in summary_doc["evaluation"].items()}
        summary_doc.pop("comparedRuns", None)
        readiness = None if selected_only else _readiness_lines(identity, state, summary_doc["behaviorMap"],
                    documents=(summary_doc, None), candidate=candidate, keys=True)
        pending = readiness is None or bool(readiness["open"])
        advice = []
        if release:
            advice.append(evidence_write(state["workflowId"], "finding-intake-preflight", release["intake"]))
            for record in state["rejections"]:
                if record.get("status") == "pending":
                    record.update(status="released" if record["target"] in release["released"] else "decided" if record["target"] in release["decided"] else "kept",
                                  advice=advice[0].evidence_id)
            state["measuredItems"] = [name for name in state["measuredItems"] if name not in release["released"]]
        write = evidence_write(state["workflowId"], "tdd", summary_doc)
        state["tddEvidence"] = write.evidence_id
        if finding_updates and not drift:
            for idx, entry in enumerate(state.get("findingStates", [])):
                key = (str(entry.get("intakeEvidenceId", "")), str(entry.get("findingId", "")))
                if entry.get("status") in {"pending", "resolved"} and (settled := finding_updates.get(key)) is not None:
                    state["findingStates"][idx] = {
                        **settled,
                        **({"dispositionEvidenceId": write.evidence_id} if not settled.get("proof") else {}),
                        **({"settledTree": candidate} if settled.get("status") == "resolved" else {}),
                    }
        state["activeCandidateTree"] = candidate
        state["tdd"] = "in-progress" if pending else "passed"
        state["phase"] = "tdd"
        state.pop("paused", None)
        held = [entry for entry in state.get("findingStates", ()) if entry["stage"] == "final" and _finding_unresolved(entry)]
        if pending and (not selected_only or transaction.manifest(state.get("reviewManifestId")) != tree_before):
            _reset_reviews(state)
        elif state.get("finalReview", {}).get("status") == "fix-before-commit" and held and all(entry.get("decision") and not entry.get("proof") and not entry.get("bindings") for entry in held):
            if finding_updates or behavior_map.proof_signature(summary_doc) != behavior_map.proof_signature(previous_doc or transaction.evidence(expected_evidence_id)):
                _reset_reviews(state)
        elif readiness and readiness["reviewCurrent"]:
            state["codeReview"] = {"status": "passed", "findings": "none"}
        manifests = [m] if (m := _record_stage_settlement(identity, state, candidate)) else []
        state["nextAction"] = _derive_next_action(state)
        return _commit(transaction, state, "tdd-comparison", evidence=[*advice, write], manifests=manifests), write.evidence_id, readiness


def _finding_unresolved(entry: JsonObject) -> bool:
    return entry.get("status") == "pending" and entry.get("material") is not False


def _settle_executed(state: JsonObject, execution: JsonObject, evidence_id: str) -> None:
    """Binding predicates settle when they pass; observations with no binding case remain report lines."""
    if state.get("tddEvidence") != execution["measuredEvidence"]:
        raise WorkflowError("comparison evidence changed during finding execution; record the intake again")
    binding = [_finding_state(state, evidence_id, item["id"]) for item in execution["findings"] if item["material"]]
    outcomes = []
    for result in execution["reexecuted"]:
        run, entry = result["execution"], _finding_state(state, result["evidenceId"], result["id"])
        if any(entry is current for current in binding):
            continue
        settled = run["kind"] == "claim" or "error" not in run and run.get("candidate") != "timed-out" and (run.get("candidate") == "passed" if run["kind"] == "probe"
                                          else (run["candidate"] == "passed") == run["applied"])
        outcomes.append((entry, settled))
    for entry, _ in outcomes:  # a finding settles only when every binding case it holds does
        if entry is not None:
            was_pending = entry.get("status") == "pending"
            passed = all(done for other, done in outcomes if other is entry)
            if passed:
                entry.pop("bindings", None)
            new_status = "resolved" if not entry.get("proof") and passed else "pending"
            entry.update(status=new_status, dispositionEvidenceId=evidence_id)
            if new_status == "resolved" and was_pending:
                entry["settledTree"] = execution["measuredTree"]
            elif new_status == "pending":
                entry.pop("settledTree", None)


def _settle_accepted(
    state: JsonObject, stage: str, source: str, findings: list[JsonObject], evidence_id: str,
    *, verdict: str | None = None,
) -> None:
    """Settle open author findings accepted by their author's approval verdict (`complete` or `commit-ready`)."""
    settled = {finding["id"] for finding in findings if not finding["material"]}
    still_binding = {finding["id"] for finding in findings if finding["material"]}
    approving = (stage, verdict) in {("code-review", "complete"), ("final", "commit-ready")}
    for entry in state.get("findingStates", ()):
        if (entry["stage"] == stage and entry["producer"] == source and _finding_unresolved(entry)
                and entry["findingId"] not in still_binding and (approving or entry["findingId"] in settled)):
            if approving and not entry.get("bindings"):
                entry.pop("decision", None)
                entry.pop("proof", None)
                entry.update(status="resolved", dispositionEvidenceId=evidence_id)
            elif entry.get("decision"):
                if entry.get("proof"):
                    del entry["decision"]  # the verdict accepts the decision alone
                else:
                    entry.update(status="resolved", dispositionEvidenceId=evidence_id)


def _review_proof_owed(state: JsonObject) -> list[str]:
    """Open code-review findings that still owe bound TDD cases (`FINDING (ITEM, ...)`)."""
    return [
        f"{entry['findingId']} ({', '.join(sorted(entry['proof']))})"
        for entry in state.get("findingStates", ())
        if entry.get("stage") == "code-review" and entry.get("producer") == "code-review" and _finding_unresolved(entry) and entry.get("proof")
    ]


def _stage_unresolved(state: JsonObject, stage: str, source: str, *, decisions: bool = True) -> bool:
    """Whether any registered finding of this stage and producer is still open."""
    return any(_finding_unresolved(entry) and any(ref.get("stage") == stage and ref.get("producer") == source
                                                  for ref in (entry, *entry.get("observations", [])))
               for entry in state.get("findingStates", []) if decisions or not entry.get("decision") or entry.get("proof"))


def _review_current(state: JsonObject, review: JsonObject | None, candidate: str) -> bool:
    """The one decision, recorded and read, that review passed: a complete verdict on this tree and evidence, none open."""
    return bool(review and review.get("workflowId") == state["workflowId"] and review.get("candidateTree") == candidate and review.get("verdict") == "complete"
                and review.get("tddEvidence") == state.get("tddEvidence") and not _stage_unresolved(state, "code-review", "code-review"))


def commit_findings(
    identity: RepoIdentity, slug: str, workflow_id: str | None, summary_doc: JsonObject, execution: JsonObject,
) -> tuple[JsonObject, str]:
    """Publish executed findings; only an explicit independent verdict completes review."""
    with mutation(identity, expected_candidate_tree=execution["measuredTree"]) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        if summary_doc.get("candidateTree") != execution["measuredTree"]:
            raise WorkflowError("review names a different candidate tree; obtain a current review")
        if "tddEvidence" not in summary_doc:
            raise WorkflowError("review must name the comparison evidence it assessed")
        seen = transaction.evidence(summary_doc["tddEvidence"], restore_runs=False) if summary_doc["tddEvidence"] else None
        if summary_doc["tddEvidence"] is not None and (not seen or seen.get("workflowId") != state["workflowId"] or "behaviorMap" not in seen or "runs" not in seen):
            raise WorkflowError("review comparison evidence is absent or foreign")
        if summary_doc.get("tddEvidence") != state.get("tddEvidence"):
            raise WorkflowError("reviewed comparison evidence changed; inspect the current checkpoint")
        summary_doc["runs"] = execution["runs"]
        write = evidence_write(state["workflowId"], "finding-intake-" + str(summary_doc["stage"]), summary_doc)
        manifest = None
        intake = summary_doc.get("findings", [])
        reference = _register_finding_intake(transaction, state, write.evidence_id, summary_doc, {})
        _settle_executed(state, execution, write.evidence_id)
        if summary_doc["stage"] == "code-review" and "verdict" in summary_doc:  # the verdict that records the review settles what its reviewer accepts
            _settle_accepted(
                state, "code-review", "code-review", intake, write.evidence_id, verdict=str(summary_doc["verdict"]),
            )
        current = _review_current(state, summary_doc if "verdict" in summary_doc else transaction.evidence(
            state.get("codeReviewEvidence"), restore_runs=False) if summary_doc["stage"] == "code-review" else None, execution["measuredTree"])
        if "verdict" not in summary_doc and not current:
            if summary_doc["stage"] == "code-review":
                state["codeReviewIntakeEvidence"] = write.evidence_id
            else:
                state.setdefault("finalReview", {})["intakeEvidence"] = write.evidence_id
                state["repairTree"] = execution["repairTree"]  # this is the most recent successful recording, including a repeated finding
            state["nextAction"] = _derive_next_action(state)
            return _commit(transaction, state, "tdd-finding", evidence=[write]), write.evidence_id
        if not (_allows_next(state, "tdd") and _allows_next(state, "verification")):
            _reset_reviews(state)
        else:
            manifest = _apply_step(identity, state, "code-review",
                                   "passed" if current else "pending", "none" if current else "pending")
        if intake:
            state["codeReviewIntakeEvidence"] = reference
        if "verdict" in summary_doc:  # a later withdrawal settles the verdict it leaves current
            state["codeReviewEvidence"] = write.evidence_id
        state["nextAction"] = _derive_next_action(state)
        return _commit(transaction, state, "record-code-review", evidence=[write],
                       manifests=[manifest] if manifest else []), write.evidence_id



def finding_references(state: JsonObject) -> str:
    return hashlib.sha256(json.dumps([{"evidenceId": ref["evidenceId"], "id": ref["id"]}
            for entry in state.get("findingStates", []) if entry.get("material") is not False
            for ref in [{"evidenceId": entry["intakeEvidenceId"], "id": entry["findingId"]}, *entry.get("observations", [])]], sort_keys=True).encode()).hexdigest()


def retained_stale(identity: RepoIdentity, state: JsonObject, candidate: str | None = None) -> bool:
    """Whether active material findings need (re-)checking on `candidate`."""
    if not any(entry.get("status") != "rejected" and entry.get("material") is not False for entry in state.get("findingStates", ())):
        return False
    checked = (state.get("retainedChecks") or {}).get(candidate or active_candidate_tree(identity))
    cached = evidence_document(identity, checked, restore_runs=False) or {}
    if "results" not in cached or cached.get("findingRefs") != finding_references(state):
        return True
    return any(r["execution"].get("candidate") == "failed" and "failures" not in r["execution"]
               for r in cached["results"] if isinstance(r.get("execution"), dict))


def commit_retained_checks(identity: RepoIdentity, slug: str, workflow_id: str, execution: JsonObject,
                           references: str) -> JsonObject:
    with _ledger_mutation(identity, expected_candidate_tree=execution["measuredTree"]) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        if finding_references(state) != references:
            raise WorkflowError("finding references changed during verification; verify current findings")
        document = {"workflowId": workflow_id, "candidateTree": execution["measuredTree"], "findingRefs": references,
                    "tddEvidence": execution["measuredEvidence"], "runs": execution["runs"],
                    "results": [{"evidenceId": row["evidenceId"], "id": row["id"], "execution": {key: value for key, value in row["execution"].items()
                                 if key in ("kind", "candidate", "applied", "error", "counts", "failures")}} for row in execution["reexecuted"]]}
        write = evidence_write(workflow_id, "retained-checks", document)
        _settle_executed(state, execution, write.evidence_id)
        final = state.get("finalReview", {})
        if final.get("status") == "commit-ready" and final.get("findings") == "pending" and state.get("judgedTree") == execution["measuredTree"]:
            # the ready verdict's open findings ran on the tree it judged: settled, or left for the lead to fix or reject
            final.update(findings="pending" if _stage_unresolved(state, "final", final["source"]) else "none", checked=True)
        manifests = [m] if (m := _record_stage_settlement(identity, state, execution["measuredTree"])) else []
        state["nextAction"] = _derive_next_action(state)
        state.setdefault("retainedChecks", {})[execution["measuredTree"]] = write.evidence_id
        return _commit(transaction, state, "retained-checks", evidence=[write], manifests=manifests)


def _draft_findings(state: JsonObject, findings: list[JsonObject]) -> list[JsonObject]:
    if not (held := state.get("heldFindings")):
        return findings
    by_id = {row["id"]: row for row in held}
    by_id.update((row["id"], row) for row in findings)
    return list(by_id.values())


def hold_draft(identity: RepoIdentity, draft: JsonObject, slug: str | None = None, workflow_id: str | None = None,
               *, findings: list[JsonObject] | None = None) -> None:
    with mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id, require_id=False) if slug or workflow_id else _require_state(transaction.state)
        state["heldDraft"] = draft
        state["heldFindings"] = _draft_findings(state, findings or [])
        _commit(transaction, state, "advisor-held-draft")


_REJ_SHARED = frozenset({"reason", "command", "exitCode", "output", "outputEvidenceId"})


def commit_rejections(identity: RepoIdentity, slug: str, workflow_id: str, records: list[JsonObject]) -> JsonObject:
    """Store rejections once per shared payload, spilling >400 B outputs once into evidence."""
    with mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        spilled, owners, stored = {}, {}, []
        for record in records:
            row = dict(record)
            if len((out := str(row.get("output", ""))).encode("utf-8", "replace")) > 400:
                if out not in spilled:
                    spilled[out] = evidence_write(workflow_id, "rejection-output", {"output": out})
                row["outputEvidenceId"] = spilled[out].evidence_id
                row["output"] = behavior_map.bounded_excerpt(out)
            shared = {k: row[k] for k in _REJ_SHARED & row.keys()}
            if shared and (owner := owners.setdefault(_canonical(shared), row["target"])) != row["target"]:
                row = {k: row[k] for k in row.keys() - _REJ_SHARED} | {"sameRejectionAs": owner}
            stored.append(row)
        state["rejections"] = [*state.get("rejections", []), *stored]
        findings = {record["target"] for record in records if record["kind"] == "finding"}
        for entry in state.get("findingStates", []):
            if (entry["stage"] == "final" or entry.get("decision")) and entry["findingId"] in findings:
                entry["status"] = "rejected"
        final = state.get("finalReview", {})
        if final.get("status") in {"commit-ready", "fix-before-commit"} and not _stage_unresolved(state, "final", final["source"]):
            final.update(status="fix-before-commit", findings="addressed")  # the verdict did not judge this evidence: its advisor's return review does
        state["nextAction"] = _derive_next_action(state)
        return _commit(transaction, state, "lead-rejection", evidence=list(spilled.values()))


def rejection_rows(state: JsonObject) -> list[JsonObject]:
    """Resolve per-batch `sameRejectionAs` rows in order into full rejection records."""
    owners, resolved = {}, []
    for record in state.get("rejections", []):
        base = owners.get(record.get("sameRejectionAs"), {})
        row = {**{k: base[k] for k in _REJ_SHARED & base.keys()}, **record}
        if not row.pop("sameRejectionAs", None):
            owners[row["target"]] = row
        resolved.append(row)
    return resolved


def rejections(state: JsonObject, kind: str) -> dict[str, JsonObject]:
    """The lead's latest rejection of each final finding ("finding") or decline of each measured map item ("item"), by target."""
    return {record["target"]: record for record in rejection_rows(state) if record["kind"] == kind}


_NO_CAS = object()


def commit_evidence_phase(
    identity: RepoIdentity,
    slug: str,
    workflow_id: str | None,
    phase: str,
    evidence_doc: JsonObject,
    *,
    status: str = "passed",
    expected_evidence_id: object = _NO_CAS,
) -> tuple[JsonObject, str]:
    """Commit validated producer evidence and its workflow transition."""
    with mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        field = STEPS[phase][0]
        latest_field = f"{field}LatestEvidence"
        if expected_evidence_id is not _NO_CAS and state.get(latest_field) != expected_evidence_id:
            raise WorkflowError(f"{phase} evidence changed during the run; re-read and re-run the command")
        if phase == "preflight":
            if state.get("preflightLatestEvidence"):
                raise WorkflowError("preflight is already recorded; use tdd-map for subsequent changes")
            advice = state.get("advisorPreflight", {})
            approved = transaction.evidence(advice.get("intakeEvidence")) or {}
            if (advice.get("status") != "approved" or approved.get("verdict") != "approved"
                    or json.dumps(approved.get("preflightDraft"), sort_keys=True) != json.dumps(evidence_doc.get("document", evidence_doc), sort_keys=True)):
                raise WorkflowError("preflight requires advisor approval bound to this exact draft")
            state["measuredItems"] = [item["id"] for item in approved["preflightDraft"]["behaviorMap"] if item.get("measured") is True]
        _apply_step(identity, state, phase, status)
        if phase == "repo-context-forge":
            state["contextReferences"] = list(dict.fromkeys([*state.get("contextReferences", []),
                *((evidence_doc.get("advisorProjection") or {}).get("graph") or {}).get("references", [])]))
        write = evidence_write(state["workflowId"], phase, evidence_doc)
        state[latest_field] = write.evidence_id
        if status == "passed":
            state[f"{field}Evidence"] = write.evidence_id
            if phase == "preflight" and behavior_map.recorded_map(evidence_doc) == []:
                state["tdd"] = "passed"
            state["nextAction"] = _derive_next_action(state)
        return _commit(
            transaction,
            state,
            f"record-{phase}",
            evidence=[write],
        ), write.evidence_id


def record_base_oid(identity: RepoIdentity, slug: str, workflow_id: str | None, oid: str) -> JsonObject:
    """Record the pass's base commit OID, immutable for the life of the pass.

    The Repo Context Forge packet owns base resolution; this recorder only
    stores its resolved commit so every later per-edit measurement reads one
    coherent base. The first recorded OID wins: a rerun that resolves the same
    commit is idempotent, and a differing rerun keeps the original — the
    caller reports that conflict, because a moving base would make successive
    per-edit growth measurements incoherent.
    """
    if not _is_commit_oid(identity, oid):
        raise ValueError("base OID must be a canonical commit OID for this repository")
    with mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        existing = state.get("baseOid")
        if isinstance(existing, str) and existing:
            return state
        state["baseOid"] = oid
        return _commit(transaction, state, "record-base-oid")


def record_pass_start_index(identity: RepoIdentity, slug: str, workflow_id: str | None, repo: str, tree: str) -> JsonObject:
    """Record the pass's first GitNexus index and the tree it holds; the first recorded wins, so
    every later intake's change check compares with the start of the pass."""
    with mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        if state.get("passStartIndex"):
            return state
        state["passStartIndex"] = [repo, tree]
        return _commit(transaction, state, "record-pass-start-index")


def commit_verification(
    identity: RepoIdentity,
    slug: str,
    workflow_id: str | None,
    run: JsonObject,
    *,
    tree_before: dict[str, str] | None,
    report: JsonObject | None = None,
) -> tuple[JsonObject, str, JsonObject]:
    """Merge one completed typed-gate run with the verification evidence current at commit.

    The runner hands over its finished run and the reviewable-tree manifest it
    sampled before the command started; nothing is read ahead of execution, so
    a competing completion that landed meanwhile is merged rather than refused
    and recorded order is completion order. A valid run whose reviewable tree
    differs at commit is retained invalid, naming the drift: its result
    describes another tree. `tree_before` is None only when the runner could
    not sample it, and that run already carries its reason as invalid.
    Readiness and the gate binding follow the latest completion.
    """
    with mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        prior = transaction.evidence(state.get("verificationLatestEvidence"))
        prior_runs = (
            prior["runs"]
            if isinstance(prior, dict) and prior.get("workflowId") == state["workflowId"]
            and isinstance(prior.get("runs"), list)
            else []
        )
        run = dict(run)
        kept = [evidence_write(state["workflowId"], "quality-gate-report", {"report": [report]})] if report is not None else []
        if kept:
            run["reportEvidenceId"] = kept[0].evidence_id
        try:
            current = tree_manifest(identity)
        except RuntimeError as exc:
            current, sampling_error = None, f"the reviewable tree could not be sampled at commit: {exc}"
        if tree_before is not None and run.get("valid") is True:
            drift = (
                _manifest_drift(tree_before, current, stale="reviewable tree changed during the quality-gate run")
                if current is not None else sampling_error
            )
            if drift is not None:
                run["valid"] = False
                run["bindingError"] = drift
        runs = [*prior_runs, run]
        manifests = []
        run["runIndex"] = len(prior_runs)
        if tree_before is not None:
            measured = manifest_write(state["workflowId"], "verification-tree", tree_before)
            manifests.append(measured)
            run["treeManifestId"] = measured.manifest_id
        status = "passed" if run["valid"] is True else "pending"
        _apply_step(identity, state, "verification", status)
        document = {
            "schemaVersion": 1,
            "slug": state["slug"],
            "workflowId": state["workflowId"],
            "status": status,
            "runs": runs,
            "updatedAt": utc_timestamp(),
        }
        if status == "passed":
            manifest = manifest_write(state["workflowId"], "quality-gate-tree", tree_before)
            manifests.append(manifest)
            document["qualityGateManifestId"] = manifest.manifest_id
            state["qualityGateManifestId"] = manifest.manifest_id
        else:
            state.pop("qualityGateEvidence", None)
            state.pop("qualityGateManifestId", None)
        write = evidence_write(state["workflowId"], "verification", document)
        state["verificationLatestEvidence"] = write.evidence_id
        if status == "passed":
            state["qualityGateEvidence"] = write.evidence_id
            state["verificationEvidence"] = write.evidence_id
            if m := _record_stage_settlement(identity, state, active_candidate_tree(identity)):
                manifests.append(m)
            state["nextAction"] = _derive_next_action(state)
        return _commit(
            transaction,
            state,
            "record-verification",
            evidence=[*kept, write],
            manifests=manifests,
        ), write.evidence_id, run


def evidence_document(identity: RepoIdentity, evidence_id: str | None, *, restore_runs: bool = True) -> JsonObject | None:
    if not evidence_id:
        return None
    envelope = read_evidence(identity, evidence_id, restore_runs=restore_runs)
    document = envelope.get("document") if isinstance(envelope, dict) else None
    return document if isinstance(document, dict) else None


def graph_projection(identity: RepoIdentity, value: object, candidate: str) -> JsonObject:
    projection = validate_advisor_projection(value)
    indexed = str(projection["indexedCandidateTree"])
    if indexed == candidate:
        return projection
    if not analysis_unchanged(identity, indexed, candidate):
        raise ValueError("advisor projection does not describe the active candidate tree")
    return {**projection, "reuse": {"candidateTree": candidate,
                                   "basis": "unchanged graph input bytes"}}


def _own_graph(document: object, slug: object, workflow_id: object) -> bool:
    return (isinstance(document, dict) and document.get("schemaVersion") == 1
            and document.get("slug") == slug and document.get("workflowId") == workflow_id)


def _graph_candidate_ready(
    document: object, candidate: str, *, identity: RepoIdentity, slug: object, workflow_id: object,
) -> bool:
    if not _own_graph(document, slug, workflow_id):
        return False
    try:
        graph_projection(identity, document.get("advisorProjection"), candidate)
    except ValueError:
        return False
    return True


def refresh_context(identity: RepoIdentity) -> list[str]:
    """Re-record Repo Context Forge evidence for the active candidate, only when the recorded
    projection no longer describes it; the consumers that need a current snapshot call this."""
    state = _require_state(read_workflow(identity))
    document = evidence_document(identity, state.get("repoContextForgeEvidence"))
    if not _own_graph(document, state.get("slug"), state.get("workflowId")):
        return []  # missing, foreign or corrupt evidence is refused by its consumer, never refreshed over
    try:
        validate_advisor_projection(document.get("advisorProjection"))
        candidate = active_candidate_tree(identity)
    except (ValueError, OSError):
        return []  # invalid projection or uncapturable tree is reported by its consumer
    if _graph_candidate_ready(document, candidate, identity=identity,
                              slug=state.get("slug"), workflow_id=state.get("workflowId")):
        return []
    command = next_operation(identity, {**state, "nextAction": "repo-context-forge"})["command"]
    result = subprocess.run(shlex.split(command), cwd=identity.root, capture_output=True, text=True, check=False)
    if result.returncode:
        raise WorkflowError("Repo Context Forge refresh failed: " + (result.stderr or result.stdout).strip()[-600:])

    current = read_active(identity)
    return [line for line in current.get("contextReferences", []) if line not in state.get("contextReferences", [])]


def _finding_kind(finding: JsonObject) -> str:
    """Classify ledger obligations without rewriting the reviewer's description."""
    return "nonbehavioral" if finding.get("kind") == "nonbehavioral" else "behavioral"


def _register_finding_intake(
    transaction: LedgerMutation, state: JsonObject, intake_id: str, intake: JsonObject,
    intakes: dict[str, JsonObject],
) -> str:
    """Register new obligations while retaining identical pending identities."""
    finding_states = state.setdefault("findingStates", [])
    if not isinstance(finding_states, list):
        raise WorkflowError("recorded finding states are corrupt")
    intakes[intake_id] = intake
    def author(row):
        return row.get("stage"), row.get("producer")
    producer = author(intake)
    def root_of(entry):
        ref = entry.get("canonicalFinding")
        return (ref["evidenceId"], ref["id"]) if ref else (entry["intakeEvidenceId"], entry["findingId"])
    for item in intake["findings"]:
        if item.get("rejected") is True:
            prior = item["priorFinding"]
            document = transaction.evidence(prior["evidenceId"], restore_runs=False)
            observed = next((finding for finding in (document or {}).get("findings", []) if finding["id"] == prior["id"]), None)
            if not document or document.get("workflowId") != state["workflowId"] or author(document) != producer or not observed:
                raise WorkflowError("withdrawal must name this author's recorded observation and its reason")
            intakes[prior["evidenceId"]] = document
            for entry in finding_states:  # a withdrawn observation's retirements end with it
                if "retires" in entry:
                    entry["retires"] = [case for case in entry["retires"] if case["observation"] != prior]
    # Read immutable observations once; the state carries only their identities.
    observed = []
    latest = {}
    def load_intake(reference: str) -> JsonObject:
        if reference not in intakes:
            previous = transaction.evidence(reference, restore_runs=False)
            if (previous or {}).get("workflowId") != state["workflowId"]:
                raise WorkflowError("recorded finding intake is corrupt or foreign")
            intakes[reference] = previous
        return intakes[reference]
    for entry in finding_states:
        refs = [{"evidenceId": entry["intakeEvidenceId"], "id": entry["findingId"],
                 "stage": entry["stage"], "producer": entry["producer"]}, *entry.get("observations", [])]
        root = root_of(entry)
        for ref in refs:
            document = load_intake(ref["evidenceId"])
            if match := next((f for f in document["findings"] if f["id"] == ref["id"]), None):
                observed.append((root, ref, document, {**match, "kind": _finding_kind(match)}))
        latest[root] = entry
    references, pending = set(), []
    for finding in intake["findings"]:
        item = {**finding, "kind": _finding_kind(finding)}
        explicit = item.get("priorFinding")
        matches = {root for root, ref, document, obs in observed if (
            explicit == {"evidenceId": ref["evidenceId"], "id": ref["id"]} if explicit else
            item["id"] == obs["id"] and author(document) == producer
            or item["kind"] == obs["kind"] == "behavioral" and item["claim"].strip() == obs["claim"].strip())}
        if explicit and not matches:
            raise WorkflowError("priorFinding is unrecorded or belongs to another workflow")
        if len(matches) > 1:
            raise WorkflowError("ambiguous finding identity; reference an existing finding with priorFinding")
        prior = latest.get(next(iter(matches), None))
        if prior and prior.get("status") in LIVE_FINDING:
            current = prior
            reference = prior["intakeEvidenceId"]
            if (prior["findingId"] != item["id"]
                    or author(prior) != producer
                    or not any(finding["id"] == item["id"] and _finding_kind(finding) == item["kind"]
                               for finding in intakes[reference]["findings"])):
                reference = intake_id
            prior["material"] = prior["material"] or item["material"]
            if prior.get("decision") and item["material"] and "probe" in item and prior["stage"] == intake["stage"] == "code-review":
                del prior["decision"]  # the binding cause now decides this finding
            if item["kind"] == "behavioral":
                prior["kind"] = "behavioral"
            pending.append((prior, item, any(all(finding.get(k) == item.get(k) for k in ("id", "claim", "kind", "material", "probe", "change", "retires"))
                       and author(document) == producer
                       for root, ref, document, finding in observed
                       if root in matches)))
        else:
            reference = intake_id
            entry = {
                "producer": intake["producer"], "stage": intake["stage"],
                "intakeEvidenceId": intake_id, "findingId": item["id"],
                "material": item["material"], "kind": item["kind"], "status": "pending",
                **({"retires": [{**case, "observation": {"evidenceId": intake_id, "id": item["id"]}} for case in item["retires"]]}
                   if item.get("retires") else {}),
            }
            if prior:
                root = next(iter(matches))
                entry["canonicalFinding"] = {"evidenceId": root[0], "id": root[1]}
            finding_states.append(entry)
            current = entry
        if item.get("decision"):
            current["decision"] = True
        if item.get("proof"):  # a repeated item keeps the cases its first observation saw
            current["proof"] = {**item["proof"], **current.get("proof", {})}
        if item.get("rejected"):  # a withdrawal names one executable observation, not its whole finding
            binding_key = f'{item["priorFinding"]["evidenceId"]}:{item["priorFinding"]["id"]}'
            for target in finding_states:
                if binding_key in (target.get("bindings") or ()):
                    target["bindings"].pop(binding_key, None)
                    if not target["bindings"] and not target.get("proof") and not target.get("decision"):
                        target.update(status="resolved", dispositionEvidenceId=intake_id)
        elif item["material"] and "probe" in item:  # where it binds; only a code-review finding's reviewer waits on it
            current.setdefault("bindings", {})[f'{intake_id}:{item["id"]}'] = intake["candidateTree"]
        root = root_of(current)
        latest[root] = current
        observed.append((root, {"evidenceId": intake_id, "id": item["id"]}, intake, item))
        references.add(reference)
    reference = next(iter(references)) if len(references) == 1 else intake_id
    for prior, item, unchanged in pending:
        live = {(case["id"], case["key"]) for case in prior.get("retires", [])}  # an unindexed repeat adds nothing it lacks
        if (reference == intake_id or intake["producer"] == "code-review" or not unchanged
                or any((case["id"], case["key"]) not in live for case in item.get("retires", []))):
            observation = {"evidenceId": intake_id, "id": item["id"]}
            prior.setdefault("observations", []).append({**observation, "producer": intake["producer"], "stage": intake["stage"]})
            if item.get("retires"):  # each retirement stands on the indexed author observation naming it; its withdrawal ends it
                prior["retires"] = [*prior.get("retires", []), *({**case, "observation": observation} for case in item["retires"])]
    return reference


def record_advisor_result(
    identity: RepoIdentity,
    slug: str,
    workflow_id: str | None,
    stage: str,
    source: str,
    verdict: str,
    *,
    reason: str | None = None,
    design: JsonObject | None = None,
    intake: JsonObject | None = None,
    expected_candidate_tree: str | None = None,
    preflight_draft: JsonObject | None = None,
    submitted_draft: JsonObject | None = None,
    execution: JsonObject | None = None,
) -> JsonObject:
    if source not in REVIEW_SOURCES:
        raise ValueError(f"unsupported reviewer source: {source}")
    if stage == "final" and intake is None:
        raise ValueError("a final advisor-result records the advisor finding envelope (--input)")
    with mutation(identity, expected_candidate_tree=execution["measuredTree"] if execution else None) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        writes = []
        intake_reference = state.get("advisorPreflight", {}).get("intakeEvidence") if stage == "preflight" else None
        intakes = {}
        if intake is not None and any(intake.get(field) != expected for field, expected in (
            ("workflowId", state["workflowId"]), ("stage", stage),
            ("producer", source), *((("verdict", verdict),) if stage == "preflight" else ()),
        )):
            raise WorkflowError("advisor finding intake does not match this workflow result")
        replayed_design = False
        if intake is not None:
            intake["candidateTree"] = expected_candidate_tree or active_candidate_tree(identity)
        if design is not None:
            # The design is a falsifiable hypothesis: a deepened declaration is
            # recorded append-only in the same pass, never a reason to restart.
            candidate = evidence_write(state["workflowId"], "governed-design", design)
            existing_id = state.get("governedDesignEvidence")
            if isinstance(existing_id, str) and transaction.evidence(existing_id) == design:
                replayed_design = True
            else:
                state["governedDesignEvidence"] = candidate.evidence_id
                writes.append(candidate)
        if stage == "preflight":
            if state.get("revalidation"):
                raise WorkflowError(PREFLIGHT_CLOSED)
            if not _allows_next(state, "repo-context-forge"):
                raise WorkflowIncomplete("advisor-preflight requires repo-context-forge")
            if verdict not in {"unavailable", "approved"}:
                raise ValueError("preflight verdict must be approved or unavailable")
            if state.get("preflightLatestEvidence") and verdict == "approved":
                raise WorkflowError("preflight is already recorded; draft consultations are closed")
            current = state.get("advisorPreflight")
            if intake is not None:
                intake["findings"] = _draft_findings(state, intake["findings"])
            state.pop("heldDraft", None)
            state.pop("heldFindings", None)
            recorded_reason = None
            if verdict == "unavailable":
                recorded_reason = str(reason or "").strip() or None
                if not recorded_reason:
                    raise ValueError("preflight unavailable requires --reason")
                if (intake is None and replayed_design and isinstance(current, dict)
                        and current.get("findings") == ("pending" if _stage_unresolved(state, stage, source) else "none")
                        and current.get("source") == source
                        and current.get("status") == verdict
                        and current.get("reason") == recorded_reason):
                    return state
                findings_state = (current or {}).get("findings", "none") if intake_reference else "none"
            else:
                if intake is None or preflight_draft is None:
                    raise WorkflowError("draft advice requires its reviewed preflight artifact")
                if verdict == "approved":
                    missing = [item["id"] for item in preflight_draft["behaviorMap"] if item.get("measured") and "remaining" not in item]
                    if missing:
                        raise WorkflowError("approve an inclusive remaining-work ceiling for " + ", ".join(missing))
                intake["preflightDraft"] = preflight_draft
                if submitted_draft not in (None, preflight_draft):
                    sent = {entry["id"]: entry for entry in submitted_draft["behaviorMap"]}
                    changed = {entry["id"]: {key: entry.get(key) for key in sorted(entry.keys() | sent.get(entry["id"], {}).keys())
                                             if key != "id" and entry.get(key) != sent.get(entry["id"], {}).get(key)}
                               for entry in preflight_draft["behaviorMap"]}
                    edits: JsonObject = {"items": {name: fields for name, fields in changed.items() if fields}}
                    if preflight_draft["authoritativeContract"] != submitted_draft["authoritativeContract"]:
                        edits["authoritativeContract"] = preflight_draft["authoritativeContract"]
                    if gone := [name for name in sent if name not in changed]:
                        edits["removed"] = gone
                    intake["draftEdits"] = edits
                    if added := [name for name in changed if name not in sent]:
                        intake["added"] = added
                findings_state = "none"
            if intake is not None:
                intake_write = evidence_write(
                    state["workflowId"], "finding-intake-preflight", intake,
                )
                writes.append(intake_write)
                intake_reference = intake_write.evidence_id
            state.pop("paused", None)
            state["advisorPreflight"] = {
                "source": source,
                "status": verdict,
                "findings": findings_state,
                "reason": recorded_reason,
                **({"intakeEvidence": intake_reference} if intake_reference else {}),
            }
            if not state.get("preflightEvidence"):
                state["phase"] = "advisor-preflight"
        elif stage == "final":
            state.pop("paused", None)
            if verdict not in FINAL_VERDICTS:
                raise ValueError(f"unsupported final-review verdict: {verdict}")
            current_manifest = cache(lambda: tree_manifest(identity))  # one working-tree scan serves both bindings and the stored manifest
            # the final advisor's own retirement can reopen the map mid-consult; only an approval needs it closed
            ready = (all(_allows_next(state, phase) for phase in SEQUENCE[:SEQUENCE.index("code-review")] if phase != "tdd" or verdict == "commit-ready")
                     and _allows_next(state, "code-review")
                     and (state.get("finalStarted") or not _binding_drift(identity, state, "review", transaction, current_manifest=current_manifest))
                     and not _binding_drift(identity, state, "quality-gate", transaction, current_manifest=current_manifest))
            reason = ("checkout or proof changed after the advisor checkpoint" if execution is None or intake.get("tddEvidence") != state.get("tddEvidence")
                      else "a final result requires current proof, verification and independent review" if not ready else None)
            if reason and not state.get("finalStarted"):
                raise WorkflowIncomplete(reason)
            if execution and verdict != "context-mismatch":
                intake["runs"] = execution["runs"]
            mismatch = verdict == "context-mismatch" and not reason
            intake_write = evidence_write(state["workflowId"], "finding-context-mismatch-final" if mismatch else "finding-intake-final", intake)
            writes.append(intake_write)
            if mismatch:
                state["finalReviewContextMismatchEvidence"] = intake_write.evidence_id
            elif reason:  # keep the answer, not its authority over a checkout or proof it did not judge
                state.pop("finalReviewContextMismatchEvidence", None)
                state["finalReview"] = {"source": source, "status": "pending", "findings": "pending", "intakeEvidence": intake_write.evidence_id, "reason": reason}
            else:
                intake_reference = _register_finding_intake(
                    transaction, state, intake_write.evidence_id, intake, intakes,
                )
                _settle_executed(state, execution, intake_reference)
                _settle_accepted(state, stage, source, intake["findings"], intake_reference, verdict=verdict)
                state["finalStarted"] = True
                reviewed = manifest_write(state["workflowId"], "final-review-tree", current_manifest())
                state["reviewManifestId"] = reviewed.manifest_id
                unresolved = _stage_unresolved(state, stage, source)  # commit-ready only once every material finding is settled
                state["finalReview"] = {
                    "source": source, "status": "fix-before-commit" if unresolved else verdict,
                    "intakeEvidence": intake_write.evidence_id,
                    "findings": "pending" if unresolved else "none",
                }
                state["judgedTree"] = intake["candidateTree"]
                state["repairTree"] = execution.get("repairTree")  # the tree the consult's repair was tested on: a return review's diff starts there
                state.pop("finalReviewContextMismatchEvidence", None)
                state["phase"] = "final-review"
        else:
            raise ValueError(f"unsupported advisor stage: {stage}")
        state["nextAction"] = _derive_next_action(state)
        return _commit(
            transaction, state, f"advisor-{stage}-result", evidence=writes,
            manifests=[reviewed] if stage == "final" and not reason and verdict != "context-mismatch" else (),
        )


def _require_open(state: JsonObject) -> None:
    phase = state.get("phase")
    if phase == "abandoned" or (phase == "complete" and not state.get("revalidation")):
        raise WorkflowError(f"workflow is terminal ({phase}); begin a new pass")


def _require_instance(state: JsonObject, slug: str | None, workflow_id: str | None) -> None:
    if slug is not None and state.get("slug") != safe_slug(str(slug)):
        raise WorkflowError(SLUG_MISMATCH)
    if workflow_id is not None and instance_id(state) != workflow_id:
        raise WorkflowError(INSTANCE_MISMATCH)


def _bound_instance_state(state: JsonObject | None, slug: str | None, workflow_id: str | None, *, require_id: bool = True) -> JsonObject:
    """The active open workflow, checked against any explicit slug and instance id."""
    value = _require_state(state)
    _require_open(value)
    if require_id and instance_id(value) is None:
        raise WorkflowError(NO_INSTANCE_ID)
    _require_instance(value, slug, workflow_id)
    return value


def bound_state(identity: RepoIdentity, slug: str | None = None, workflow_id: str | None = None) -> JsonObject:
    return _bound_instance_state(read_workflow(identity), slug, workflow_id, require_id=False)


def instance_id(state: JsonObject) -> str | None:
    value = state.get("workflowId")
    return value if isinstance(value, str) and value else None


def pause(identity: RepoIdentity, slug: str, workflow_id: str | None, reason: str, *,
          expected_candidate_tree: str | None = None) -> JsonObject:
    if not (cleaned := reason.strip()):
        raise ValueError("pause requires a non-empty --reason")
    with mutation(identity, expected_candidate_tree=expected_candidate_tree) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        state["paused"] = {"reason": cleaned, "at": utc_timestamp()}
        state = _commit(transaction, state, "pause")
    return public_status(state, identity, candidate_tree=expected_candidate_tree, recovery=True, fields=set(state)) if expected_candidate_tree else state


def abandon(identity: RepoIdentity, answer: str | None, workflow_id: str | None = None) -> JsonObject:
    """End the active pass on the user's agreement: `answer`, the user's own reply when the workflow tool's host asked
    them about pass `workflow_id`, must be accept. The pass keeps its evidence, never reads complete, and a new pass can
    begin after it."""
    missing = {None: "only the workflow tool asks the user", "unavailable": "this host cannot ask the user",
               "decline": "the user declined (a host whose approval policy is never declines for them)", "cancel": "the user did not answer"}
    with mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, None, workflow_id)
        _require_open(state)
        if answer != "accept":
            raise WorkflowError(f"abandon needs the user's agreement: {missing.get(answer, 'the user did not answer')}; the pass is unchanged")
        state.pop("paused", None)
        state.update(phase="abandoned", abandoned={"agreement": "the user accepted, asked by the host", "at": utc_timestamp()})
        return _commit(transaction, state, "abandon")


def _finding_state_blockers(state: JsonObject) -> list[str]:
    states = state.get("findingStates", [])
    if not isinstance(states, list):
        return ["finding lifecycle evidence is corrupt"]
    unresolved = [f"{entry.get('stage')}:{entry.get('findingId')}" for entry in states
                  if isinstance(entry, dict) and _finding_unresolved(entry)]
    result = []
    if state.get("finalReviewContextMismatchEvidence"):
        result.append("final-review context mismatch requires re-consultation")
    if unresolved:
        result.append("pending findings: " + ", ".join(unresolved))
    return result


def _finding_state(state: JsonObject, intake_id: object, finding_id: object) -> JsonObject | None:
    return next((entry for entry in state.get("findingStates", [])
                 if (intake_id, finding_id) in ((entry.get("intakeEvidenceId"), entry.get("findingId")),
                     *((ref.get("evidenceId"), ref.get("id")) for ref in entry.get("observations", ())))), None)


CHECKPOINT_PHASES = {"preflight-advice", "code-review", "final-review"}


def _finding_ledger(identity: RepoIdentity, state: JsonObject) -> list[JsonObject]:
    """Every recorded finding's immutable claim and status, with its observations' results on the tree that settled it;
    its intake evidence holds the cases."""
    intakes, ledger, checks = {}, [], {}  # each intake and retained check read once
    rejected = rejections(state, "finding")
    for entry in state.get("findingStates", ()):
        intake_id, disposition = entry["intakeEvidenceId"], entry.get("dispositionEvidenceId")
        if intake_id not in intakes:
            intakes[intake_id] = {f["id"]: f for f in (evidence_document(identity, intake_id, restore_runs=False) or {}).get("findings", ())}
        if disposition not in checks:
            checks[disposition] = {(r["evidenceId"], r["id"]): r["execution"] for r in (evidence_document(identity, disposition, restore_runs=False) or {}).get("results", ())}
        results = [checks[disposition][key] for key in [(intake_id, entry["findingId"]), *((ref["evidenceId"], ref["id"]) for ref in entry.get("observations", []))]
                   if key in checks[disposition]]
        ledger.append({"intakeEvidenceId": intake_id, **{key: entry.get(key) for key in ("producer", "stage", "findingId", "kind", "material", "status")},
                       "claim": intakes[intake_id].get(entry["findingId"], {}).get("claim"),
                       **{key: entry[key] for key in ("canonicalFinding", "observations", "dispositionEvidenceId") if key in entry},
                       **({"results": results} if results else {}),
                       **({"rejection": behavior_map.rejection_view(rejected[entry["findingId"]])} if entry.get("status") == "rejected" else {})})
    return ledger


# Advisor evidence channels in prompt order: (name, description). The wrapper
# frames this manifest; the values below supply its current data.
CHANNELS = (
    ("intent", "original request: the completeness oracle this pass answers to"),
    ("advisor-projection", "advisor projection (schemaVersion 1)"),
    ("behavior-map", "preflight artifact / current probe list with bound comparison outcomes: challenge expectations and coverage"),
    ("finding-ledger", "finding ledger: each finding's immutable claim, status and evidence pointer"),
    ("quality-candidates", "non-blocking gate candidates: locations and matching rules; investigate their actual cost and necessity"),
    ("diff", "current-pass diff: passStartOid^{tree} -> activeCandidateTree; a deleted file is its header and line count"),
)


def _review_entries(
    identity: RepoIdentity, scratch: str | None, items: list[JsonObject],
    rejected: dict[str, JsonObject], earned: dict[str, float],
    runs: list[JsonObject] | None = None, retired: set[str] = frozenset(),
) -> list[JsonObject]:
    """Each map item as a reviewer or advisor reads it: its obligation, its comparison's results, command and failure
    output, and its decline, a settled one without its output and command (retaining bounded reason). Successful
    measured comparisons share their proof. The most CPU-intensive full-size candidate supplies a paired diagnostic excerpt.
    Tree, run and probe-tree labels
    change with every candidate and stay in the evidence read; `proof` changes when a recorded assertion, test input or
    execution input does: the original arms' execution keys and every arm's input digest. Identical displayed proof or
    decline renders once; each later owner names the first."""
    proofs, declines, entries = {}, {}, []
    hottest = None
    for item in items:
        eid, entry = item["id"], {k: v for k, v in item.items() if k != "comparison"}
        if "remaining" in entry:
            entry.pop("measured", None)
        if entry.get("expected") == behavior_map.default_expected(entry):
            entry.pop("expected", None)
        if entry.get("boundaryInputs") == [entry.get("behavior")]:
            entry.pop("boundaryInputs", None)
        rejection = rejected.get(eid)
        pending = rejection is not None and rejection.get("status") == "pending"
        if rejection is not None:
            omit = ("target", "kind", "claim", *(() if pending else ("output", "command")))
            key_fields = {key: value for key, value in rejection.items() if (key, value) != ("exitCode", 0) and key not in omit}
            shown = {key: value for key, value in behavior_map.rejection_view(rejection).items() if (key, value) != ("exitCode", 0) and key not in omit}
            if not pending and shown.get("reason"):
                shown["reason"] = behavior_map.bounded_excerpt(str(shown["reason"]), limit=120)
            if shown.get("command"):
                shown["command"] = compact_case_command(identity, str(shown["command"]), scratch)
            owner = declines.setdefault(_canonical(key_fields), eid)
            entry["rejection"] = shown if owner == eid else {"sameRejectionAs": owner}
        bound_runs = ([c["comparison"] for c in behavior_map.current_cases([item], runs, retired)]
                      if runs is not None else ([item["comparison"]] if item.get("comparison") else []))
        if bound_runs:
            rendered = []
            for run in bound_runs:
                own = (run.get("counts") or {}).get(eid)
                if own is not None and earned.get(eid, float("inf")) < own[1]:
                    entry["earnedBest"] = earned[eid]
                metric_proved = behavior_map.metric_only(item, run, item.get("measured") is True or "remaining" in item)
                expected = run.get("comparison") == "changed" and item.get("kind") != "preservation"
                view, arms = behavior_map.comparison_view(run, detail=True, show_output=not expected), run.get("arms", ())
                recorded = [*(arm.get("key", "") for arm in arms[:(len(arms) + 1) // 2]), *(arm.get("inputs", "") for arm in arms)]
                shown = {**{key: value for key, value in view.items() if key not in {"runIndex", "probeTree"} and value is not None
                            and (key, value) not in (("valid", True), ("sensitive", False))
                            and not (metric_proved and key in {"valid", "differs"})},
                         **({"comparison": "measured"} if metric_proved and view["comparison"] != "preserved" else {}),
                         "command": compact_case_command(identity, str(view["command"]), scratch) if view.get("command") else None,
                         **({"assertion": av} if (av := behavior_map.assertion_verdict(item, run)) else {}),
                         "proof": hashlib.sha256("".join(recorded).encode()).hexdigest()[:12],
                         "arms": "passed" if view["comparison"] == "preserved" or metric_proved else [f"{arm['outcome']}:{arm['exitCode']}" for arm in view["arms"]] if expected
                         else [{key: value for key, value in arm.items() if key != "tree" and value is not False and (key != "resultRef" or "differs" in view)}
                               for arm in view["arms"]]}
                owner = proofs.setdefault(_canonical(shown), eid)
                if owner == eid and run.get("counts") and (view["comparison"] == "preserved" or metric_proved) and not pending:
                    cpu = (arms[-1].get("work") or {}).get("cpuSeconds")
                    if cpu is not None and (hottest is None or cpu > hottest[0]):
                        hottest = cpu, shown, arms
                rendered.append(shown if owner == eid else {"sameProofAs": owner})
            entry["comparison" if len(rendered) == 1 else "comparisons"] = rendered[0] if len(rendered) == 1 else rendered
        entries.append(entry)
    if hottest:
        _, shown, arms = hottest
        for side, arm in (("original", arms[0]), ("candidate", arms[-1])):
            shown.setdefault("work", {})[side] = arm.get("work", {})
            output = "\n".join(line for line in arm.get("output", "").splitlines()
                               if not line.startswith(("WORKFLOW_RESULT=", "WORKFLOW_METRICS="))).strip()
            if output:
                shown.setdefault("output", {})[side] = output if len(output) <= 1600 else output[:1600] + "…"
    return entries


def _pass_diff(identity: RepoIdentity, base_tree: str, candidate_tree: str, *, since: str | None = None) -> bytes:
    """The base_tree -> candidate_tree diff with every deleted file reduced to its header and line count."""
    if since:
        delta = _pass_diff(identity, since, candidate_tree)
        return _git(identity, "diff", "--numstat", base_tree, candidate_tree) + (
            delta or b"no change since the tree your last verdict tested\n")
    deleted = [record.split(b"\t", 2) for record in _git(
        identity, "diff", "--numstat", "--diff-filter=D", base_tree, candidate_tree).splitlines()]
    diff = _git(identity, "diff", "--no-ext-diff", "--binary", "--diff-filter=d", base_tree, candidate_tree)
    return diff + b"".join(b"diff --git a/%s b/%s\ndeleted file: %s\n" % (
        path, path, b"binary" if removed == b"-" else removed + b" lines") for _, removed, path in deleted)


def checkpoint(identity: RepoIdentity, phase: str, *, reconsult: bool = False,
               channel_dir: str | None = None, preflight_draft: JsonObject | None = None) -> JsonObject:
    if phase not in CHECKPOINT_PHASES:
        raise ValueError(f"unsupported checkpoint phase: {phase}")
    if reconsult and phase != "preflight-advice":
        raise ValueError("--reconsult requires preflight-advice")
    state = _require_state(read_workflow(identity))
    workflow_id = instance_id(state)
    candidate = active_candidate_tree(identity)
    if held := phase == "preflight-advice" and state.get("heldDraft") is not None:  # it resumes the consultation that held it
        preflight_draft = state["heldDraft"]
    revalidation = bool(state.get("revalidation"))
    reviewing = phase == "code-review"
    phase_steps = ("repo-context-forge",) if phase == "preflight-advice" else (("tdd", "preflight", "verification") if reviewing else ("tdd", "preflight", "verification", "code-review"))
    requirements = (
        ("workflowId", workflow_id is not None),
        ("open-workflow", state.get("phase") != "abandoned" and (state.get("phase") != "complete" or revalidation) and not (phase == "preflight-advice" and revalidation)),
        ("advisor-stage", reviewing or reconsult or state.get("nextAction") in ({"preflight"} if phase == "preflight-advice" else FINAL_ACTIONS)),
        ("passStartOid", _is_commit_oid(identity, state.get("passStartOid"))),
        *((step, _allows_next(state, step)) for step in phase_steps),
    )
    missing = [name for name, ready in requirements if not ready]
    if reviewing and (owed_proof := _review_proof_owed(state)):
        missing.append("bind cases for open review finding proof before returning to code-review: " + "; ".join(owed_proof))
    declining = reconsult and declined(state)  # a consult on the lead's declines
    if phase == "preflight-advice" and not declining:
        if reconsult:
            missing.append("--reconsult is only for pending measured-item declines")
        if preflight_draft is None:
            missing.append("preflight draft (--preflight-file)")
        if state.get("preflightLatestEvidence"):
            missing.append("preflight is already recorded; draft consultations are closed")
    evidence_id = state.get("repoContextForgeEvidence")
    graph_document = evidence_document(identity, evidence_id)
    projection = None
    if not isinstance(graph_document, dict):
        missing.append("advisor projection evidence")
    elif not _own_graph(graph_document, state.get("slug"), workflow_id):
        missing.append("advisor projection evidence belongs to another workflow")
    else:
        try:
            projection = graph_projection(identity, graph_document.get("advisorProjection"), candidate)
        except ValueError as exc:
            missing.append(str(exc))
    design_evidence_id = state.get("governedDesignEvidence")
    if design_evidence_id:
        try:
            validate_design_declaration(evidence_document(identity, design_evidence_id))
        except ValueError as exc:
            missing.append(str(exc))
    readiness = None
    if phase == "final-review":
        pending = [] if state.get("nextAction") == "re-consult-final-review" else (readiness := _readiness_lines(identity, state))["open"]
        if pending:
            missing.append("unresolved named comparisons: " + ", ".join(pending))
        if not state.get("finalStarted") and (drift := _binding_drift(identity, state, "review")):
            missing.append(drift)
        if drift := _binding_drift(identity, state, "quality-gate"):
            missing.append(drift)
        if channel_dir is not None and not missing and not state.get("finalStarted"):
            # the first ready final consult, marked before its advisor is asked: whatever it records, a later repair returns to it
            with mutation(identity) as transaction:
                transaction.state["finalStarted"] = True
                _commit(transaction, transaction.state, "final-consult")
    result = {  # what its wrapper and its reader use
        "phase": phase,
        "ready": not missing,
        "missing": missing,
        "slug": state.get("slug"),
        "workflowId": state.get("workflowId"),
        "nextAction": state.get("nextAction"),
        "sessionMode": "resume" if reconsult or held or phase == "final-review" and state.get("finalStarted") else "create",  # its own session, from its first consult on
        "passStartOid": state.get("passStartOid"),
        "activeCandidateTree": candidate,
        "scratchPath": scratch_path(identity, state),
        "tddEvidence": state.get("tddEvidence"),
    }
    shape = json.loads(ADVISOR_SHAPES["preflight" if phase == "preflight-advice" else "review" if phase == "code-review" else "final"])
    if phase == "code-review":
        result.update(review_commands(identity, state, candidate))
    elif declining:
        shape["draft"] = json.loads('{"items":[{"id":"BM_X","remaining":0}],"removed":["BM_Y"]}')
    result["responseFormat"] = json.dumps(shape)
    if state.get("tddEvidence"):
        result["evidenceCommand"] = shlex.join([*WORKFLOW, "evidence", "--repo", identity.root, "--evidence-id", state["tddEvidence"]])
    if channel_dir is None:
        return result
    # The map shows each recorded result; freshness is judged once, by the readiness read_workflow derived in this scope.
    ledger = _finding_ledger(identity, state)
    if phase == "preflight-advice" and preflight_draft is not None:
        draft_id = evidence_write(str(workflow_id), "preflight-draft", preflight_draft).evidence_id
        map_content = {"digest": draft_id, "draft": preflight_draft}
    else:
        items, document = current_map(identity, state)
        items = items or []
        contract = ((evidence_document(identity, state.get("preflightEvidence")) or {}).get("document") or {}).get("authoritativeContract")
        earned: dict[str, float] = {}
        for case in (document or {}).get("evaluation", {}).values():
            if behavior_map.has_saving(case):
                cid, best = case["id"], case["saving"]["best"]
                earned[cid] = min(earned.get(cid, best), best)
        map_items = [item for item in items if item["id"] in declining] if declining else items
        shared = _review_entries(identity, result["scratchPath"], map_items, rejections(state, "item"), earned,
                                 runs=(document or {}).get("runs", []), retired=behavior_map.retired_keys(state))
        readiness = readiness or _readiness_lines(identity, state)
        map_content = (_canonical({"preflightInterpretation": contract, "preflightFindings": state.get("advisorPreflight", {}).get("intakeEvidence"),
                                   "open": readiness["open"], "reviewCurrent": readiness["reviewCurrent"]})[:-1]
                       + ',"items":[\n' + ",\n".join(map(_canonical, shared)) + "\n]}") if contract or items else None
    since = (state.get("repairTree") or state.get("judgedTree")) if phase == "final-review" else (
        (evidence_document(identity, state["codeReviewEvidence"], restore_runs=False) or {}).get("candidateTree") if reviewing and state.get("codeReviewEvidence") else None)
    gate_doc = evidence_document(identity, state.get("qualityGateEvidence")) or {}
    gate_rep = (evidence_document(identity, (gate_doc.get("runs") or [{}])[-1].get("reportEvidenceId")) or {}).get("report") or []
    values = {
        "intent": (None, state.get("intent") or None),
        "advisor-projection": (evidence_id, projection),
        "behavior-map": (None if preflight_draft is not None else state.get("tddEvidence"), map_content or None),
        "finding-ledger": (None, ledger or None),
        "quality-candidates": (state.get("qualityGateEvidence"), (quality_candidates(gate_rep[0]) if gate_rep else None) or None),
        "diff": (None, None if "passStartOid" in missing else _pass_diff(
            identity, f"{state['passStartOid']}^{{tree}}", candidate, since=since)),
    }
    result["channels"] = []
    Path(channel_dir).mkdir(parents=True, exist_ok=True)
    for position, (name, description) in enumerate(CHANNELS):
        evidence, content = values[name]
        if not content:
            continue
        data = content if isinstance(content, bytes) else (
            content if isinstance(content, str) else json.dumps(content, sort_keys=True, separators=(",", ":"))).encode("utf-8")
        if since and name == "diff":
            description = f"the whole pass's changed files (numstat), then the diff since {since}, the tree your last verdict tested; full diff: git diff {state['passStartOid']} {candidate}"
        path = os.path.join(channel_dir, f"{position}-{name}")
        with open(path, "wb") as handle:
            handle.write(data)
        result["channels"].append({"name": name, "evidenceId": evidence, "bytes": len(data),
                                   "contentPath": path, "description": description})
    return result


def complete(
    identity: RepoIdentity, *, slug: str | None = None, workflow_id: str | None = None,
    expected_candidate_tree: str | None = None,
    recheck: Callable[[], object] | None = None,
) -> JsonObject:
    if recheck is not None:
        prelim = _require_state(read_workflow(identity))
        _require_instance(prelim, slug, workflow_id)
        candidate = expected_candidate_tree or active_candidate_tree(identity)
        if prelim.get("tdd") == "passed" and prelim.get("verification") == "passed" and retained_stale(identity, prelim, candidate):
            recheck()
    with mutation(identity, expected_candidate_tree=expected_candidate_tree) as transaction:
        state = _require_state(transaction.state)
        _require_instance(state, slug, workflow_id)
        state.pop("paused", None)
        state.pop("revalidation", None)
        # Behavior Map closure and design coverage are judged from the evidence
        # this transaction sees, so a concurrent map change cannot slip through.
        candidate = active_candidate_tree(identity)
        step_missing = [field for field, ready in STEPS.values() if not ready(state)]
        missing = _readiness_lines(identity, state, evidence=transaction.evidence)["open"] + _finding_state_blockers(state) + (step_missing if instance_id(state) else ["workflowId", *step_missing])
        if (recheck is None and any(entry.get("status") != "rejected" and entry.get("material") is not False for entry in state.get("findingStates", ()))
                and candidate not in state.get("retainedChecks", ())):
            missing.append("retained findings not checked on active candidate tree")
        graph_id = state.get("repoContextForgeEvidence")
        graph_document = transaction.evidence(graph_id) if isinstance(graph_id, str) else None
        if (
            not _graph_candidate_ready(
                graph_document, candidate,
                identity=identity, slug=state.get("slug"), workflow_id=state.get("workflowId"),
            )
            and "repoContextForge" not in missing
        ):
            missing.append("repoContextForge")
        if missing:
            raise WorkflowIncomplete("workflow incomplete: " + ", ".join(missing))
        if drift := _binding_drift(identity, state, "review", transaction):
            raise WorkflowIncomplete(f"the reviewed tree changed after the final review: {drift}")
        if drift := _binding_drift(identity, state, "quality-gate", transaction):
            raise WorkflowIncomplete(f"the quality gate did not cover the current tree: {drift}")
        state.pop("finalStarted", None)
        state["phase"] = "complete"
        state["nextAction"] = "delivery-and-reviewer-completion"
        result = _commit(transaction, state, "complete")
    _discard_execution_tree(identity, state["workflowId"])
    return result


def _discard_execution_tree(identity: RepoIdentity, workflow_id: str) -> None:
    cache = repo_state_dir(identity) / "execution-trees" / workflow_id
    scope = _EXECUTION.get() or {}
    if owned := scope.get("cache_root") == cache:  # this command holds the lock; its trees are not published
        scope.pop("finish", None)
    if cache.exists():
        with contextlib.nullcontext() if owned else _flock(cache.with_suffix(".lock")):
            if cache.exists():
                remove_execution_tree(cache)


def _reset_reviews(state: JsonObject) -> None:
    """Reopen review; once the final advisor has judged the pass, only its re-check reopens."""
    if not state.get("finalStarted"):
        state["codeReview"] = {"status": "pending", "findings": "pending"}
    state["finalReview"] = {"source": None, "status": "pending", "findings": "pending"}
    state.pop("finalReviewContextMismatchEvidence", None)


@comparison_scope()
def invalidate_after_edit(identity: RepoIdentity, path: str | None) -> tuple[JsonObject | None, list[str]]:
    """Observe the candidate once; return actual paths for the hook's local feedback."""
    state = read_active(identity)
    candidate = active_candidate_tree(identity)
    changed = [path] if path is not None else []
    if state is not None and state.get("activeCandidateTree") == candidate:
        return state, changed
    with _ledger_mutation(identity) as transaction:
        state = transaction.state
        candidate = active_candidate_tree(identity)
        if state is not None and state.get("activeCandidateTree") == candidate:
            return state, changed
        if state is not None and state.get("phase") == "abandoned":  # an edit after abandonment starts nothing
            return state, changed
        if state is None:
            return None, sorted(set(changed)
                | set(_paths(identity, "ls-files", "--modified", "--others", "--exclude-standard", "-z"))
                | set(_paths(identity, "diff", "--cached", "--name-only", "-z")))
        uncomparable = False
        try:
            observed = _paths(identity, "diff", "--no-renames", "--name-only", "-z", state["activeCandidateTree"], candidate)
        except RuntimeError:
            observed = _paths(identity, "ls-files", "--modified", "--others", "--exclude-standard", "-z")
            observed += _paths(identity, "diff", "--cached", "--name-only", "-z")
            uncomparable = True
        changed = sorted(set(changed) | set(observed))
        governance = uncomparable or any(is_governance_path(p) for p in changed)
        reviewable = (state.get("phase") != "complete" and not state.get("revalidation")
                      and (uncomparable or any(is_reviewable_path(p) for p in changed)))
        if not (reviewable or governance):
            return state, changed
        if not governance and not state.get("finalStarted") and _binding_drift(identity, state, "quality-gate", transaction) is None:
            state["activeCandidateTree"] = candidate
            return _commit(transaction, state, "verified-candidate-observed"), changed
        def material(value: JsonObject) -> str:
            return json.dumps({k: v for k, v in value.items() if k != "nextAction"},
                              sort_keys=True)

        before, before_next = material(state), state.get("nextAction")
        state["activeCandidateTree"] = candidate
        state.pop("paused", None)
        if reviewable:
            state["phase"] = "implementation"
            kind = "production-edit-invalidated"
        else:
            kind = "governance-edit-invalidated"
            if state.get("phase") == "complete":
                state["revalidation"] = True
        if not state.get("finalStarted"):
            _clear_verification(state)
        _reset_reviews(state)
        state["nextAction"] = _derive_next_action(state)
        # A repeated observation must preserve the producer's nextAction and
        # avoid a duplicate ledger event when no material state changed.
        if material(state) == before:
            if before_next is not None:
                state["nextAction"] = before_next
            return state, changed
        return _commit(transaction, state, kind), changed


def public_status(state: JsonObject, identity: RepoIdentity, *,
                  fields: set[str] | None = None, candidate_tree: str | None = None,
                  recovery: bool = False) -> JsonObject:
    """Project evidence-bound state; unsupported graph claims stay pending."""
    graph_needed = recovery or fields is None or bool(fields & {"repoContextForge", "gitnexus"})
    candidate = candidate_tree or (active_candidate_tree(identity) if recovery else state.get("activeCandidateTree"))
    graph_id = state.get("repoContextForgeEvidence")
    graph_document = evidence_document(identity, graph_id) if graph_needed else None
    if recovery:
        ready = _allows_next(state, "repo-context-forge") and (
            candidate is None or _graph_candidate_ready(
                graph_document, candidate,
                identity=identity, slug=state.get("slug"), workflow_id=state.get("workflowId"),
            )
        )
    else:
        ready = _allows_next(state, "repo-context-forge") and _own_graph(graph_document, state.get("slug"), state.get("workflowId"))
        if ready:
            try:
                validate_advisor_projection((graph_document or {}).get("advisorProjection"))
            except ValueError:
                ready = False
    stored = state.get("repoContextForge")
    result = {
        **state,
        **({"activeCandidateTree": candidate} if candidate is not None else {}),
        "repoContextForge": stored if ready or stored != "passed" else "pending",
        "gitnexus": "passed" if ready else "pending",
    }
    if not recovery and (fields is None or "remaining" in fields):
        rem: JsonObject = {}
        if steps := [name for name in STEPS if not STEPS[name][1](result)]:
            rem["steps"] = steps
        if findings := open_findings(identity, state):
            rem["findings"] = findings
        if dec := sorted(declined(state)):
            rem["declined"] = dec
        if state.get("tdd") != "passed" and (tdd_doc := evidence_document(identity, state.get("tddEvidence"))):
            items = behavior_map.recorded_map(tdd_doc) or []
            runs = tdd_doc.get("runs") or []
            retired = behavior_map.retired_keys(state)
            ev_list = [{**e, "caseKey": behavior_map.case_key(e["id"], runs[e["runIndex"]]), "comparison": runs[e["runIndex"]]}
                       for e in behavior_map.evaluation_map(state, tdd_doc, True).values()
                       if isinstance(e.get("runIndex"), int) and 0 <= e["runIndex"] < len(runs)]
            if open_lines := behavior_map.open_obligations(items, ev_list, behavior_map.current_cases(items, runs, retired), True, tuple(state.get("measuredItems", ()))):
                rem["open"] = open_lines
        result["remaining"] = rem
    # Recovery feeds the router, which still needs the individual binding decisions.
    if not recovery and "rejections" in result and (fields is None or "rejections" in fields):
        result["rejections"] = behavior_map.group_rejections(rejection_rows(state))
    if recovery:
        drift = _binding_drift(identity, state, "quality-gate") if state.get("qualityGateEvidence") else None
        if drift:  # a stale projection is refreshed by the consumer that needs it, not routed to the lead
            result.update(verification="pending", bindingError=drift)
            result["nextAction"] = _derive_next_action({**result, "repoContextForge": stored})
    if fields is None:
        # The recorded task text is multi-KB and already in the caller's context; it, and the identifiers a reader never
        # sends back, are read on request (--fields intent) and by the advisor checkpoint, never by default.
        return {key: value for key, value in result.items() if key not in ("intent", "schemaVersion", "slug", "workflowId")}
    if "scratchPath" in fields:  # where the advisor's findings name its probes
        result["scratchPath"] = scratch_path(identity, state)
    return {key: value for key, value in result.items() if key in fields}


def current_map(identity: RepoIdentity, state: JsonObject) -> tuple[list[JsonObject] | None, JsonObject | None]:
    fields = ("preflightLatestEvidence",) if state.get("preflight") == "pending" else ()
    for field in (*fields, "tddEvidence", "preflightEvidence"):
        document = evidence_document(identity, state.get(field))
        if (items := behavior_map.recorded_map(document)) is not None:
            return items, document if "behaviorMap" in document else None
    return None, None


def _readiness_lines(identity: RepoIdentity, state: JsonObject, items: list[JsonObject] | None = None, *,
                     documents: tuple[JsonObject | None, JsonObject | None] | None = None,
                     candidate: str | None = None,
                     evidence: Callable[[str | None], JsonObject | None] | None = None, keys: bool = False) -> JsonObject:
    """Derive open obligations for the active candidate; cached per comparison scope."""
    candidate = candidate or active_candidate_tree(identity)
    held = scope.setdefault("readiness", {}) if items is None and documents is None and (scope := _EXECUTION.get()) else {}
    key = (identity.root, candidate, keys, evidence is None and state.get("preflight") == "pending" and state.get("preflightLatestEvidence"),
           _canonical({field: state.get(field) for field in READINESS_FIELDS}))
    if key in held:
        return held[key]
    if evidence is not None:
        documents = (evidence(state.get("tddEvidence")), evidence(state.get("preflightEvidence")))
    if documents is None:
        items, document = current_map(identity, state) if items is None else (items, evidence_document(identity, state.get("tddEvidence")))
    else:
        document = documents[0]
        items = behavior_map.recorded_map(*documents) if items is None else items
    items, judged, current = _derived_readiness(identity, state, items or [], document, candidate)
    evaluation, observations = judged
    scratch = scratch_path(identity, state)
    names = {(entry["id"], entry["comparison"]["command"]): entry.get("caseKey") or behavior_map.case_key(entry["id"], entry["comparison"])
             for entry in (*observations, *evaluation)} if keys else {}
    def display(identifier, command):
        return names.get((identifier, command)) or display_case_command(identity, command, scratch)
    work = {}
    lines = behavior_map.open_obligations(items, evaluation, observations, keys, tuple(state.get("measuredItems", [])), work=work, display=display)
    due = {(issue.index, issue.archived) for issues in work.values() for issue in issues if issue.runnable}
    held[key] = {"open": lines, "work": work, "due": due, "reviewCurrent": current}
    return held[key]


def _derived_readiness(identity: RepoIdentity, state: JsonObject, items: list[JsonObject], document: JsonObject | None,
                       candidate: str) -> tuple[list[JsonObject], tuple[list[JsonObject], list[JsonObject]], bool]:
    """The judgment readiness lines are written from: the map's items, its retained and current cases judged for
    freshness on the candidate, and whether the review is current."""
    evaluation = [{**entry, "caseKey": behavior_map.case_key(entry["id"], document["runs"][entry["runIndex"]]),
                   "comparison": dict(document["runs"][entry["runIndex"]])} for entry in behavior_map.evaluation_map(state, document, True).values()]
    retired = behavior_map.retired_keys(state)
    observations = behavior_map.current_cases(items, (document or {}).get("runs", []), retired)
    refresh_proof(identity, [*observations, *evaluation], state["workflowId"], candidate=candidate)
    for entry in observations:
        run = entry["comparison"]
        if run["fresh"] and run["candidateTree"] != candidate and behavior_map._case_issue(entry):
            preserved = run["originalTree"] if entry.get("kind") == "preservation" else None
            if revised_probe(identity, run, candidate, preserved):
                run.update(fresh=False, freshnessReason="bound case inputs changed")
    review = evidence_document(identity, state.get("codeReviewEvidence"))
    return items, (evaluation, observations), _review_current(state, review, candidate)

def next_operation(identity: RepoIdentity, state: JsonObject, readiness: JsonObject | None = None, *,
                   preflight_file: str | None = None, explicit_tdd: bool = False) -> JsonObject:
    """Bind the selected operation once: `workflow.py next` and a stale context refresh run its command."""
    scripts = Path(__file__).resolve().parents[2] / "skills"
    cli = WORKFLOW
    bound = ["--repo", identity.root, "--slug", state["slug"],
             "--workflow-id", state["workflowId"]]
    action = state.get("nextAction")
    if state.get("phase") == "abandoned" or state.get("phase") == "complete" and not state.get("revalidation"):
        return {"command": None}
    if action == "repo-context-forge":
        command = [sys.executable, str(scripts / "repo-context-forge/scripts/bootstrap.py"),
                   "--repo", identity.root, "--workflow-slug", state["slug"],
                   "--base", state.get("baseOid") or state["passStartOid"]]
        command += ["--revalidate"] if state.get("repoContextForgeEvidence") else ["--mode", "intent"]
    elif action == "verification":
        command = [*cli, "verify", *bound, "--kind", "quality-gate", *([] if state.get("baseOid") else ["--base-ref", state["passStartOid"]])]
    elif action == "complete-workflow":
        command = [*cli, "complete", *bound]
    elif action in {"preflight", "final-review", "re-consult-final-review"}:
        preflight = action == "preflight"
        declaration = evidence_document(identity, state.get("governedDesignEvidence")) or {}
        consult = [sys.executable, str(scripts / "codex-advisor/scripts/advisor_consult.py"), "--quiet", "--slug", state["slug"],
                   "--phase", "preflight-advice" if preflight else "final-review", "--cwd", identity.root]
        if not preflight:
            reply = {"command": shlex.join(consult if declaration else [*cli, "paths", "--repo", identity.root, "--workflow-id", state["workflowId"]])}
            if action == "re-consult-final-review" and (pending := open_findings(identity, state)):
                reply["findings"] = pending
            return reply
        advice = state.get("advisorPreflight", {})
        intake = evidence_document(identity, advice.get("intakeEvidence")) or {}
        draft = intake.get("preflightDraft")
        # Publish the advisor-approved preflight draft once recorded.
        if advice.get("status") == "approved" and intake.get("verdict") == "approved" and draft and not state.get("preflightEvidence"):
            return {"command": shlex.join([*cli, "record", "preflight", *bound])}
        if state.get("preflightEvidence"):  # the lead's declines go to the session that bound the items
            return {"command": shlex.join([*consult, "--reconsult"])}
        design = repo_state_dir(identity) / "designs" / f"{state['workflowId']}.md"
        if design.is_file():
            consult += ["--design-file", str(design)]
        elif declaration.get("status") == "absent":
            consult += ["--design-absent", declaration["reason"]]
        if state.get("heldDraft") is not None:  # the consult resumes the round that held it
            return {"command": shlex.join(consult)}
        reply = {"command": shlex.join(consult), "args": ["--preflight-file", preflight_file or "<current-draft.json>"]}
        if not preflight_file:
            reply["input"] = FIRST_DRAFT + RECORD_SHAPES["preflight"] + ". " + CASE
        return reply
    elif action == "code-review":
        return {"command": None, "input": "Delegate code-review to the pass's reviewer now: until it is tasked the host runs no other call. Its checkpoint supplies the verdict command."}
    elif action in {"tdd", "address-review-findings"}:
        command = [*cli, "tdd", *bound]
        if explicit_tdd:
            return {"command": shlex.join(command)}
        pending = open_findings(identity, state)
        readiness = readiness if readiness is not None else _readiness_lines(identity, state, keys=True)
        work, run = readiness["work"], readiness["due"]
        stale = bool(run) or (not work and state.get("tdd") == "passed" and retained_stale(identity, state))
        operation = {"command": shlex.join(command) if stale or not (work or pending) else None}
        instructions, advice = [], {}
        decisions = rejections(state, "item") if work and not run else {}
        for name, issues in (() if run else work.items()):
            for issue in issues:
                label = "" if issue.action in {"ceiling", "metric"} else f"{name}: "
                command = display_case_command(identity, issue.command, scratch_path(identity, state)) if issue.command else ""
                instructions.append(label + issue.message + (": " + command if command else ""))
            record = decisions.get(name, {})
            if record.get("status") == "kept" and any(issue.action == "ceiling" for issue in issues):
                if ref := record.get("advice"):
                    advice.setdefault(ref, []).append(name)
        for ref, targets in advice.items():
            document = evidence_document(identity, ref, restore_runs=False) or {}
            reason = " ".join(f["claim"] for f in document.get("findings", ()) if f.get("claim"))
            instructions.append(f"Advisor kept {', '.join(targets)}. {reason}".rstrip())
        if advice:
            operation["evidence"] = list(advice)
        if pending:
            operation["findings"] = pending
            if not state.get("finalStarted") and _stage_unresolved(state, "code-review", "code-review"):
                owed = _review_proof_owed(state)
                operation["input"] = (
                    f"Bind a case under each item named in finding proof ({'; '.join(owed)}) via tdd --case ITEM 'COMMAND' before returning to code-review."
                    if owed and not any(row.get("probe") for row in pending) and state.get("verification") == "passed" else
                    "Repair every reviewer finding and bind a case under each item its proof names, then tdd; the reviewer gets the combined repair once."
                )
                if owed and state.get("verification") == "passed":
                    operation["proofOwed"] = owed
            elif not stale:
                reasons = [*(f"{r['findingId']} failed {f['check']}: observed {f['observed']}, required {f['required']}" + (f" ({f['detail']})" if f.get("detail") else "")
                             for r in pending for f in r.get("failures", ())),
                           *(f"{r['findingId']}: bind {', '.join(r['proof'])} via tdd --case ITEM 'COMMAND'" for r in pending if r.get("proof")),
                           *(f"{r['findingId']} decision: {r['decision']}; edit the code or run tdd --report 'REASON'" for r in pending if r.get("decision"))]
                if reasons:
                    operation["input"] = "\n".join(dict.fromkeys(reasons))
        if instructions:
            if operation.get("input"):
                instructions.append(operation["input"])
            operation["input"] = "\n".join(dict.fromkeys(instructions))
        return operation
    else:
        command = [*cli, "status", "--repo", identity.root]
    return {"command": shlex.join(command)}


def review_commands(identity: RepoIdentity, state: JsonObject, candidate: str, *, repo: bool = True) -> dict[str, str]:
    """The reviewer's commands bound to this source and evidence; without `repo` they run from the checkout and do not name it."""
    record = [*WORKFLOW, "tdd", *(("--repo", identity.root) if repo else ()), "--as", "review", "--workflow-id", str(instance_id(state))]
    verdict = shlex.join([*record, "--expected-candidate-tree", candidate, "--tdd-evidence", state.get("tddEvidence") or "null"])
    # Both verdicts ready to run, each taking the findings as --input VERDICT.json: an unmet requirement is recorded as easily as completion.
    return {"verdictCommand": verdict + " --verdict complete", "unmetVerdictCommand": verdict + " --verdict incomplete"}


def open_findings(identity: RepoIdentity, state: JsonObject) -> list[JsonObject]:
    """Each unresolved finding as its author recorded it where it bound, stateless and self-contained."""
    rows, scratch, checks = [], scratch_path(identity, state), {}
    for entry in state.get("findingStates", []):
        if not _finding_unresolved(entry):
            continue
        finding = bound_finding = None
        refs = [*reversed(entry.get("observations", ())), {"id": entry["findingId"], "evidenceId": entry["intakeEvidenceId"]}]
        for ref in refs:
            document = evidence_document(identity, ref["evidenceId"], restore_runs=False) or {}
            if match := next((item for item in reversed(document.get("findings", ())) if item["id"] == ref["id"]), None):
                finding = match if finding is None or (match.get("material") and not finding.get("material")) else finding
                bound_finding = bound_finding or (match if match.get("execution", {}).get("comparison") else None)
        if finding is None:
            continue
        row = {"findingId": entry["findingId"], "claim": finding["claim"]}
        if entry.get("proof"):
            row["proof"] = sorted(entry["proof"])
        if entry.get("decision") and finding.get("decision"):
            row["decision"] = finding["decision"]
        source = bound_finding or finding
        if run := source.get("execution", {}).get("comparison"):
            row["probe"] = display_case_command(identity, run["command"], scratch)
            sides = ("candidate", "with the diff") if "change" in source else ("original", "candidate")
            row["results"] = [f"{sides[arm['source'] == 'current']} {arm['outcome']} (exit {arm['exitCode']})" + (": " + arm["outputTail"].strip() if arm.get("outputTail") else "")
                              for arm in behavior_map.comparison_view(run)["arms"]]
        if (disp := entry.get("dispositionEvidenceId")):
            if disp not in checks:
                checks[disp] = {(r["evidenceId"], r["id"]): r["execution"]
                                for r in (evidence_document(identity, disp, restore_runs=False) or {}).get("results", ())}
            for ref in refs:
                if ex := checks[disp].get((ref["evidenceId"], ref["id"])):
                    if ex.get("counts"):
                        row["counts"] = ex["counts"]
                    if ex.get("failures"):
                        row["failures"] = [*row.get("failures", ()), *ex["failures"]]
                    elif ex.get("error"):
                        row["failures"] = [*row.get("failures", ()), {"check": "probe", "observed": ex["error"], "required": "valid passing run"}]
        rows.append(row)
    return rows


def next_step(identity: RepoIdentity, state: JsonObject, readiness: JsonObject | None = None, *, selected: JsonObject | None = None, **options: object) -> JsonObject:
    """The next operation as a lead is told it: the blocking tool runs the bound command, so none is printed to paste into a shell."""
    operation = dict(selected) if selected is not None else next_operation(identity, state, readiness, **options)
    args = operation.pop("args", [])  # the tool's args as given, <…> placeholders filled as input describes
    return {**({"tool": STEP_TOOL, "args": args} if operation.pop("command", None) else {}), **operation}


def operation_receipt(state: JsonObject, identity: RepoIdentity, *, readiness: JsonObject | None = None, obligations: bool = True,
                      selected: JsonObject | None = None, **details: object) -> JsonObject:
    """Return the committed operation's result and its current continuation."""
    if CHECK_ONLY.get():
        return details
    if obligations and (details.get("kind") == "tdd" or state.get("nextAction") in {"tdd", "address-review-findings"}):
        readiness = readiness if readiness is not None else _readiness_lines(identity, state)
        details["open"] = readiness["open"]  # whether review is current is the state's
    return {"nextAction": state.get("nextAction"), "next": next_step(identity, state, readiness, selected=selected), "phase": state.get("phase"), **details}  # no identifier: the lead sends none back


@comparison_scope()
def summary(identity: RepoIdentity, slug=None, workflow_id=None) -> str:
    """The pass for a resuming lead; the compaction re-arm drops the review labels
    which include settled review labels."""
    state = read_workflow(identity)
    if state is None:
        return "Workflow state unavailable; do not infer that any workflow step passed."
    _require_instance(state, slug, workflow_id)
    state = public_status(state, identity, recovery=True, fields=set(state) | {"activeCandidateTree", "bindingError"})
    gate_drift = state.get("bindingError")
    advisor, code_review, final_review = (
        value if isinstance(value := state.get(field), dict) else {}
        for field in ("advisorPreflight", "codeReview", "finalReview")
    )
    records = {"advisor-preflight": f"{advisor.get('status')}/{advisor.get('findings')}",
               "code-review": f"{code_review.get('status')}/{code_review.get('findings')}",
               "final-review": f"{final_review.get('status')}/{final_review.get('findings')}"}
    action = state.get("nextAction")
    readiness = _readiness_lines(identity, state, keys=True) if action in {"tdd", "address-review-findings"} else None
    operation = next_step(identity, state, readiness)
    tool = operation.pop("tool", None)
    text = (
        f"Active workflow: slug={state.get('slug')} workflowId={state.get('workflowId')} "
        f"candidate={state.get('activeCandidateTree')} phase={state.get('phase')} next={action}. "
        + "\nNext invocation: " + (f"tool {tool}" if tool else "none; see input" if operation.get("input")
                                   else f"none; workflow {'abandoned' if state.get('phase') == 'abandoned' else 'complete'}") + "\n"
        + "".join(f"{key}: {json.dumps(value) if isinstance(value, list) else value}\n" for key, value in operation.items())
        + (f"Binding: {gate_drift}. " if gate_drift else "")
        + " ".join(f"{field}={state[field]}" for field in (
            "preflightLatestEvidence", "tddEvidence", "verificationLatestEvidence", "qualityGateManifestId") if state.get(field)) + ". "
        # Evidence-aware, not the raw status: a compacted session reads this line, and a phase
        # claimed without producer evidence is pending everywhere else in the workflow.
        # Open work only: a settled step or record is context the lead already holds.
        + "Open: " + (", ".join(
            f"{name}={records.get(name) or state.get(STEPS[name][0]) or 'pending'}" for name in (*STEPS, "advisor-preflight")
            if not (STEPS[name][1](state) if name in STEPS else advisor.get("findings") not in {None, "pending"})
        ) or "none") + ". "
        + (f" Advisor outage: {advisor.get('reason')}." if advisor.get("status") == "unavailable" else "")
        + (
            f" Paused: {str(paused.get('reason'))[:160]}."
            if isinstance(paused := state.get("paused"), dict)
            else ""
        )
        + " Missing state is pending, never success."
    )
    suffix = " …"
    return text if len(text) <= 3000 else text[:3000 - len(suffix)].rsplit(" ", 1)[0] + suffix
