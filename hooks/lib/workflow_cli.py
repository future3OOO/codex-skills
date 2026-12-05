"""One public command-line Interface for repository workflow operations."""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shlex
from contextlib import redirect_stdout
import subprocess
import sys
import tempfile
from pathlib import Path

from . import behavior_map
from ._workflow_db import CHECK_ONLY, LedgerError, _canonical, history, read_active, read_evidence
from .command_runner import emit_json as _emit_json, parse_case_command, print_output as _print_output, run as _run, run_entry as _run_entry
from .repo_identity import RepoIdentity, RepoIdentityError, resolve_repo_identity
from .state_prune import prune
from .state_store import active_candidate_tree, analysis_unchanged, atomic_write_json, codex_home, comparison_scope, repo_state_dir, secure_dir, state_root, tree_manifest, utc_timestamp
from . import tdd_workflow as tdd, workflow_documents as wd, workflow_state as ws
from .tdd_workflow import _run_tdd, check_retained, unstartable
from .workflow_documents import preflight_document
from .workflow_state import (
    WORKFLOW, WorkflowError, _bound_instance_state, _require_state, bound_state,
    evidence_document, operation_receipt as _receipt, read_workflow, refresh_context,
)

ROOT = Path(__file__).resolve().parents[2]
# The other two long-running entry points, so the one blocking tool reaches all three.
ENTRY = {"consult": [sys.executable, str(ROOT / "skills/codex-advisor/scripts/advisor_consult.py"), "--quiet"],
         "context": [sys.executable, str(ROOT / "skills/repo-context-forge/scripts/bootstrap.py")]}
# Failing checks' first five locations, then the first six active findings with three each. Each location
# prints as at most 100 bytes of JSON, escapes included (file:line tail kept), so the whole stays under 4,200.
def _report_projection(report: dict[str, object]) -> bytes:
    def clip(text):
        if len(json.dumps(text, ensure_ascii=False).encode()) <= 100:
            return text
        text = text[-100:]
        while len(json.dumps(text, ensure_ascii=False).encode()) > 97:
            text = text[1:]
        return "…" + text
    rows = [{"check": check["name"], "count": len(check["sample"]), "at": list(map(clip, check["sample"][:5]))}
            for check in report["checks"] if check["passed"] is False]
    for finding in [item for item in report["findings"] if item["status"] == "finding" and item["region"]["scope"] != "evaluation"][:6]:
        evidence = finding["evidence"]
        places = [*evidence.get("gaps", []), *evidence.get("owners", []), *(f"{region['path']}:{region['displayLine']}"
                  for duplicate in evidence.get("duplicates", []) for region in duplicate["regions"])]
        rows.append({"rule": finding["ruleId"], "id": finding["findingId"], "state": finding.get("state"), "at": list(map(clip, places[:3]))})
    return b"".join((json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode() for row in rows)


def _repo(command: argparse.ArgumentParser, *, instance: bool = False) -> argparse.ArgumentParser:
    command.add_argument("--repo", "--cwd", dest="repo", default=".")
    if instance:
        command.add_argument("--slug")
        command.add_argument("--workflow-id")
    return command


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="workflow", description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)

    command = _repo(commands.add_parser("begin", help="start and activate a workflow pass"))
    command.add_argument("--slug", required=True)
    source = command.add_mutually_exclusive_group()
    source.add_argument("--intent", default="")
    source.add_argument("--intent-file")

    _repo(commands.add_parser("status"), instance=True).add_argument("--fields", nargs="+", help="comma- or space-separated fields; default is full status")
    _repo(commands.add_parser("summary"), instance=True)
    _repo(commands.add_parser("paths", help="print the resolved workflow-state paths; with --workflow-id also the governing-design path")).add_argument("--workflow-id")
    _repo(commands.add_parser("history", help="read ordered accepted events")).add_argument("--workflow-id")
    command = _repo(commands.add_parser("evidence", help="evidence metadata and compact comparisons; --full for the raw document"))
    command.add_argument("--evidence-id", required=True)
    command.add_argument("--full", action="store_true")
    command.add_argument("--fields", nargs="+", help="comma- or space-separated document fields")

    command = _repo(commands.add_parser("set-phase", help="record code-review not-required"), instance=True)
    command.add_argument("--phase", required=True)
    command.add_argument("--status", required=True)
    command.add_argument("--findings")
    _repo(commands.add_parser("pause", help="record an honest wait"), instance=True).add_argument("--reason", required=True)
    commands.add_parser("abandon", help="end the active pass once the user confirms").set_defaults(repo=".")
    command = _repo(commands.add_parser("checkpoint", help="query advisor readiness"))
    command.add_argument("--phase", required=True)
    command.add_argument("--reconsult", action="store_true", help="resume review of a revised preflight draft")
    command.add_argument("--channel-dir", help="write the advisor evidence channels here")
    command.add_argument("--preflight-file", help="draft artifact reviewed before recording")
    _repo(commands.add_parser("complete", help="complete a ready workflow"), instance=True)
    commands.add_parser("tdd", help="compare probes on recorded sources")
    commands.add_parser("next", help="run the active pass's next operation")
    commands.add_parser("consult", help="the advisor wrapper, with its arguments")
    commands.add_parser("context", help="the context bootstrap, with its arguments")

    command = _repo(commands.add_parser("verify", help="execute and record typed verification"), instance=True)
    command.add_argument("--kind", choices=("quality-gate",), default="quality-gate")
    command.add_argument("--base-ref")
    command.add_argument("--timeout", type=int, default=900)

    record = commands.add_parser("record", help="validate and record one document; --check records nothing")
    kinds = record.add_subparsers(dest="kind", required=True)
    for kind, shape in wd.RECORD_SHAPES.items():
        command = _repo(kinds.add_parser(kind, epilog=f"accepted shape: {shape}",
                                         formatter_class=argparse.RawDescriptionHelpFormatter), instance=True)
        command.add_argument("--check", action="store_true", help="validate without recording")
        command.add_argument("--input", help="document path, inline JSON (tdd-map), or - for stdin")
        if kind == "advisor-result":
            command.add_argument("--stage", required=True)
            command.add_argument("--source", default="codex-advisor")
            command.add_argument("--verdict")
            command.add_argument("--reason")
            command.add_argument("--design-declaration")
            command.add_argument("--expected-candidate-tree")
            command.add_argument("--tdd-evidence")
            command.add_argument("--preflight-file")

    commands.add_parser("prune", help="report or apply workflow-state retirement").add_argument("--apply", action="store_true")
    return result


def _opening_message() -> str | None:
    """In a fresh Codex session, the user's one message so far; else None. The rollout log named for
    CODEX_THREAD_ID records the user's own words as UserMessage items (instructions, skills and
    environment context are other items). Relocation's own note after a successful codex-relocate is
    not the user's; a second message or a session that already began a pass is deep."""
    thread = os.environ.get("CODEX_THREAD_ID")
    logs = sorted((codex_home() / "sessions").glob(f"*/*/*/rollout-*-{thread}.jsonl")) if thread else []
    if not logs:
        return None
    opening, relocated = None, None
    try:
        with open(logs[0], encoding="utf-8") as lines:
            for line in lines:
                record = json.loads(line)  # a corrupt line makes the log unreadable
                if '"item_completed"' not in line:
                    continue
                item = record.get("payload", {}).get("item") or {}
                kind = item.get("type")
                if kind == "UserMessage":
                    text = "".join(str(part.get("text", "")) for part in item.get("content", ()) if part.get("type") == "text")
                    if text != relocated and opening is not None:
                        return None
                    opening, relocated = (opening if text == relocated else text), None
                elif (kind, item.get("server"), item.get("tool")) == ("McpToolCall", "workflow", "run"):  # a begin through the workflow tool
                    words = item.get("arguments", {}).get("args") or [None]
                    if words[0] == "begin" and not {"--help", "-h"} & set(words) and not item.get("result", {}).get("isError", True):
                        return None
                elif kind == "CommandExecution":
                    ok = item.get("exit_code") == 0
                    command = " ".join(map(str, item.get("command", ()))) if ok else ""
                    relocation = re.search(r"codex-relocate\S*\s+\"?(/\S+?)\"?(?:\s|$)", command) if ok else None
                    relocated = f"continue from {relocation.group(1)}" if relocation else None
                    if ok and re.search(r"workflow\.py\S*\s+begin\b", command) and not re.search(r"\s(?:--help|-h)\b", command):
                        return None
    except (OSError, UnicodeError, ValueError, AttributeError):
        return None
    return opening


def _intent(args: argparse.Namespace) -> str:
    """The task text exactly as sent: in a fresh Codex session the opening message, then any
    supplied text; otherwise the supplied text. Raw UTF-8, no newline translation; U+0000 is
    refused because the consult payload cannot carry it."""
    if args.intent_file is not None:
        text = Path(args.intent_file).read_bytes().decode("utf-8")
    else:
        text = sys.stdin.buffer.read().decode("utf-8") if args.intent == "-" else args.intent
    if (opening := _opening_message()) is not None:
        text = opening + ("\n\n" + text if text else "")
    if "\0" in text:
        raise ValueError("intent text cannot contain U+0000; the consult payload cannot carry it")
    return text


def _verify(args: argparse.Namespace, identity: RepoIdentity, *, review: bool = False, continuation: bool = False) -> int:
    """`continuation`: the tdd verb without a selection, which stops at the cases with the status tdd gives them."""
    # Before tdd judges the map itself only the pass's identity is read: its readiness is not derived twice.
    state = bound_state(identity, args.slug, args.workflow_id) if review else _bound_instance_state(read_active(identity), args.slug, args.workflow_id)
    slug, workflow_id = state["slug"], state["workflowId"]
    cases = {}
    if not review:
        replies = []
        due = ws._readiness_lines(identity, state, keys=True)["due"] if continuation else None
        result = _run_tdd(["--repo", identity.root, "--slug", slug, "--workflow-id", workflow_id], emit=replies.append, due=due)
        if result or replies[0]["open"]:  # the cases stop the call: their receipt is its reply
            _emit_json(replies[0])
            return result & 2 if continuation else 2
        cases = {key: replies[0][key] for key in ("cases", "otherCases")}
        if references := refresh_context(identity):
            cases["callers"] = references
        state = bound_state(identity, slug, workflow_id)
    if state.get("tdd") == "in-progress":
        _emit_json(_receipt(state, identity, kind="verification", valid=False,
                            error="current comparison proof is incomplete; run the selected TDD cases"))
        return 2
    args.base_ref = args.base_ref or state.get("baseOid") or state.get("passStartOid")
    if not args.base_ref:
        raise ValueError("quality-gate verification needs the recorded base or --base-ref")
    base = subprocess.run(["git", "-C", identity.root, "rev-parse", "--verify", "--quiet", "--end-of-options",
                           f"{args.base_ref}^{{commit}}"], capture_output=True, text=True, check=False).stdout.strip()
    passed = evidence_document(identity, state.get("qualityGateEvidence")) if ws._evidence_ready(state, "verification") else None
    last = (passed or {}).get("runs", [{}])[-1]
    if (base and last.get("valid") is True and last.get("baseCommit") == base
            and last.get("graphEvidenceId") == state.get("repoContextForgeEvidence")
            and ws._binding_drift(identity, state, "quality-gate", ignore_final=True) is None):
        state = check_retained(identity, slug, workflow_id)  # the same typed gate is reused; each tree checks its observations once
        _emit_json(_receipt(state, identity, verification="passed", **cases))
        return 0  # verification holds; a finding still open is the receipt's continuation and closes only completion

    # The tree this run's result will describe. The recorder compares it with
    # the tree at commit; a run that could not sample it is recorded invalid.
    binding_error = tree_before = graph_evidence_id = graph_context_path = None
    try:
        tree_before = tree_manifest(identity)
    except RuntimeError as exc:
        binding_error = str(exc)
    command = [sys.executable, str(ROOT / "skills" / "production-code" / "scripts" / "code_quality_gate.py"),
               "check", "--repo", identity.root, "--base-ref", base or args.base_ref]
    # The pass's recorded Repo Context Forge evidence, handed to the gate
    # unchanged when it carries the producer's snapshot-bound gate context;
    # the gate's own binding check adjudicates match, stale, or absent.
    recorded = state.get("repoContextForgeEvidence")
    graph_document = evidence_document(identity, recorded) or {}
    if isinstance(graph_context := graph_document.get("gateContext") if graph_document.get("workflowId") == workflow_id else None, dict):
        candidate = active_candidate_tree(identity)
        indexed = str(graph_context.get("candidate", ""))
        if indexed != candidate and analysis_unchanged(identity, indexed, candidate):
            graph_context = {**graph_context, "candidate": candidate, "reusedFromCandidate": indexed}
        graph_evidence_id = recorded
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", prefix="quality-gate-graph-", suffix=".json", delete=False,
        )
        with handle:
            json.dump(graph_context, handle)
        graph_context_path = handle.name
        command += ["--gitnexus-context-json", graph_context_path]

    try:
        raw, exit_code, timed_out = _run(command, identity, args.timeout)
    finally:
        if graph_context_path is not None:
            os.unlink(graph_context_path)
    valid = binding_error is None and not timed_out and exit_code == 0
    gate = report = None
    shown = raw
    try:
        # Text mode: the bounded summary for the lead, then the complete report the ledger keeps.
        summary, _, line = raw.rstrip(b"\n").rpartition(b"\n")
        report = json.loads(line.decode("utf-8"))
        gate = wd.validate_gate_result(report)
        shown, raw = summary.rstrip(b"\n") + b"\n", (json.dumps(gate, sort_keys=True) + "\n").encode()
        valid = valid and gate.get("ok") is True
        capture = next((error for error in gate["errors"] if str(error).startswith("candidate capture ")), None)
        if binding_error is None and capture is not None:
            # Drift and outright capture failure are one condition here: the gate
            # never held a tree still, so nothing it reports binds to one.
            binding_error = (
                "reviewable tree changed during the quality-gate run"
                if capture.startswith("candidate capture drift:")
                else f"the quality gate could not capture the reviewable tree: {capture}"
            )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        valid = False
        binding_error = str(exc)

    run = _run_entry(
        raw, exit_code, timed_out,
        kind=args.kind, command=shlex.join(command), valid=valid, outputBytes=len(raw),
        baseRef=args.base_ref, baseCommit=base or None, gate=gate, bindingError=binding_error,
        graphEvidenceId=graph_evidence_id,
    )
    if valid:
        check_retained(identity, slug, workflow_id)
    state, evidence_id, recorded = ws.commit_verification(identity, slug, workflow_id, run, tree_before=tree_before,
                                                       report=report if gate is not None else None)
    state = read_workflow(identity) or state
    if recorded["valid"] is not True:  # a passing gate's report stays in the ledger; stdout carries only the receipt
        if recorded.get("reportEvidenceId"):
            # The whole report is saved outside chat; the reply carries its bounded projection.
            location = Path(tempfile.gettempdir()) / f"{recorded['reportEvidenceId']}.json"
            location.write_text(json.dumps(read_evidence(identity, str(recorded["reportEvidenceId"]))), encoding="utf-8")
            shown += (f"complete report: {len(report['findings'])} findings ({sum(item.get('status') == 'finding' for item in report['findings'])} "
                      f"active), {len(json.dumps(report)):,} bytes, at {location}; its failing checks and first active findings:\n").encode() + _report_projection(report)
        with redirect_stdout(sys.stderr):
            _print_output(shown)
        _emit_json(_receipt(state, identity, verification=state["verification"], **cases,
                            evidenceId=evidence_id, exitCode=exit_code, valid=recorded["valid"]))
        reason = recorded.get("bindingError") or "the quality gate failed"
        print(f"{reason}; verification stays pending until its rerun is green", file=sys.stderr)
        return 2
    _emit_json(_receipt(state, identity, verification=state["verification"], **cases))
    return 0


def _document(args: argparse.Namespace, label: str, *, allow_list: bool = False):
    if not args.input:
        raise ValueError(f"record {args.kind} requires --input <JSON|path|->")
    stripped = args.input.lstrip()
    if stripped.startswith("{") or (allow_list and stripped.startswith("[")):  # inline JSON: the workflow tool gives a command no stdin
        try:
            return json.loads(args.input)
        except json.JSONDecodeError as exc:
            raise ValueError(f"cannot read {label} JSON: {exc}") from exc
    return wd.load_json(args.input, label=label, allow_list=allow_list)


def prepare_checkpoint(identity: RepoIdentity, phase: str, *, reconsult: bool = False,
                       channel_dir: str | None = None, preflight_draft: dict[str, object] | None = None) -> dict[str, object]:
    """Validate draft declarations, refresh stale context/verification when building channels, and return checkpoint state."""
    if preflight_draft is not None:
        unstartable(identity, preflight_draft["behaviorMap"])
    if phase == "code-review" and (current := read_active(identity) or {}).get("finalStarted"):
        raise WorkflowError(f"this pass's final-review has started, so it gives out no independent review: the final advisor judges every repair "
                            f"(nextAction {current.get('nextAction')}; workflow.run args [] continues to it)")
    if channel_dir:  # a consult is about to read the projection
        for line in refresh_context(identity):
            print(line, file=sys.stderr)
        if phase != "preflight-advice":
            with redirect_stdout(held := io.StringIO()):
                failed = _verify(parser().parse_args(["verify", "--repo", identity.root]), identity, review=True)
            print(held.getvalue() if failed else "", file=sys.stderr, end="")
    return ws.checkpoint(identity, phase, reconsult=reconsult, channel_dir=channel_dir, preflight_draft=preflight_draft)


def record_preflight(identity: RepoIdentity, slug: str | None, workflow_id: str | None,
                     input_path: str | None = None, *, check: bool = False) -> int:
    """Publish an approved preflight draft and start baseline TDD on its written cases."""
    state = bound_state(identity, slug, workflow_id)
    slug, workflow_id = state["slug"], state["workflowId"]
    intake = evidence_document(identity, state.get("advisorPreflight", {}).get("intakeEvidence")) or {}
    document = preflight_document(input_path) if input_path is not None else intake.get("preflightDraft")
    try:
        if not isinstance(document, dict):
            raise WorkflowError("preflight requires advisor approval bound to a retained draft")
        state, evidence_id = ws.commit_evidence_phase(identity, slug, workflow_id, "preflight", {
            "schemaVersion": 1, "slug": slug, "workflowId": workflow_id, "document": document, "recordedAt": utc_timestamp()})
    except WorkflowError as exc:
        print(str(exc), file=sys.stderr)
        _emit_json({"error": str(exc), "next": ws.next_step(
            identity, bound_state(identity, slug, workflow_id),
            preflight_file=str(Path(input_path).resolve()) if input_path and input_path != "-" else None)})
        return 2
    edits = {"draftEdits": intake["draftEdits"]} if intake.get("draftEdits") else {}
    ready_any = any(item.get("cases") and not behavior_map.readings_unsettled(item) for item in document["behaviorMap"])
    if ready_any and not check:  # approval starts TDD on all ready cases; unbound/unsettled items stay open
        return _run_tdd(["--repo", identity.root, "--slug", slug, "--workflow-id", workflow_id],
                        emit=lambda receipt: _emit_json({**receipt, **edits})) & 2
    receipt = _receipt(state, identity, evidenceId=evidence_id, status="passed", obligations=not ready_any, **edits)
    if check:
        receipt = {k: v for k, v in receipt.items() if k != "evidenceId"} | {"checked": True}
    _emit_json(receipt)
    return 0


def record_advisor(identity: RepoIdentity, *, slug: str | None, workflow_id: str | None, stage: str, source: str,
                   input_path: str | None = None, verdict: str | None = None, reason: str | None = None,
                   design: dict[str, object] | None = None, expected_candidate_tree: str | None = None,
                   tdd_evidence: str | None = None, submitted_draft: dict[str, object] | None = None,
                   check: bool = False) -> dict[str, object]:
    """Validate, execute, and record one advisor answer; returns the operation receipt directly."""
    state = _bound_instance_state(read_active(identity), slug, workflow_id)
    slug, workflow_id = state["slug"], state["workflowId"]
    candidate = active_candidate_tree(identity)
    intake = None
    if input_path is not None:
        if verdict is not None or reason is not None:
            raise ValueError("record advisor-result --input derives the verdict; --verdict/--reason are for unavailable")
        intake, verdict = wd.advisor_envelope(input_path, slug=slug, workflow_id=workflow_id, stage=stage, producer=source)
    elif verdict is None:
        raise ValueError("record advisor-result requires --input or --verdict unavailable --reason")
    execution = repair = None
    if stage == "final" and intake is not None:
        intake["tddEvidence"] = tdd_evidence or None
        if expected_candidate_tree in (None, candidate) and intake["tddEvidence"] == state.get("tddEvidence"):
            execution = tdd.execute_verdict(identity, state, intake, candidate)
            intake["findings"] = execution["findings"]
            target = state.get("repairTree")
            repair = next((finding for _, finding in tdd._retained(identity, state) if finding["stage"] == "final" and finding["sourceTree"] == candidate
                           and finding["execution"].get("tree") == target and "change" in finding), None) if target else None
            execution["repairTree"] = target if repair else None
    changes = intake.pop("draft", None) if intake else None
    if stage == "preflight" and intake and ws.declined(state):  # the answer to the lead's declines: the advisor that bound the items releases or keeps them
        intake.update(candidateTree=expected_candidate_tree, tddEvidence=tdd_evidence or None)
        state = tdd.release(identity, state, changes or {}, intake)
        return _receipt(state, identity, obligations=False, intake=next(record["advice"] for record in reversed(state["rejections"]) if record.get("advice")))
    if isinstance(submitted_draft, dict) and "items" in submitted_draft and "behaviorMap" not in submitted_draft:
        parsed = behavior_map.parse_input(submitted_draft, creation=True)
        submitted_draft = {"authoritativeContract": parsed["authoritativeContract"], "behaviorMap": behavior_map.validate_items(parsed["items"], allow_runtime=False)}
    base_draft = (state.get("heldDraft") or submitted_draft) if submitted_draft is not None else None
    draft = base_draft
    if base_draft is not None:  # collect schema, startability and measurement errors across all items in one pass
        errors, draft, candidate_items = (
            wd.finalised_draft(base_draft, {} if changes is None else changes, collect=True)
            if changes is not None or state.get("heldDraft") is not None else ([], base_draft, list(base_draft["behaviorMap"]))
        )
        scratch = ws.scratch_path(identity, state)
        for entry in candidate_items:
            if not isinstance(entry, dict):
                continue
            identifier = str(entry.get("id") or "").strip()
            if isinstance(entry.get("assert"), str) and entry["assert"].strip():
                try:
                    parse_case_command(identity, entry["assert"], scratch, require=True)
                except ValueError as exc:
                    errors.append(f"{identifier}: assert: {exc}")
            raw_cases = [c for c in (entry.get("cases") if isinstance(entry.get("cases"), list) else ()) if isinstance(c, str) and c.strip()]
            ok_cases = [parse_case_command(identity, c, scratch)[3] for c in raw_cases
                        if not ((err := unstartable(identity, [{"id": identifier, "cases": [c]}], refuse=False, scratch=scratch)) and errors.extend(err) is None)]
            if raw_cases and len(ok_cases) == len(raw_cases):
                entry["cases"] = ok_cases
        preflight_runs: list[dict[str, object]] = []
        if draft is not None and verdict == "approved":
            missing = [entry["id"] for entry in candidate_items if isinstance(entry, dict) and isinstance(entry.get("id"), str)
                       and entry.get("measured") and "remaining" not in entry]
            if missing:
                errors.append("approve an inclusive remaining-work ceiling for " + ", ".join(missing))
        if verdict == "approved" and draft is not None and not errors:
            q_errors, preflight_runs = tdd.qualify_cases(identity, state, draft["behaviorMap"], submitted_draft["behaviorMap"], scratch=scratch)
            errors.extend(q_errors)
        if verdict == "approved" and draft is not None and not errors:
            measured_ids = {entry["id"] for entry in draft["behaviorMap"] if isinstance(entry, dict) and entry.get("measured") is True and "remaining" in entry}
            guards, reductions, unmapped = [], [], set()
            for entry in draft["behaviorMap"]:
                if not (isinstance(entry, dict) and entry.get("id") in measured_ids):
                    continue
                eid, cmds = entry["id"], set(entry.get("cases") or ())
                matched = [run for run in preflight_runs if run.get("command") in cmds and eid in (run.get("counts") or {})]
                if not matched:
                    continue
                orig = matched[0]["counts"][eid][0]
                (reductions.append(eid) if entry["remaining"] < orig else guards.append((eid, orig, entry["remaining"])))
                for run in matched:
                    for key, val in (run["arms"][0].get("metrics") or {}).items():
                        if key not in measured_ids and isinstance(val, (int, float)) and val > 0:
                            unmapped.add(key)
            prior_guards = {e["id"]: e["remaining"] for e in ((state.get("heldDraft") or {}).get("behaviorMap") or ())
                            if isinstance(e, dict) and e.get("measured") is True and "remaining" in e}
            confirmed = bool(state.get("heldDraft")) and prior_guards == {eid: rem for eid, _, rem in guards} and ws._draft_findings(state, intake["findings"] if intake else []) != state.get("heldFindings")
            if guards and not reductions and (unmapped or not confirmed):
                summary = ", ".join(f"{eid}: {orig} <= {rem}" for eid, orig, rem in guards)
                extra = f" while the workload emits unmapped non-zero metrics ({', '.join(sorted(unmapped))})" if unmapped else ""
                tail = "" if unmapped else ", or update findings to confirm why no avoidable work is removable on the affected path"
                errors.append(f"every measured item already passes on original ({summary}){extra}, so leaving avoidable work in place still passes; bind each material avoidable cost on the affected path with remaining < original on the shared workload{tail}")
        if errors:
            held_msg = ""
            if draft is not None:
                ws.hold_draft(identity, draft, slug, workflow_id, findings=intake["findings"] if intake else [])
                held_msg = "; this draft is held: its advisor answers with only what it corrects"
            raise ValueError("; ".join(errors) + held_msg)
        if preflight_runs and intake is not None:
            intake["runs"] = preflight_runs
    state = ws.record_advisor_result(
        identity, slug, workflow_id, stage, source, verdict, reason=reason, design=design,
        intake=intake, expected_candidate_tree=expected_candidate_tree or candidate, execution=execution,
        preflight_draft=draft, submitted_draft=submitted_draft if (changes is not None or state.get("heldDraft") is not None) else None)
    recorded = state.get("finalReviewContextMismatchEvidence") or state.get("advisorPreflight" if stage == "preflight" else "finalReview", {}).get("intakeEvidence")
    details = {"intake": recorded} if recorded else {}
    if stage == "final" and not state.get("finalReviewContextMismatchEvidence") and (why := state.get("finalReview", {}).get("reason")):
        details["repair"] = "not applied: " + why
    if execution and "repair" not in details and not check and (applied := tdd.apply_repair(identity, {**execution, "findings": [repair]}, candidate)):
        state, details["repair"] = read_active(identity), applied
    return _receipt(state, identity, obligations=False, **details)


def _record(args: argparse.Namespace, identity: RepoIdentity) -> int:
    """One ingest seam; --check runs the whole recording and rolls it back."""
    token = CHECK_ONLY.set(args.check)
    try:
        if args.kind == "preflight":
            return record_preflight(identity, args.slug, args.workflow_id, args.input, check=args.check)
        if args.kind == "tdd-map":
            receipt = tdd.map_update(identity, bound_state(identity, args.slug, args.workflow_id), _document(args, "TDD map update", allow_list=True))
        else:
            if args.input == "-" and args.design_declaration == "-":
                raise ValueError("only one of --input and --design-declaration can read stdin")
            receipt = record_advisor(
                identity, slug=args.slug, workflow_id=args.workflow_id, stage=args.stage, source=args.source,
                input_path=args.input, verdict=args.verdict, reason=args.reason,
                design=wd.design_declaration(args.design_declaration) if args.design_declaration else None,
                expected_candidate_tree=args.expected_candidate_tree, tdd_evidence=args.tdd_evidence,
                submitted_draft=preflight_document(args.preflight_file) if args.preflight_file else None,
                check=args.check)
        if args.check:
            receipt = {k: v for k, v in receipt.items() if k != "evidenceId"} | {"checked": True}
        _emit_json(receipt)
        return 0
    finally:
        CHECK_ONLY.reset(token)


def _dispatch(args: argparse.Namespace, *, evidence_file: bool = False) -> int:
    if args.command == "prune":
        _emit_json(prune(apply=args.apply))
        return 0
    identity = resolve_repo_identity(args.repo)
    fields = set(" ".join(args.fields).replace(",", " ").split()) if getattr(args, "fields", None) else None
    if args.command == "begin":
        _emit_json(_receipt(ws.begin(identity, args.slug, _intent(args)), identity))
    elif args.command == "status":
        state = _require_state(read_workflow(identity))
        ws._require_instance(state, args.slug, args.workflow_id)
        _emit_json(ws.public_status(state, identity, fields=fields))
    elif args.command == "paths":
        directory = repo_state_dir(identity)
        out = {"stateRoot": str(state_root()), "repoKey": identity.key, "repoStateDir": str(directory)}
        if args.workflow_id:
            out["designPath"] = str(directory / "designs" / f"{args.workflow_id}.md")
        _emit_json(out)
    elif args.command == "summary":
        print(ws.summary(identity, args.slug, args.workflow_id))
    elif args.command == "history":
        _emit_json(history(identity, args.workflow_id))
    elif args.command == "evidence":
        value = read_evidence(identity, args.evidence_id, restore_runs=lambda kind: args.full or not kind.startswith("finding-intake"))
        if value is None:
            raise WorkflowError("evidence not found")
        if evidence_file and (args.full or (value["kind"] == "case-result" and "values" in (fields or ()))):
            directory = repo_state_dir(identity) / "execution-trees" / value["workflowId"] / "scratch"
            path = secure_dir(directory) / (value["evidenceId"] + ".json")
            atomic_write_json(path, value)
            _emit_json({"evidenceId": value["evidenceId"], "path": str(path), "bytes": path.stat().st_size})
            return 0
        document = value.pop("document")
        if args.full:
            _emit_json({**value, "document": document})
            return 0
        if value["kind"].startswith("finding-intake"):
            document.pop("runs", None)
        value.update(bytes=len(_canonical(document).encode()), fields=sorted(document))
        views = behavior_map.compact(document)
        document = {key: view for key, view in views.items() if (key in fields if fields else view != document[key] or key == "findings")}
        _emit_json({**value, **({"document": document} if document else {})})
    elif args.command == "set-phase":
        if (args.phase, args.status, args.findings) != ("code-review", "not-required", "none"):
            raise ValueError("set-phase records only --phase code-review --status not-required --findings none; "
                             "producers record every other step")
        _emit_json(_receipt(ws.set_phase(identity, "code-review", "not-required", findings="none", slug=args.slug,
                                      workflow_id=args.workflow_id,
                                      expected_candidate_tree=active_candidate_tree(identity)), identity))
    elif args.command == "pause":
        _emit_json(_receipt(ws.pause(identity, args.slug, args.workflow_id, args.reason,
                                  expected_candidate_tree=active_candidate_tree(identity)), identity))
    elif args.command == "abandon":  # the workflow tool asks the user and abandons in its own process; a shell call is refused
        ws.abandon(identity, None)
    elif args.command == "checkpoint":
        draft = preflight_document(args.preflight_file) if args.preflight_file else None
        _emit_json(prepare_checkpoint(identity, args.phase, reconsult=args.reconsult, channel_dir=args.channel_dir, preflight_draft=draft))
    elif args.command == "complete":
        state = ws.complete(identity, slug=args.slug, workflow_id=args.workflow_id,
                         expected_candidate_tree=active_candidate_tree(identity),
                         recheck=lambda: check_retained(identity, args.slug, args.workflow_id))
        reported = behavior_map.group_rejections([{key: value for key, value in row.items() if key != "output"}
                                                  for row in ws.rejection_rows(state) if row.get("status") != "kept"])
        _emit_json({**({"finalReportBeginsWith": reported} if reported else {}), **_receipt(state, identity)}, sort_keys=not reported)
    elif args.command == "verify":
        return _verify(args, identity)
    elif args.command == "record":
        return _record(args, identity)
    return 0


def main(argv: list[str] | None = None, *, replace: bool = True, evidence_file: bool = False) -> int:
    """Run one workflow command; with `replace` false an operation that would replace this process runs as its child."""
    values = list(sys.argv[1:] if argv is None else argv)
    try:
        # The TDD verb's parsing travels with its implementation.
        first = values[0] if values else None
        if first == "tdd":
            if not _repo(argparse.ArgumentParser(add_help=False, allow_abbrev=False), instance=True).parse_known_args(values[1:])[1]:  # no selection: rerun and verify
                args = parser().parse_args(["verify", *values[1:]])
                with comparison_scope():
                    return _verify(args, resolve_repo_identity(args.repo), continuation=True)
            return _run_tdd(values[1:]) & 2  # a case that ran and does not hold is its receipt's result, not a failed call
        command = [*ENTRY[first], *values[1:]] if first in ENTRY else None
        if first == "next":
            with comparison_scope():
                identity = resolve_repo_identity(".")
                state = _require_state(read_workflow(identity))
                tdd_phase = state.get("nextAction") in {"tdd", "address-review-findings"}
                explicit = tdd_phase and len(values) > 1 and bool(_repo(argparse.ArgumentParser(add_help=False, allow_abbrev=False),
                                                                      instance=True).parse_known_args(values[1:])[1])
                readiness = ws._readiness_lines(identity, state, keys=True) if tdd_phase and not explicit else None
                operation = ws.next_operation(identity, state, readiness, explicit_tdd=explicit)
                bound = operation.get("command")
                if not bound:  # the step is a judgment or a delegation: say what it needs
                    _emit_json(_receipt(state, identity, readiness=readiness, selected=operation))
                    return 0
                step = shlex.split(bound)
                options = next(index for index, word in enumerate(step) if word.startswith("-"))
                end = values.index("--") if "--" in values else len(values)
                # The caller's options go first: the step's own binding is parsed last and stands, however theirs is spelled.
                command = [*step[:options], *values[1:end], *step[options:], *values[end:]]
                if step[:2] == WORKFLOW:  # a workflow step runs in this call's process and comparison scope
                    return main(command[2:], replace=replace)
            if step[:2] == ENTRY["context"]:  # the bootstrap prints the packet and no continuation: the pass's next step follows it
                if not (code := subprocess.run(command, check=False).returncode):
                    with comparison_scope():
                        _emit_json(_receipt(_require_state(read_workflow(identity)), identity))
                return code
        if command:  # the operation replaces this process unless replace=False runs it as a child
            return subprocess.run(command, check=False).returncode if not replace else os.execv(command[0], command)
        commands = parser()
        if first and not first.startswith("-") and first not in next(
                action.choices for action in commands._actions if isinstance(action, argparse._SubParsersAction)):
            raise WorkflowError(f"no workflow command {first!r}; args [] run the pass's next step")
        with comparison_scope():
            return _dispatch(commands.parse_args(values), evidence_file=evidence_file)
    except (RepoIdentityError, LedgerError, WorkflowError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
