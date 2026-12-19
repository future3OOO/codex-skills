"""Repository-scoped production workflow policy and transactional commands."""
from __future__ import annotations

import ast
import codecs
import contextlib
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Literal, Sequence

from ._workflow_db import EvidenceWrite, LedgerError, LedgerMutation, WorkflowError, evidence_write, mutation as _ledger_mutation, read_active, read_evidence
from .case_runner import (
    FOLDER, _MANIFEST, _indexed, _tree_entries, folder_text, folder_tree, judge, new_folder, remove_execution_tree, restore_floor,
    CaseOwners, case_owners, native_output, probe_slot, scratch_path as scratch_path, store_folder,
)
from .repo_identity import RepoIdentity
from .workflow_documents import validate_advisor_projection, validate_design_declaration
from .state_store import (
    _EXECUTION, _candidate_matches, _flock, _git, active_candidate_tree, analysis_unchanged, changed_paths,
    comparison_scope, drifted_since, is_reviewable_path, read_blobs, replacing_ignored_directory, repo_state_dir, utc_timestamp,
)

JsonObject = dict[str, object]
SKILLS = Path(__file__).resolve().parents[2] / "skills"
ENDED = {"abandoned"}  # a pass its user dropped; a complete one continues with its next edit
NO_INSTANCE_ID = "this state predates workflow instance identity and can no longer advance; begin a new workflow"
SLUG_MISMATCH = "--slug does not match the active workflow"
INSTANCE_MISMATCH = "--workflow-id does not match the active workflow instance"
VERDICTS = ("commit-ready", "fix-before-commit", "context-mismatch")  # the final advisor's one recording call
LOOKS = 2  # the final review's fresh advisor sessions, each given the whole change

sys.path.insert(0, str(SKILLS / "production-code/scripts"))
try:
    from _quality_gate import path_policy
finally:
    sys.path.pop(0)


class WorkflowMissing(WorkflowError):
    """No active workflow exists for this repository."""


def safe_slug(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-._").lower()
    return normalized[:80] or "unnamed-workflow"


def read_workflow(identity: RepoIdentity) -> JsonObject | None:
    """The active pass with its next action as the checkout stands now: what was judged, gated or reviewed on one
    code and folder counts for no other, so an edit continues the pass and completion is a state, not a call."""
    try:
        state = read_active(identity)
    except LedgerError as exc:
        raise WorkflowError(str(exc)) from exc
    return _live(identity, state)


def _live(identity: RepoIdentity, state: JsonObject | None) -> JsonObject | None:
    if state and state.get("phase") not in ENDED:
        candidate, folder = active_candidate_tree(identity), folder_tree(identity)
        state["looks"] = _looks(identity, state, candidate, folder)
        state["nextAction"] = next_action(identity, state, candidate, folder)
    return state


def _require_state(state: JsonObject | None) -> JsonObject:
    if state is None:
        raise WorkflowMissing("no active workflow")
    return state


def _commit(transaction: LedgerMutation, state: JsonObject, kind: str, *, evidence: Sequence[EvidenceWrite] = ()) -> JsonObject:
    state["updatedAt"] = utc_timestamp()
    state.pop("nextAction", None)  # derived on every read, never stored
    state.pop("looks", None)
    return transaction.append(state, kind, evidence=evidence)


def _same_code(identity: RepoIdentity, recorded: object, current: str) -> bool:
    """Whether a result bound to the `recorded` tree still describes `current`: no reviewable path differs."""
    return isinstance(recorded, str) and not any(map(is_reviewable_path, changed_paths(identity, recorded, current)))


def _at(identity: RepoIdentity, record: object, candidate: str, folder: str | None) -> bool:
    return isinstance(record, dict) and record.get("folder") == folder and _same_code(identity, record.get("tree"), candidate)


def open_findings(state: JsonObject) -> list[JsonObject]:
    """Each finding still open: a question its author has not replaced, or a probe the last judgment did not pass.
    Nothing else closes a finding, and nothing else keeps one open: its probe is a manifest line like any other.
    A finding its author neither withdrew nor replaced is recorded `live`; one that was coverage or a report line, `note`."""
    failing = set((state.get("judged") or {}).get("open", ()))
    return [entry for entry in state.get("findings", ()) if entry["status"] == "live"
            and ("decision" in entry or entry.get("probe") in failing)]


def _asks(state: JsonObject) -> list[JsonObject]:
    return [entry for entry in open_findings(state) if "decision" in entry]


def _ast_risk(before: ast.AST, after: ast.AST, path: str) -> str:
    """Compare paired trees once. String edits alone stay low anywhere, but count toward body confinement."""
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    boundaries = {*functions, ast.ClassDef, ast.Lambda, ast.If, ast.IfExp, ast.Match, ast.For, ast.AsyncFor,
                  ast.While, ast.Try, ast.TryStar, ast.BoolOp, ast.Assert}
    conditional = {ast.Compare, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp}

    def production():
        return bool(path) and is_reviewable_path(path) and path_policy.classify_path(path).role == path_policy.ROLE_PRODUCTION

    def boundary(node):
        # Only chained comparisons and filtered comprehensions have guarded operands.
        if type(node) is ast.Compare:
            return len(node.ops) > 1
        if type(node) in conditional:
            return any(gen.ifs for gen in node.generators)
        return type(node) in boundaries

    def collect(root, found):
        # A replacement can itself contain guards and declarations. Visit them in the
        # same order as the paired walk, stopping at each protected subtree.
        pending = [root]
        while pending:
            node = pending.pop()
            if type(node) is list:
                pending.extend(node)
            elif isinstance(node, ast.AST):
                if boundary(node):
                    found.append(node)
                else:
                    for field in node._fields:
                        pending.append(getattr(node, field))

    stack = [(before, after, None)]
    untouched = object()
    changed = untouched
    structural = False
    path_budget = 0
    while stack:
        if path_budget:
            path_budget -= 1
            if not path_budget and not production():
                return "structure changed"
        left, right, body = stack.pop()
        if left is right:
            continue
        kind = type(left)
        paired = kind is type(right)
        if paired and body is not None:
            protected = kind in boundaries
            if kind in conditional:
                protected = boundary(left)
                paired = protected == boundary(right)
            if paired and protected:
                body[0].append(left)
                body[1].append(right)
                continue
        if paired:
            if kind is list:
                if len(left) == len(right):
                    for a, b in zip(left, right):
                        stack.append((a, b, body))
                    continue
            elif isinstance(left, ast.AST):
                if kind is ast.Constant and type(left.value) is str and type(right.value) is str:
                    if left.value != right.value or left.kind != right.kind:
                        if changed is untouched:
                            changed = body
                        elif changed is not body:
                            if structural:
                                return "structure changed"
                            changed = None
                    continue
                for field in left._fields:
                    a, b = getattr(left, field), getattr(right, field)
                    if a is b or type(a) is list and not a and not b:
                        continue
                    owner = body
                    if field == "body" and kind in functions:
                        # Compare this body's protected subtrees in order, after its ordinary
                        # nodes. Sibling insertions/deletions can shift them even at equal length.
                        owner = ([], [])
                        stack.append((*owner, None))
                    stack.append((a, b, owner))
                continue
            elif left == right:
                continue
        if body is None or changed is not untouched and changed is not body:
            return "structure changed"
        changed = body
        if not structural:
            # A warm path classification costs roughly 16 comparisons. Give nearby edits
            # that much room to prove full first, but never search excluded replacements.
            path_budget = 16
            structural = True
        if isinstance(left, (ast.AST, list)) or isinstance(right, (ast.AST, list)):
            if path_budget and not production():
                return "structure changed"
            path_budget = 0
            collect(left, body[0])
            collect(right, body[1])
    if path_budget and not production():
        return "structure changed"
    return "one function body" if structural else "string constants only"


@functools.lru_cache(maxsize=64)
def _risk(identity: RepoIdentity, start: str, candidate: str) -> tuple[str, str]:
    """How much review the actual change from `start` to `candidate` needs; both are immutable, so this is computed once.
    Only one modified Python file with unchanged mode can take the short route."""
    changes = _git(identity, "diff", "--raw", "--no-renames", "--no-abbrev", start, candidate).decode().splitlines()
    if not changes:
        return "pending", "no change yet"
    if len(changes) != 1:
        return "full", f"{len(changes)} changed paths"
    meta, path = changes[0].split("\t", 1)
    old_mode, new_mode, old_blob, new_blob, status = meta[1:].split()
    quoted = path.startswith('"')
    if status != "M" or old_mode != new_mode or not path.endswith('.py"' if quoted else '.py'):
        return "full", f"{path}: {status} {old_mode} -> {new_mode}"
    # Git C-quotes special names in --raw output. Use the literal name for path policy,
    # without changing the old status verdict on quoted paths outside the new class.
    name = os.fsdecode(codecs.escape_decode(path[1:-1].encode())[0]) if quoted else path
    sources = read_blobs(Path(identity.root), [old_blob, new_blob])
    try:
        reason = _ast_risk(ast.parse(sources[old_blob] or ""), ast.parse(sources[new_blob] or ""),
                           name if old_mode in ("100644", "100755") else "")
    except (SyntaxError, ValueError, RecursionError):  # the parser recurses per nesting level of an expression
        reason = "does not parse"
    if quoted and reason != "one function body":
        return "full", f"{path}: {status} {old_mode} -> {new_mode}"
    return ("low" if reason in ("one function body", "string constants only") else "full"), f"{path}: {reason}"


def diff_risk(identity: RepoIdentity, state: JsonObject, candidate: str) -> tuple[str, str]:
    return _risk(identity, state["passStartOid"], candidate)


def _low_route(identity: RepoIdentity, state: JsonObject, candidate: str) -> bool:
    """A pass approved on the low route whose current change still qualifies."""
    return (state.get("approval") or {}).get("route") == "low" and diff_risk(identity, state, candidate)[0] == "low"


def _looks(identity: RepoIdentity, state: JsonObject, candidate: str, folder: str | None) -> int:
    """One look suffices only when its latest record judged this low-risk code and folder clean and recorded nothing:
    no finding of any status, no repair, no question. Anything else keeps the second look."""
    final = state.get("final") or {}
    one = (final.get("look", 1) == 1 and final.get("verdict") == "commit-ready" and not state.get("findings")
           and _at(identity, final.get("clean"), candidate, folder) and _low_route(identity, state, candidate))
    return 1 if one else LOOKS


def fresh_look(state: JsonObject) -> int | None:
    """The look a final package starts in a new session: the first, or the next once the current one is done (no
    question open, and it judged clean, applied its repair, or had its last finding closed by the lead); else None."""
    final = state.get("final")
    if final is None:
        return 1
    done = not _asks(state) and ("clean" in final or "repair" in final or "settled" in state)
    return final.get("look", 1) + 1 if done and final.get("look", 1) < state.get("looks", LOOKS) else None


def next_action(identity: RepoIdentity, state: JsonObject, candidate: str, folder: str | None) -> str:
    approval = state.get("approval")
    if not approval and (risk := diff_risk(identity, state, candidate)[0]) != "full":
        if risk == "low":
            return "approve"  # low-risk change made directly keeps its route
        if folder is None or not folder_text(identity, "contract.md").strip():
            return "edit"
    low = bool(approval) and approval.get("route") == "low"
    if low and _low_route(identity, state, candidate):
        pass  # a low-risk change proceeds without a context packet
    elif state.get("repoContextForge") != "passed" or not state.get("repoContextForgeEvidence"):
        return "repo-context-forge"
    elif not approval or low:
        return "preflight"  # a low approval whose change turned full is replaced by the advisor's
    judged, gate = state.get("judged") or {}, state.get("gate") or {}
    if not (judged.get("green") and judged.get("tree") == candidate and judged.get("folder") == folder
            and gate.get("valid") and _same_code(identity, gate.get("tree"), candidate)):
        return "tdd"
    final = state.get("final")
    if final is None:
        return "final-review"
    asks = _asks(state)  # its open question keeps the pass from complete, on the code its applied repair left too
    if not asks and final.get("look", 1) == state.get("looks", LOOKS) and any(
            _at(identity, pair, candidate, folder) for pair in (final.get("clean"), final.get("repair"), state.get("settled"))):
        return "complete"
    # a question of the final advisor waits on an edit or a dispute: asking it again on what it judged changes nothing
    return "tdd" if asks and _at(identity, final.get("judged"), candidate, folder) else "final-review"


def begin(identity: RepoIdentity, slug: str, intent: str = "") -> JsonObject:
    return begin_or_resume(identity, slug, intent)[0]


def begin_or_resume(identity: RepoIdentity, slug: str, intent: str = "") -> tuple[JsonObject, bool]:
    """Return the live pass and whether this transaction started it."""
    normalized = safe_slug(slug)
    if normalized == "unnamed-workflow":
        raise ValueError("workflow requires a non-empty slug")
    now = utc_timestamp()
    head = _commit_oid(identity)
    if head is None:
        raise WorkflowError("workflow begin requires HEAD^{commit}")
    state = {"schemaVersion": 1, "repo": identity.as_dict(), "slug": normalized, "workflowId": uuid.uuid4().hex,
             "passStartOid": head, "intent": intent, "phase": "active", "repoContextForge": "pending",
             "createdAt": now, "updatedAt": now}
    with _ledger_mutation(identity, expected_candidate_tree=active_candidate_tree(identity)) as transaction:
        current = transaction.state or {}
        if current.get("slug") == normalized and current.get("phase") not in ENDED and instance_id(current):
            # The same task continues: its request, approval and folder stand; a restated request joins its later lines.
            if not intent.strip() or intent in (current.get("intent"), *current.get("userLines", ())):
                return _live(identity, current), False
            current["userLines"] = [*current.get("userLines", []), intent]
            return _live(identity, _commit(transaction, current, "user-instructions")), False
        previous = instance_id(current)
        transaction.append(state, "begin", activate=True)
    if previous:
        _discard_execution_tree(identity, previous)
    with replacing_ignored_directory(identity, Path(identity.root) / FOLDER):
        new_folder(identity, previous)  # an earlier folder is stored with the pass that wrote it
    return _live(identity, state), True


def _commit_oid(identity: RepoIdentity, ref: str = "HEAD") -> str | None:
    try:
        return _git(identity, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode("utf-8").strip()
    except RuntimeError:
        return None


def commit_evidence_phase(identity: RepoIdentity, slug: str, workflow_id: str | None, phase: str, evidence_doc: JsonObject,
                          *, status: str = "passed") -> tuple[JsonObject, str]:
    """Commit the context bootstrap's validated evidence and its step."""
    if phase != "repo-context-forge":
        raise ValueError(f"unsupported workflow phase: {phase}")
    with _ledger_mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        state["repoContextForge"] = status
        state["contextReferences"] = list(dict.fromkeys([*state.get("contextReferences", []),
            *((evidence_doc.get("advisorProjection") or {}).get("graph") or {}).get("references", [])]))
        write = evidence_write(state["workflowId"], phase, evidence_doc)
        state["repoContextForgeLatestEvidence"] = write.evidence_id
        if status == "passed":
            state["repoContextForgeEvidence"] = write.evidence_id
        return _commit(transaction, state, f"record-{phase}", evidence=[write]), write.evidence_id


def record_base_oid(identity: RepoIdentity, slug: str, workflow_id: str | None, oid: str) -> JsonObject:
    """Record the pass's base commit OID, immutable for the life of the pass.

    The Repo Context Forge packet owns base resolution; this recorder only
    stores its resolved commit so every later per-edit measurement reads one
    coherent base. The first recorded OID wins: a rerun that resolves the same
    commit is idempotent, and a differing rerun keeps the original — the
    caller reports that conflict, because a moving base would make successive
    per-edit growth measurements incoherent.
    """
    if not isinstance(oid, str) or _commit_oid(identity, oid) != oid:
        raise ValueError("base OID must be a canonical commit OID for this repository")
    with _ledger_mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        existing = state.get("baseOid")
        if isinstance(existing, str) and existing:
            return state
        state["baseOid"] = oid
        return _commit(transaction, state, "record-base-oid")


def record_pass_start_index(identity: RepoIdentity, slug: str, workflow_id: str | None, repo: str, tree: str) -> JsonObject:
    """Record the pass's first GitNexus index and the tree it holds; the first recorded wins, so
    every later intake's change check compares with the start of the pass."""
    with _ledger_mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, slug, workflow_id)
        if state.get("passStartIndex"):
            return state
        state["passStartIndex"] = [repo, tree]
        return _commit(transaction, state, "record-pass-start-index")


def evidence_document(identity: RepoIdentity, evidence_id: str | None) -> JsonObject | None:
    if not evidence_id:
        return None
    envelope = read_evidence(identity, evidence_id)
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


def context_command(identity: RepoIdentity, state: JsonObject) -> list[str]:
    """The context bootstrap bound to this pass: its first intake, or the revalidation of a recorded one."""
    return [sys.executable, str(SKILLS / "repo-context-forge/scripts/bootstrap.py"), "--repo", identity.root,
            "--workflow-slug", state["slug"], "--base", state.get("baseOid") or state["passStartOid"],
            *(["--revalidate"] if state.get("repoContextForgeEvidence") else ["--mode", "intent"])]


def refresh_context(identity: RepoIdentity) -> list[str]:
    """Re-record Repo Context Forge evidence for the active candidate, only when the recorded
    projection no longer describes it; the consumers that need a current snapshot call this."""
    state = _require_state(read_workflow(identity))
    document = evidence_document(identity, state.get("repoContextForgeEvidence"))
    if not _own_graph(document, state.get("slug"), state.get("workflowId")):
        return []  # missing, foreign or corrupt evidence is refused by its consumer, never refreshed over
    try:
        graph_projection(identity, document.get("advisorProjection"), active_candidate_tree(identity))
        return []
    except OSError:
        return []  # an uncapturable tree is reported by its consumer
    except ValueError:
        pass
    result = subprocess.run(context_command(identity, state), cwd=identity.root, capture_output=True, text=True, check=False)
    if result.returncode:
        raise WorkflowError("Repo Context Forge refresh failed: " + (result.stderr or result.stdout).strip()[-600:])
    current = read_active(identity)
    return [line for line in current.get("contextReferences", []) if line not in state.get("contextReferences", [])]


def _require_open(state: JsonObject) -> None:
    phase = state.get("phase")
    if phase in ENDED:
        raise WorkflowError(f"workflow is terminal ({phase}); begin a new pass")


def _require_instance(state: JsonObject, slug: str | None, workflow_id: str | None) -> None:
    if slug is not None and state.get("slug") != safe_slug(str(slug)):
        raise WorkflowError(SLUG_MISMATCH)
    if workflow_id is not None and instance_id(state) != workflow_id:
        raise WorkflowError(INSTANCE_MISMATCH)


def _bound_instance_state(state: JsonObject | None, slug: str | None, workflow_id: str | None) -> JsonObject:
    """The active open workflow, checked against any explicit slug and instance id."""
    value = _require_state(state)
    _require_open(value)
    if instance_id(value) is None:
        raise WorkflowError(NO_INSTANCE_ID)
    _require_instance(value, slug, workflow_id)
    return value


def bound_state(identity: RepoIdentity, slug: str | None = None, workflow_id: str | None = None) -> JsonObject:
    return _bound_instance_state(read_workflow(identity), slug, workflow_id)


@contextlib.contextmanager
def _change(identity: RepoIdentity, kind: str, *, tree: str | None = None):
    """One committed change to the active pass and the evidence it adds; with `tree`, only while the checkout still is that tree."""
    with _ledger_mutation(identity, expected_candidate_tree=tree) as transaction:
        state, writes = _bound_instance_state(transaction.state, None, None), []
        yield state, writes
        _commit(transaction, state, kind, evidence=writes)


def instance_id(state: JsonObject) -> str | None:
    value = state.get("workflowId")
    return value if isinstance(value, str) and value else None


def abandon(identity: RepoIdentity, answer: str | None, workflow_id: str | None = None) -> JsonObject:
    """End the active pass on the user's agreement: `answer`, the user's own reply when the workflow tool's host asked
    them about pass `workflow_id`, must be accept. The pass keeps its evidence and its folder, stored with it, never
    reads complete, and a new pass can begin after it."""
    missing = {None: "only the workflow tool asks the user", "unavailable": "this host cannot ask the user",
               "decline": "the user declined (a host whose approval policy is never declines for them)", "cancel": "the user did not answer"}
    with _ledger_mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, None, workflow_id)
        if answer != "accept":
            raise WorkflowError(f"abandon needs the user's agreement: {missing.get(answer, 'the user did not answer')}; the pass is unchanged")
        state.update(phase="abandoned", abandoned={"agreement": "the user accepted, asked by the host", "at": utc_timestamp()})
        state = _commit(transaction, state, "abandon")
    store_folder(identity, state["workflowId"])
    return state


def _discard_execution_tree(identity: RepoIdentity, workflow_id: str) -> None:
    cache = repo_state_dir(identity) / "execution-trees" / workflow_id
    if cache.exists():
        with _flock(cache.with_suffix(".lock")):
            if cache.exists():
                remove_execution_tree(cache)


def original_tree(identity: RepoIdentity, state: JsonObject) -> str:
    return _git(identity, "rev-parse", f"{state['passStartOid']}^{{tree}}").decode().strip()


def add_user_lines(identity: RepoIdentity, lines: list[str], ids: list[str] | None = None) -> None:
    """The user's instructions given after begin, verbatim: every later consult and review reads them with the request.
    With `ids`, each source event is kept once, so a replayed transcript adds nothing; equal texts with their own ids
    are both kept."""
    if ids is not None and len(ids) != len(lines):
        raise ValueError("one id per user line")
    with _change(identity, "user-instructions") as (state, _):
        if ids is not None:
            seen = set(state.get("userLineIds", ()))
            kept = [(key, line) for key, line in zip(ids, lines) if key not in seen and not seen.add(key)]
            state["userLineIds"] = [*state.get("userLineIds", []), *(key for key, _ in kept)]
            lines = [line for _, line in kept]
        state["userLines"] = [*state.get("userLines", []), *lines]


def judgment_lines(document: JsonObject, *, approval: bool = False) -> list[str]:
    """What a judgment holds against its folder, one line each, as its author is told it."""
    rows = [row for row in document["rows"] if row["verdict"] != "pass" and not (approval and row["version"] == "candidate")]
    return [*document["errors"], *(f"{row['kind'] or 'probe'}: {row['command']}: {row['why']}" + (f" ({last})" if (last := _last(row).get("last")) else "") for row in rows)]


def _last_line(arm: JsonObject) -> JsonObject:
    last = next((line.strip() for line in reversed(arm["output"].splitlines()) if line.strip()), "")
    return {"last": last[:240]} if last else {}


def _last(row: JsonObject) -> JsonObject:
    """The run a verdict comes from, as a reply shows it: its exit, its last output line, where its whole output is."""
    arms = row.get("arms")
    if not arms:
        return {}
    arm = arms[row.get("version") == "candidate"]
    return {"exit": arm["exitCode"], **_last_line(arm), **({"log": arm["log"]} if arm.get("log") else {})}


def _hold(state: JsonObject, document: JsonObject) -> EvidenceWrite:
    """Make a judgment the pass's last: what replies and the next action read of it. When it closes the final
    advisor's last probe finding with no repair of its applied and the folder as it judged it, this code and folder
    are pinned: the pass is complete on exactly them."""
    final, before, errors = state.get("final") or {}, open_findings(state), document["errors"]
    write = evidence_write(state["workflowId"], "judge", document)
    rows = document["rows"]
    failing = [row for row in rows if row["verdict"] != "pass"]
    # The lead's next step depends on a failing floor even beyond the first twelve failures.
    shown = failing[:12]
    if len(failing) > len(shown) and not any(row["kind"] == "floor" for row in shown):
        if floor := next((row for row in failing if row["kind"] == "floor"), None):
            shown.append(floor)
    cost_line = (document.get("cost") or {}).get("line")
    previous = state.get("judged") or {}
    last_runs = previous.get("lastRuns", previous.get("evidence"))
    state["judged"] = {"tree": document["tree"], "folder": document["folder"], "green": document["green"], "evidence": write.evidence_id,
                       "probes": "not judged" if errors else f"{len(rows) - len(failing)} of {len(rows)} pass", **({"cost": cost_line} if cost_line else {}),
                       "open": previous.get("open", []) if errors else [row["command"] for row in failing],
                       **({"lastRuns": last_runs} if errors and last_runs else {}),
                       **({"errors": errors} if errors else {}),
                       "failing": [{"probe": f"{row['kind'] or 'probe'}: {row['command']}", "version": row["version"], "why": row["why"], **_last(row)}
                                   for row in shown]}
    if (before and not open_findings(state) and document["green"] and "repair" not in final
            and document["folder"] == (final.get("judged") or {}).get("folder")):
        state["settled"] = {"tree": document["tree"], "folder": document["folder"]}
    return write


def _judge(identity: RepoIdentity, state: JsonObject, tree: str, previous=None, **options) -> JsonObject:
    options.setdefault("floor_folder", _approved_cases(identity, state))
    if previous is None:
        judged = state.get("judged") or {}
        # A folder error executes nothing. Keep the last runs available to the judge, not in the error reply.
        previous = (evidence_document(identity, judged.get("lastRuns", judged.get("evidence"))) or {}).get("rows", [])
    return judge(identity, original_tree(identity, state), tree, previous,
                 cache=repo_state_dir(identity) / "execution-trees" / state["workflowId"], **options)


def _approved_cases(identity: RepoIdentity, state: JsonObject) -> CaseOwners:
    if not (approval := state.get("approval")):
        return {}
    owners = case_owners(identity, state.get("floorFolder") or approval.get("folder"))
    for kind, command, folder in state.get("replacedCases", ()):
        owners[kind, command] = folder
    return owners


def _review_folder(state: JsonObject) -> str | None:
    final = state.get("final") or {}
    if final.get("repairError"):
        return state["handed"]["folder"]  # the replacement never reached the checkout
    # Starting Look 2 resets final. Its handoff already reflects the preceding restoration.
    accepted = final.get("judged") or (state.get("handed") if final.get("look", 1) > 1 else None)
    return accepted and accepted["folder"]


def _retired_cases(identity: RepoIdentity, state: JsonObject, owners: CaseOwners, accepted: str | None) -> set[str]:
    statuses = {item["probe"]: item["status"] for item in state.get("findings", ()) if "probe" in item}
    retired = {cmd for cmd, status in statuses.items() if status == "withdrawn"}
    if accepted and owners:
        retired.update(cmd for _, cmd in owners.keys() - case_owners(identity, accepted).keys())
    return retired


@comparison_scope()
def restore_active_floor(identity: RepoIdentity, state: JsonObject) -> None:
    if state.get("floorFolder") and not state.get("replacedCases") and state["floorFolder"] == folder_tree(identity):
        return
    accepted = _review_folder(state)
    owners = _approved_cases(identity, state)
    restore_floor(identity, owners, withdrawn=_retired_cases(identity, state, owners, accepted), reviewed=accepted)


@comparison_scope()
def advance(identity: RepoIdentity, *, state: JsonObject | None = None) -> JsonObject:
    """The lead's run: judge the folder on the candidate and hold the result. A judgment already green on this code
    and folder stands; any other is made again, taking each run it can from the last. The CLI supplies the state
    it just bound for this checkout in the same comparison scope."""
    if state is None:
        state = bound_state(identity)
    restore_active_floor(identity, state)
    candidate, judged = active_candidate_tree(identity), state.get("judged") or {}
    if not state.get("approval") or judged.get("green") and judged.get("tree") == candidate and judged.get("folder") == folder_tree(identity):
        return state
    document = _judge(identity, state, candidate)
    with _change(identity, "judge", tree=candidate) as (state, writes):
        writes.append(_hold(state, document))
    return _live(identity, state)


def commit_gate(identity: RepoIdentity, run: JsonObject, *, tree: str, report: JsonObject | None = None) -> tuple[JsonObject, JsonObject]:
    """Hold one finished quality-gate run for the candidate tree it started on. A valid run whose reviewable tree
    differs at commit is kept invalid, naming the drift: its result describes another tree."""
    run = dict(run)
    with _ledger_mutation(identity) as transaction:
        state = _bound_instance_state(transaction.state, None, None)
        kept = [evidence_write(state["workflowId"], "quality-gate-report", {"report": [report]})] if report is not None else []
        if kept:
            run["reportEvidenceId"] = kept[0].evidence_id
        if run.get("valid") is True and (drift := drifted_since(identity, tree)):
            run.update(valid=False, bindingError="reviewable tree changed during the quality-gate run: changed=" + ", ".join(drift))
        write = evidence_write(state["workflowId"], "quality-gate", {"tree": tree, "run": run})
        state["gate"] = {"tree": tree, "valid": run["valid"] is True, "evidence": write.evidence_id}
        return _live(identity, _commit(transaction, state, "quality-gate", evidence=[*kept, write])), run


def _runnable_unchanged(identity: RepoIdentity, approved_folder: str | None, current_folder: str | None) -> bool:
    """Whether `manifest` and every non-contract file of `approved_folder` stand byte-identical in `current_folder`."""
    if not approved_folder or not current_folder:
        return False
    if approved_folder == current_folder:
        return True
    approved = _tree_entries(identity, approved_folder)
    current = _tree_entries(identity, current_folder)
    return "manifest" in approved and all(current.get(name) == value for name, value in approved.items() if name != "contract.md")


def design_path(identity: RepoIdentity, workflow_id: str) -> Path:
    """Where a pass's governing design is kept, outside the checkout."""
    return repo_state_dir(identity) / "designs" / f"{workflow_id}.md"


def standing_dispute(identity: RepoIdentity, state: JsonObject, *, final: bool = False) -> str | None:
    """The recorded answer when the last dispute to this judge already ruled on this exact code, folder and verdict,
    under the user's instructions as they stand. No ruling answers the final advisor's open question: the lead's
    dispute is its answer. None answers a governing design the pass has not bound: the preflight consult carries it."""
    disputes = state.get("disputes")
    if not disputes:
        return None
    last = disputes[-1]
    target = "final" if final else "preflight"
    if last.get("to") != target or not isinstance(last.get("answer"), str) or last.get("lines", 0) != len(state.get("userLines", ())):
        return None
    if final and (last.get("recorded") != (state.get("final") or {}).get("recorded", 0) or _asks(state)):
        return None
    if last.get("tree") != active_candidate_tree(identity) or last.get("folder") != folder_tree(identity):
        return None
    if not final and (design := design_path(identity, state["workflowId"])).is_file() and hashlib.sha256(design.read_bytes()).hexdigest() != (
            evidence_document(identity, state.get("governedDesignEvidence")) or {}).get("sha256"):
        return None
    return last["answer"]


def _disputed(state: JsonObject, **ruling: object) -> None:
    """Keep a judge's answer to a dispute, with how many later instructions of the user it was given under."""
    state.setdefault("disputes", []).append({**ruling, "at": utc_timestamp(), "lines": len(state.get("userLines", ()))})


def record_approval(identity: RepoIdentity, answer: str, *, design: JsonObject | None = None, dispute: str | None = None,
                    route: str | None = None) -> JsonObject:
    """The preflight advisor's answer: the folder it leaves decides, never its words. On a dispute, when `manifest`
    and every approved non-contract file are unchanged, the ruling stands and keeps the last judgment. Otherwise the
    folder is judged on the original: one whose manifest lists a probe, each in order there, is approved and
    replaces the approved floor. Either way the governing design the consult carried is bound. `route` marks an
    approval given without the advisor (approve_low_risk)."""
    state = bound_state(identity)
    folder = folder_tree(identity) if dispute is not None else None
    stands = dispute is not None and _runnable_unchanged(identity, state.get("floorFolder") or (state.get("approval") or {}).get("folder"), folder)
    if not stands:
        document = _judge(identity, {**state, "approval": None}, original_tree(identity, state))
        if not (document["rows"] and document["approvable"]):
            reasons = judgment_lines(document, approval=True) or ([] if document["rows"] else ["its manifest lists no probe"])
            raise ValueError("the folder is not in order on the original: " + "; ".join(reasons))
        folder = document["folder"]
    candidate = active_candidate_tree(identity) if dispute is not None else None
    with _change(identity, "advisor-dispute" if stands else "approval") as (state, writes):
        if not stands:
            writes.append(_hold(state, document))
            state["approval"] = {"folder": folder, "evidence": writes[0].evidence_id, "findings": answer.strip()[:6000],
                                 **({"route": route} if route else {})}
            state["floorFolder"] = folder
            state.pop("replacedCases", None)
            state["advisorPreflight"] = {"status": "approved"}
        if dispute is not None:
            _disputed(state, text=dispute, to="preflight", answer=answer.strip()[:2000], tree=candidate, folder=folder, **({"stands": True} if stands else {}))
        if design is not None and (state.get("governedDesignEvidence") is None or evidence_document(identity, state["governedDesignEvidence"]) != design):
            writes.append(evidence_write(state["workflowId"], "governed-design", validate_design_declaration(design)))
            state["governedDesignEvidence"] = writes[-1].evidence_id  # a deepened design is recorded append-only in the same pass
    return _live(identity, state)


def approve_low_risk(identity: RepoIdentity) -> JsonObject:
    """Approve a low-risk change's folder without the preflight advisor: the lead's probes are judged on the original
    exactly as the advisor's are. It holds while the change stays low risk; any other change goes through context and
    preflight, whose approval replaces it."""
    state = bound_state(identity)
    risk, why = diff_risk(identity, state, active_candidate_tree(identity))
    if state.get("approval") or risk != "low":
        raise WorkflowError(f"only an unapproved low-risk change is approved without the preflight advisor ({why})")
    return record_approval(identity, "", route="low",
                           design={"schemaVersion": 1, "status": "absent", "reason": f"low-risk change: {why}"})


def record_note(identity: RepoIdentity, kind: str, **fields: object) -> JsonObject:
    """A consult's outcome that approves and judges nothing: a preflight advisor that was `unavailable`, with the
    measured reason, or an advisor whose answer was `returned` twice, with what was wrong; or a `dispute` the final
    advisor answered."""
    extra = {"tree": active_candidate_tree(identity), "folder": folder_tree(identity)} if kind == "dispute" else {}
    with _change(identity, "advisor-" + kind) as (state, _):
        if kind == "dispute":
            if fields.get("to") == "final":
                extra["recorded"] = (state.get("final") or {}).get("recorded", 0)
            _disputed(state, **fields, **extra)
        elif kind == "returned" and fields.get("to") == "final":
            state["final"] = {**(state.get("final") or {}), "returned": fields["returned"]}
        else:
            state["advisorPreflight"] = {"status": kind, **fields}
    return _live(identity, state)


# What a preflight advisor and the final advisor's looks are given, in prompt order: (name, description).
CHANNELS = (
    ("intent", "original request, then the user's instructions after begin: the completeness oracle this pass answers to"),
    ("advisor-projection", "advisor projection (schemaVersion 1)"),
    ("contract", f"{FOLDER}/contract.md as it stands"),
    ("probes", "each probe's verdict and both versions' per-command observations (cost, unit, CPU seconds, elapsed seconds, native output and log under logDir); "
               "failing probes also include outcome, exitCode, result, error and output tail; then the cost line"),
    ("findings", "finding ledger: every recorded claim with its probe or question, its status (a withdrawal with its reason), and whether it is open"),
    ("diff", "the pass's diff of the code (passStartOid^{tree} -> candidate; a deleted file is its header and line count), then of "
             f"{FOLDER}/ since approval"),
)


def _arm_observation(arm: JsonObject, passed: bool, *, observe: bool = False) -> JsonObject:
    """Existing per-command observation from one executed arm, shared across lead, looks and disputes without re-running."""
    keys = ("cost", "costUnit", "cpuSeconds", "seconds", "peakBytes", "writes", "writeBytes", "blockWriteBytes",
            "filesWritten", "rewrittenBytes", "storedBytes", "rowsRead", "rowsRewritten", "setup", "deferred",
            "digest", "log", *(("exitCode",) if observe else ()))
    view = {key: arm[key] for key in keys if arm.get(key) is not None}
    native = arm["observation"] if "observation" in arm else native_output((arm.get("output") or "").encode("utf-8"))
    if native or observe:
        view["observation"] = native
    if not passed:
        view.update({key: arm[key] for key in ("outcome", "exitCode", "result", "error") if arm.get(key) is not None})
        view.update({"output": arm["output"][-800:]} if arm["outcome"] != "passed" else _last_line(arm))
    return view


def _probe_views(rows: list[JsonObject]) -> list[JsonObject]:
    return [{"probe": f"{row['kind']}: {row['command']}",
             **{key: row[key] for key in ("verdict", "version", "why", "originalGrowth", "candidateGrowth") if key in row},
             **({"active": sample["size"][0], "unused": sample["size"][1]} if sample.get("size") else {}),
             **{side: _arm_observation(arm, row["verdict"] == "pass", observe=row.get("kind") == "observe")
                for side, arm in zip(("original", "candidate"), sample.get("arms", ()))}}
            for row in rows for sample in row.get("samples", (row,))]


def _factor_log_dir(views: list[JsonObject]) -> tuple[list[JsonObject], str | None]:
    arms = [arm for row in views for side in ("original", "candidate")
            if isinstance(arm := row.get(side), dict) and isinstance(arm.get("log"), str) and arm["log"]]
    if len(arms) < 2:
        return views, None
    try:
        common = os.path.commonpath([os.path.dirname(arm["log"]) for arm in arms])
    except ValueError:
        return views, None
    prefix = common if common.endswith("/") else common + "/"
    if len(prefix) <= 1 or len(prefix) * (len(arms) - 1) <= 12 or not all(arm["log"].startswith(prefix) for arm in arms):
        return views, None
    cut = len(prefix)
    return [{**row, **{side: {**row[side], "log": row[side]["log"][cut:]}
                       for side in ("original", "candidate")
                       if isinstance(row.get(side), dict) and isinstance(row[side].get("log"), str) and row[side]["log"]}}
            for row in views], prefix


def _pass_diff(identity: RepoIdentity, base_tree: str, candidate_tree: str) -> bytes:
    """The base_tree -> candidate_tree diff with every deleted file reduced to its header and line count."""
    deleted = [record.split(b"\t", 2) for record in _git(
        identity, "diff", "--numstat", "--diff-filter=D", base_tree, candidate_tree).splitlines()]
    diff = _git(identity, "diff", "--no-ext-diff", "--binary", "--diff-filter=d", base_tree, candidate_tree)
    return diff + b"".join(b"diff --git a/%s b/%s\ndeleted file: %s\n" % (
        path, path, b"binary" if removed == b"-" else removed + b" lines") for _, removed, path in deleted)


def _folder_diff(identity: RepoIdentity, before: str | None, after: str | None, *options: str) -> bytes:
    return _git(identity, "diff", "--no-ext-diff", *options, f"--src-prefix=a/{FOLDER}/", f"--dst-prefix=b/{FOLDER}/", before, after) if before and after else b""


def package(identity: RepoIdentity, role: str, directory: str, *, dispute: str | None = None) -> JsonObject:
    """What one consult reads, written as files under `directory`, and whether the pass has reached it. A look's
    package covers the code and folder as they stand, which the pass remembers as handed out. A look's first package,
    which starts it in a new session, holds the contract and the diff since approval; a return to the same look
    holds the diff since what it last judged, its own repair applied."""
    state = _require_state(read_workflow(identity))
    candidate, folder, action, final = active_candidate_tree(identity), folder_tree(identity), state.get("nextAction"), role == "final"
    look = fresh_look(state) if final and (dispute is None or state.get("final") is None) else None
    last = (state.get("final") or {}).get("judged") if final and look is None else None
    missing = []
    if state.get("phase") in ENDED or instance_id(state) is None:
        missing.append("an open workflow pass")
    elif not final:
        if dispute is None and action != "preflight" or dispute is not None and (not state.get("approval") or state.get("final")):
            missing.append("the preflight step" if dispute is None else "an approved contract whose final review has not started")
        if not folder_text(identity, "contract.md").strip():
            missing.append(f"{FOLDER}/contract.md: write the required outcomes, what stays and the constraints, then call again")
    elif action != "final-review" and not (dispute is not None and state.get("final")):
        judged = state.get("judged") or {}
        missing.append(f"a green pass at final review (nextAction {action}"
                       + ("; " + "; ".join(str(row["probe"]) for row in judged.get("failing", ())) if action == "tdd" and judged.get("failing") else "") + ")")
    evidence_id = state.get("repoContextForgeEvidence")
    graph, projection = evidence_document(identity, evidence_id), None
    if final and evidence_id is None and _low_route(identity, state, candidate):
        pass  # a low-risk change is reviewed without a context packet: none was built for it
    elif not _own_graph(graph, state.get("slug"), state.get("workflowId")):
        missing.append("advisor projection evidence of this pass")
    elif final or dispute is None:
        try:
            projection = graph_projection(identity, graph.get("advisorProjection"), candidate)
        except ValueError as exc:
            missing.append(str(exc))
    result = {"phase": role, "ready": not missing, "missing": missing, "slug": state.get("slug"), "workflowId": state.get("workflowId"),
              "nextAction": action, "passStartOid": state.get("passStartOid"), "activeCandidateTree": candidate,
              "scratchPath": scratch_path(identity, state), "recorded": (state.get("final") or {}).get("recorded", 0), "return": bool(last),
              "returned": ((state.get("final") or {}) if final else (state.get("advisorPreflight") or {})).get("returned"),
              "look": look or (state.get("final") or {}).get("look", 1)}
    if missing:
        return result
    if final:  # the pass remembers what it handed out, so its author copies no id; a first package starts its look
        with _change(identity, "final-package", tree=candidate) as (state, _):
            state["handed"] = {"tree": candidate, "folder": folder}
            if look is not None:
                state["final"] = {"look": look, "recorded": result["recorded"]}
                state.pop("settled", None)
    approved = state.get("approval", {}).get("folder")
    request = (state.get("intent") or "") + ("\n\nThe user's instructions after begin, verbatim:\n" + "\n".join(state["userLines"]) if state.get("userLines") else "")
    # the contract is read once: a return and a dispute read its changes in the folder's diff
    values = {"intent": request or None, "advisor-projection": projection,
              "contract": None if last or dispute is not None else folder_text(identity, "contract.md") or None}
    probes = []
    if final or dispute is not None:
        rows = (evidence_document(identity, (state.get("judged") or {}).get("evidence")) or {}).get("rows", ())
        probes, log_dir = _factor_log_dir(_probe_views(rows))
        if probes:
            values["probes"] = {**({"logDir": log_dir} if log_dir else {}), "probes": probes, "cost": (state.get("judged") or {}).get("cost")}
    if final:
        original, opened = original_tree(identity, state), open_findings(state)
        if last:
            diff = (_git(identity, "diff", "--numstat", original, candidate) + _folder_diff(identity, approved, folder, "--numstat")
                    + (_pass_diff(identity, last["tree"], candidate) + _folder_diff(identity, last["folder"], folder) or b"no change since what you last judged\n"))
        else:
            diff = _pass_diff(identity, original, candidate) + _folder_diff(identity, approved, folder)
        values.update(diff=diff,
                      findings=[{key: entry[key] for key in ("id", "status", "claim", "probe", "decision", "withdrawnReason") if key in entry}
                                | {"open": entry in opened} for entry in state.get("findings", ())])
    elif dispute is not None:
        values["diff"] = _folder_diff(identity, approved, folder)
        if not probes and (judged := state.get("judged") or {}).get("failing"):
            values["probes"] = {"probes": judged["failing"], "cost": judged.get("cost")}
    result["channels"] = []
    Path(directory).mkdir(parents=True, exist_ok=True)
    for position, (name, description) in enumerate(CHANNELS):
        content = values.get(name)
        if not content:
            continue
        data = content if isinstance(content, bytes) else (
            content if isinstance(content, str) else json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)).encode("utf-8")
        if name == "diff" and last:
            description = (f"the whole pass's changed files (numstat), then the diff of the code and of {FOLDER}/ since what you last judged, "
                           f"your repair applied; full diff: git diff {state['passStartOid']} {candidate}")
        elif name == "diff" and not final:
            description = f"the diff of {FOLDER}/ since your approval"
        path = os.path.join(directory, f"{position}-{name}")
        with open(path, "wb") as handle:
            handle.write(data)
        result["channels"].append({"name": name, "bytes": len(data), "contentPath": path, "description": description})
    return result


@comparison_scope()
def record_verdict(identity: RepoIdentity, word: str, document: JsonObject) -> JsonObject:
    """The final advisor's one recording call: every claim with its probe's command or its decision question, a
    withdrawal of its earlier finding, kept with its claim as the reason, and one repair. The folder is
    judged as it stands by the judge every probe has. An unlisted check takes its kind from its result on
    the original; one that fails on the reviewed tree is a finding, one that passes is coverage. A repair makes
    every probe pass on the reviewed tree plus its diff, and is then applied to the checkout: the advisor gives one
    with a failing probe, or asks its decision question. A rejected call records nothing."""
    if word not in VERDICTS:
        raise ValueError("verdict must be commit-ready, fix-before-commit or context-mismatch")
    state = bound_state(identity)
    candidate, handed = active_candidate_tree(identity), state.get("handed")
    if not handed or handed.get("tree") != candidate:
        raise WorkflowError("the checkout is not the tree of your review package: the lead's next call gives you the current one")
    recorded = (state.get("final") or {}).get("recorded", 0) + 1
    if word == "context-mismatch":  # it judged nothing: the pass returns to the final review
        with _change(identity, "record-final", tree=candidate) as (state, _):
            state["final"] = {**state["final"], "verdict": word, "recorded": recorded}
        return {"state": _live(identity, state), "recorded": word}
    mine = [entry for entry in state.get("findings", ()) if entry["status"] == "live"]
    withdrawn = {item["withdraws"]: item["claim"] for item in document["findings"] if "withdraws" in item}
    errors = [f"withdraws {name}: no open finding of yours has that id" for name in sorted(withdrawn.keys() - {entry["id"] for entry in mine})]
    repair = None
    if "repair" in document:
        path = Path(document["repair"]).resolve()
        if path.is_file() and not path.is_relative_to(identity.root):
            repair = path.read_bytes().rstrip(b"\n") + b"\n"
        else:
            errors.append(f"the repair is no diff file outside the checkout: {document['repair']}")
    if errors:
        raise ValueError("; ".join(errors))
    gone = {entry["probe"] for entry in mine if entry["id"] in withdrawn and "probe" in entry}
    manifest, saved = Path(identity.root) / FOLDER / "manifest", folder_text(identity, "manifest")
    lines = [line for line in saved.splitlines() if not ((found := _MANIFEST.fullmatch(line.strip())) and found[2].strip() in gone)]
    listed = {(found[1], found[2].strip()) for line in lines if (found := _MANIFEST.fullmatch(line.strip()))}
    present = {probe_slot(*entry) for entry in listed}
    references = {}
    for index, item in enumerate(document["findings"]):
        if found := _MANIFEST.fullmatch(item.get("probe", "")):
            item["probe"] = found[2].strip()
            references[index] = probe_slot(found[1], item["probe"])
        elif "probe" in item:
            command = item["probe"]
            references[index] = next(((kind, command) for kind in (None, "floor", "observe") if (kind, command) in present), (None, command))
    probes = dict.fromkeys(references.values())
    missing = set()
    if owners := _approved_cases(identity, state):
        approved = owners.keys()
        retired = _retired_cases(identity, state, owners, _review_folder(state))
        missing = {(kind, cmd) for kind, cmd in approved - listed if cmd not in retired}
        if missing:
            removal = "approved case removal requires a verified repair and replacement: " + "; ".join(sorted(cmd for _, cmd in missing))
            if repair is None or {cmd for _, cmd in missing} & ({cmd for _, cmd in listed} | {cmd for _, cmd in probes}):
                raise ValueError(removal)
    try:
        if gone:  # a rejected withdrawal puts the manifest back
            manifest.write_text("".join(line + "\n" for line in lines))
        extra = [slot for slot in probes if slot not in present]
        reviewed = after = _judge(identity, state, candidate, extra=extra)
        if missing:
            # Unlisted checks get their kind from the original run, never a label in the finding.
            added = {(r["kind"], r["command"]) for r in reviewed["rows"]} - approved - case_owners(identity, handed["folder"]).keys()
            needed = {kind for kind, _ in missing}
            if not added or not needed <= {kind for kind, _ in added}:
                raise ValueError(removal)
        rows = {probe_slot(row["kind"], row["command"]): row for row in reviewed["rows"]}
        check_rows = reviewed["rows"] if word == "commit-ready" or repair is not None else [
            rows[slot] for slot in probes if slot in rows]
        errors += [*reviewed["errors"], *(f"{row['command']}: {row['why']}" for row in check_rows
                                          if row["verdict"] == "incomplete" or row["verdict"] == "fail" and row["version"] == "original")]
        failing = [row for row in reviewed["rows"] if row["verdict"] != "pass"]
        if repair is not None and not errors:
            if not failing:
                errors.append("a repair comes with a probe that fails on the reviewed tree and passes with it")
            try:
                after = _judge(identity, state, _indexed(identity, candidate, (("apply", "--cached", "-"), repair)), reviewed["rows"], extra=extra)
                errors += [] if after["green"] else [f"with the repair: {line}" for line in judgment_lines(after)]
            except RuntimeError as exc:
                errors.append(f"the repair does not apply to the reviewed tree: {exc}")
        asks = [item for item in document["findings"] if "decision" in item]
        if word == "commit-ready" and (asks or failing and repair is None):
            errors.append(f"{word} leaves nothing open, but {len(failing) if repair is None else 0} probe(s) fail on the reviewed tree and {len(asks)} "
                          "question(s) are asked: give the repair, or record fix-before-commit")
        if word == "fix-before-commit" and not (failing or asks):
            errors.append(f"{word} names what is unmet: a probe that fails on the reviewed tree or a decision question")
        if word == "fix-before-commit" and failing and repair is None:  # a question never waives a failing probe's repair
            errors.append(f"{len(failing)} probe(s) fail on the reviewed tree with no repair: give one cumulative diff that makes every probe pass; "
                          "a decision question is for a blocker no recorded probe shows, and does not stand in for this repair")
        if errors:
            raise ValueError("; ".join(dict.fromkeys(errors)))
        new = [f"{rows[slot]['kind']}: {slot[1]}" for slot in extra]
        if new:
            manifest.write_text("".join(line + "\n" for line in [*lines, *new]))
        applied = None
        if repair is not None:
            try:
                if not _candidate_matches(identity, candidate):
                    raise RuntimeError("the checkout no longer is the reviewed tree")
                _git(identity, "apply", "-", stdin=repair)
                _EXECUTION.get()["candidates"].pop(identity.root, None)
                applied = "applied to the checkout"
            except RuntimeError as exc:
                applied = f"not applied: {exc}"
        tree = active_candidate_tree(identity)
        repaired = applied == "applied to the checkout"
        # A withdrawal of an approved command depends on its replacement reaching the checkout.
        protected = {cmd for _, cmd in missing} if not repaired else set()
        left = {**(after if repaired else reviewed), "folder": folder_tree(identity)}  # what this call leaves was judged above
        pair = {"tree": tree, "folder": left["folder"]}
        with _change(identity, "record-final", tree=tree) as (state, writes):
            findings = state.setdefault("findings", [])
            for entry in findings:  # a later record replaces the advisor's earlier questions
                if entry.get("probe") in protected:
                    continue
                if entry["status"] == "live" and ("decision" in entry or entry["id"] in withdrawn):
                    entry.update({"status": "withdrawn", "withdrawnReason": withdrawn[entry["id"]]} if entry["id"] in withdrawn else {"status": "replaced"})
            number = len(findings)
            for index, item in enumerate(document["findings"]):
                if "withdraws" not in item:
                    number += 1
                    found = "decision" in item or index in references and rows[references[index]]["verdict"] != "pass"
                    findings.append({"id": f"F{number}", **item, "status": "live" if found else "note"})
            writes += [_hold(state, left), evidence_write(state["workflowId"], "findings-final", {
                "verdict": word, "findings": document["findings"], "reviewed": handed, "left": pair,
                **({"repair": repair.decode("utf-8", "replace"), "applied": applied} if repair is not None else {})})]
            repair_err = {"repairError": applied} if applied and not repaired else {}
            state["final"] = {"look": state["final"].get("look", 1), "recorded": recorded, "verdict": word, "judged": pair, **repair_err,
                              **({"repair": pair} if repaired else {"clean": pair} if word == "commit-ready" and repair is None else {})}
            if missing and repaired:  # pin only the verified replacement without disturbing untouched approved siblings
                state.setdefault("replacedCases", []).extend(
                    [row["kind"], row["command"], left["folder"]] for row in reviewed["rows"]
                    if (row["kind"], row["command"]) in added)
            state.pop("settled", None)
        saved = None
    finally:
        if saved is not None and manifest.is_file() and folder_text(identity, "manifest") != saved:
            manifest.write_text(saved)
    return {"state": _live(identity, state), "recorded": word, **({"repair": applied} if applied else {}),
            "coverage": list(dict.fromkeys(slot[1] for slot in probes if rows[slot]["verdict"] == "pass"))}


def _sentence(identity: RepoIdentity, state: JsonObject, *, current: bool) -> str:
    """The lead's next step in one sentence. It never names a call that would change nothing."""
    action, judged = state.get("nextAction"), state.get("judged") or {}
    again = "call the workflow tool with args []"
    if state.get("phase") in ENDED:
        return "This pass was abandoned: begin --slug NAME starts another."
    if action == "edit":
        return (f"Write {FOLDER}/contract.md (outcomes, preserved behavior, constraints) without profiling or editing production code, then {again}: "
                f"context and preflight run on this clean original before you implement. For a low-risk string-only edit, make the edit directly and {again}.")
    if action == "approve":
        return (f"This change is low risk ({diff_risk(identity, state, active_candidate_tree(identity))[1]}). Write its probes in "
                f"{FOLDER}/ (manifest and probe files), then {again} to approve them on the original.")
    if action == "repo-context-forge":
        return f"To build the context packet, {again}."
    if action == "preflight":
        outage = state.get("advisorPreflight", {})
        if not folder_text(identity, "contract.md").strip():
            return f"Write {FOLDER}/contract.md (the required outcomes, what must stay, the constraints and their sources), then {again}."
        return {"unavailable": f"The preflight advisor was unavailable ({outage.get('reason')}). ",
                "returned": "The preflight advisor left the folder out of order on the original. "}.get(outage.get("status"), "") + \
            f"For the preflight advisor to write the probes and approve, {again}."
    if action == "tdd":
        if questions := _asks(state):
            return (f"{questions[0]['id']} asks: {questions[0]['decision']} Edit the code and {again}, or answer it with args "
                    '["dispute", "YOUR ANSWER"].')
        candidate, gate = active_candidate_tree(identity), state.get("gate") or {}
        handover = f"keep {FOLDER}/contract.md and add the decisions the diff cannot explain (each original decision deleted or rewritten and what replaces it, and what state is now trusted)"
        if not current and candidate == original_tree(identity, state):
            return f"Implement the approved design and floors, {handover}, then {again}."
        failing_floor = not judged.get("green") and any(row.get("probe", "").startswith("floor:") for row in judged.get("failing", ()))
        if failing_floor and (judged.get("tree") == candidate
                              or (disputes := state.get("disputes")) and disputes[-1].get("stands") and disputes[-1].get("tree") == candidate):
            note = f", and before judgment {handover}" if candidate == original_tree(identity, state) else ""
            return f"The floor is unchanged — the pass is not blocked; the code must change to meet it{note}, then {again}."
        if current:
            if not judged.get("green"):
                return f"Edit the code or the probes in {FOLDER}/, then {again}."
            if gate.get("valid") is False and _same_code(identity, gate.get("tree"), candidate):
                return f"Repair what the quality gate reports, then {again}."
        return f"To judge the probes and run the quality gate on this code, {again}."
    if action == "final-review":
        prefix = "The final advisor's last answer could not be used. " if (state.get("final") or {}).get("returned") else ""
        return f"{prefix}For the final advisor's review, {again}."
    return "Nothing is left to call: the pass is complete while this code and folder stand."


def reply(identity: RepoIdentity, state: JsonObject, *, observations: bool | Literal["observe"] = False, just_bound: bool = False, **details: object) -> JsonObject:
    """What a lead acts on after an operation: the next step, the probes that do not pass with the version and last
    output line of each, the cost line, the open findings."""
    judged, action = state.get("judged") or {}, state.get("nextAction")
    candidate = active_candidate_tree(identity)
    same_tree = bool(judged and judged["tree"] == candidate)
    # next_action already checked both trees for a just-bound completion. Standalone replies
    # and disputes after restoration must inspect the folder as it stands now.
    if just_bound and action == "complete":
        folder = judged["folder"]
    else:
        folder = folder_tree(identity) if same_tree or action == "complete" else None
    current = same_tree and judged["folder"] == folder
    result = {"nextAction": action, "next": _sentence(identity, state, current=current)}
    if current:
        result.update({key: judged[key] for key in ("probes", "cost") if key in judged})
        result.update({name: judged[key] for name, key in (("folder", "errors"), ("failing", "failing")) if judged.get(key)})
    final = state.get("final") or {}
    if final.get("repairError") and (final.get("judged") or {}).get("tree") == candidate:
        result["repair"] = final["repairError"]
    if findings := open_findings(state):
        result["findings"] = [{key: entry[key] for key in ("id", "claim", "probe", "decision") if key in entry} for entry in findings]
    if action == "complete":  # the reply that reads complete opens the lead's final report
        approved = state["approval"]["folder"]
        changed = [os.fsdecode(name) for name in _git(identity, "diff", "--name-only", "-z", approved, folder).split(b"\0") if name] if folder else []
        opening = [*(f"disputed: {entry['text']} Answer: {entry.get('answer', '')}"[:600] for entry in state.get("disputes", ())),
                   *([f"cost: {judged['cost']}"] if judged.get("cost") else []),
                   *([f"changed in {FOLDER}/ since approval: " + ", ".join(changed)] if changed else [])]
        if opening:
            result["finalReportBeginsWith"] = opening
    if observations == "observe":
        rows = [{**r, "arms": r["arms"][:1]} for r in (evidence_document(identity, (state.get("approval") or {}).get("evidence")) or {}).get("rows") or () if r.get("kind") == "observe"]
    else:
        rows = [r for r in (evidence_document(identity, judged.get("evidence")) or {}).get("rows") or () if r.get("verdict") != "pass"] if observations and current else None
    if rows:  # keep actions and open findings ahead of the evidence
        views, log_dir = _factor_log_dir(_probe_views(rows))
        if log_dir:
            result["logDir"] = log_dir
        result["observations"] = views
    return {**result, **details}


def public_status(state: JsonObject, identity: RepoIdentity, *, fields: set[str] | None = None) -> JsonObject:
    """The pass as stored, with its next action as the checkout stands."""
    if fields is None:
        # The recorded task text is multi-KB and already in the caller's context; it, and the identifiers a reader never
        # sends back, are read on request (--fields intent).
        return {key: value for key, value in state.items() if key not in ("intent", "schemaVersion", "slug", "workflowId")}
    if "scratchPath" in fields:  # where a reviewer keeps its repair diff
        state = {**state, "scratchPath": scratch_path(identity, state)}
    return {key: value for key, value in state.items() if key in fields}


@comparison_scope()
def summary(identity: RepoIdentity, slug=None, workflow_id=None) -> str:
    """The pass for a resuming lead: what the last reply said."""
    state = read_workflow(identity)
    if state is None:
        return "Workflow state unavailable; do not infer that any workflow step passed."
    _require_instance(state, slug, workflow_id)
    lines = reply(identity, state, just_bound=True)
    text = (f"Active workflow: slug={state.get('slug')} workflowId={state.get('workflowId')} next={state.get('nextAction') or state.get('phase')}.\n"
            + "".join(f"{key}: {value if isinstance(value, str) else json.dumps(value)}\n" for key, value in lines.items() if key != "nextAction")
            + "Missing state is pending, never success.")
    suffix = " …"
    return text if len(text) <= 3000 else text[:3000 - len(suffix)].rsplit(" ", 1)[0] + suffix
