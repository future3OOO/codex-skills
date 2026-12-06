"""Workflow TDD comparison orchestration, finding execution, map updates, and decline settlement."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

from . import behavior_map
from ._workflow_db import CHECK_ONLY, WorkflowError, read_active
from . import case_runner as cr
from .case_runner import (
    MAX_CASE_SECONDS, Unstartable, _changed_entries, _command_files, _compare, _compare_many, _execution_cache,
    _probe_capture, _probe_files, _repo_rel, _tree_entries, archive_savings, evaluate_tree_meter, measured,
    refresh_proof, replay_workload, scratch_path, unstartable,
)
from .command_runner import case_command_identity, compact_case_command, emit_json as _emit_json, interruptible, parse_case_command
from .repo_identity import RepoIdentity, resolve_repo_identity
from .state_store import _EXECUTION, _candidate_matches, _git, active_candidate_tree, comparison_scope, is_test_path, utc_timestamp
from .workflow_documents import advisor_envelope
from . import workflow_state as ws
from .workflow_state import (
    _allows_next, _bound_instance_state, _finding_state, _finding_unresolved, _readiness_lines,
    commit_retained_checks, commit_tdd, current_map, evidence_document, operation_receipt,
)

JsonObject = dict[str, object]
CASE_KEY = re.compile(r"[0-9a-f]{32}")


def _assert_digests(identity: RepoIdentity, command: str, scratch: str | None) -> dict[str, str]:
    """SHA-256 digests of local file paths referenced by an assertion command."""
    _, cmd, _, _ = parse_case_command(identity, command, scratch, require=True)
    tokens = ([cmd[0]] if cmd and "/" in cmd[0] else []) + [w.split("=", 1)[-1] for w in cmd[1:]]
    digests: dict[str, str] = {}
    for token in tokens:
        if token and not token.startswith("-"):
            p = Path(token)
            resolved = (p if p.is_absolute() else Path(identity.root) / p).resolve()
            if resolved.is_file():
                digests[str(resolved)] = hashlib.sha256(resolved.read_bytes()).hexdigest()
    return digests


def stamp_assertions(identity: RepoIdentity, items: list[JsonObject], scratch: str | None) -> None:
    """Freeze local script digests for approved `assert` commands so disk edits fail closed."""
    for item in items:
        if isinstance(item, dict) and item.get("assert"):
            item["assertFiles"] = _assert_digests(identity, str(item["assert"]), scratch)


def _evaluate_assertions(identity: RepoIdentity, state: JsonObject, items: list[JsonObject], runs: list[JsonObject],
                         evaluation: JsonObject, read_doc, *, approvals=frozenset(), declared=False) -> bool:
    """Run declared `assert` commands against recorded observations without re-running workloads."""
    scratch, changed, seen = scratch_path(identity, state), False, set()
    live_by_id = {entry["id"]: entry for entry in items}
    sys_skip = ("/usr/", "/lib/", "/lib64/", "/etc/", "/proc/", "/sys/", "/dev/",
                os.path.realpath(sys.prefix) + os.sep, os.path.realpath(sys.base_prefix) + os.sep)
    def record(run: JsonObject, eid: str, verdict: JsonObject) -> None:
        nonlocal changed
        if (run.get("assertions") or {}).get(eid) != verdict:
            run.setdefault("assertions", {})[eid] = verdict
            changed = True
    key_for = lambda cmd_text, digests, arms: hashlib.sha256(json.dumps(
        [str(cmd_text), sorted(digests.items()), arms[0].get("outcome"), arms[-1].get("outcome"),
         arms[0].get("resultRef"), arms[-1].get("resultRef"), arms[0].get("metrics"), arms[-1].get("metrics")],
        sort_keys=True).encode()).hexdigest()[:16]
    cases = ([{**e, "comparison": r} for e in items if e.get("assert") for r in runs if r["command"] in e.get("cases", ())]
             if declared else behavior_map.current_cases(items, runs))
    for entry in (*cases, *({**e, "comparison": runs[e["runIndex"]]} for e in evaluation.values())):
        cmd_text, bound = entry.get("assert"), entry.get("comparison")
        if not cmd_text or not isinstance(bound, dict) or (pair := (entry["id"], bound["runIndex"])) in seen:
            continue
        seen.add(pair)
        run = runs[bound["runIndex"]]
        if behavior_map._assert_run_issue(entry, run, entry.get("measured") is True):
            continue
        arms = run["arms"]
        _, cmd, assignments, _ = parse_case_command(identity, str(cmd_text), scratch, require=True)
        digests, live = _assert_digests(identity, str(cmd_text), scratch), live_by_id.get(entry["id"])
        expected = live.get("assertFiles") if isinstance(live, dict) and live.get("assert") == cmd_text and isinstance(live.get("assertFiles"), dict) else entry.get("assertFiles")
        if isinstance(expected, dict):
            observed = {**digests, **{p: cr._read_digest(p) for p in expected.keys() - digests.keys()}}
            if observed != expected:
                record(run, entry["id"], {"command": str(cmd_text), "key": "", "passed": False,
                                          "error": "approved assertion input changed on disk; restore it or ask the advisor via tdd --dispute ITEM 'REASON'"})
                continue
            digests = observed
        key, prior = key_for(cmd_text, digests, arms), (run.get("assertions") or {}).get(entry["id"])
        if isinstance(prior, dict) and prior.get("command") == str(cmd_text) and prior.get("key") == key and not prior.get("error"):
            continue
        side = lambda arm: {"outcome": arm.get("outcome"), "metrics": arm.get("metrics", {}),
                            "result": (vals[0] if isinstance(vals := (read_doc(arm["resultRef"]) or {}).get("values") if arm.get("resultRef") else None, list) and len(vals) == 1 else vals)}
        obs_bytes = json.dumps({"itemId": entry["id"], "command": run["command"], "original": side(arms[0]),
                                "candidate": side(arms[-1]), "counts": run.get("counts", {})}, sort_keys=True).encode("utf-8")
        with tempfile.TemporaryDirectory() as td:
            obs_path = Path(td) / "observation.json"
            obs_path.write_bytes(obs_bytes)
            try:
                rc, out, err, read_files = cr.run_traced_reads(
                    cmd, cwd=Path(td), env={**os.environ, **assignments, "WORKFLOW_OBSERVATION": str(obs_path)},
                    stdin=obs_bytes, timeout=MAX_CASE_SECONDS, skip_roots=(*sys_skip, os.path.realpath(td) + os.sep))
            except (OSError, subprocess.TimeoutExpired) as exc:
                record(run, entry["id"], {"command": str(cmd_text), "key": key, "passed": False, "error": str(exc)})
                continue
            if isinstance(expected, dict):
                new_reads = {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in read_files if p not in expected and Path(p).is_file()}
                if new_reads and entry["id"] not in approvals:
                    record(run, entry["id"], {"command": str(cmd_text), "key": key, "passed": False,
                                              "error": "assertion reads input not bound at approval: " + ", ".join(sorted(new_reads))})
                    continue
                if new_reads:
                    expected.update(new_reads)
                    digests.update(new_reads)
                    for holder in (live, *evaluation.values()):
                        if isinstance(holder, dict) and holder.get("id") == entry["id"] and holder.get("assert") == cmd_text and isinstance(holder.get("assertFiles"), dict):
                            holder["assertFiles"].update(new_reads)
                    key = key_for(cmd_text, digests, arms)
            lines = (err + "\n" + out).strip().splitlines()
            record(run, entry["id"], {"command": str(cmd_text), "key": key, "passed": rc == 0,
                                      **({"detail": lines[-1][:240]} if rc != 0 and lines else {})})
    return changed


def _settle_document(identity: RepoIdentity, state: JsonObject, document: JsonObject, candidate: str, *, accepted=(), approvals=frozenset(), run_asserts: bool = True) -> dict[tuple[str, str], JsonObject]:
    """Run equivalence, replay, proof-check settlement, and input-archiving in TDD outside the ledger write lock."""
    items = behavior_map.recorded_map(document) or []
    retired = behavior_map.retired_keys(state)
    if "evaluation" not in document:
        document["evaluation"] = behavior_map.evaluation_map(state, evidence_document(identity, state.get("tddEvidence")))
    staged = _EXECUTION.get().setdefault("resultEvidence", {})
    read_doc = lambda ref: (staged[ref].document if ref in staged else evidence_document(identity, ref))
    if run_asserts:
        _evaluate_assertions(identity, state, items, document["runs"], document["evaluation"], read_doc, approvals=approvals)
    behavior_map.retain_evaluation(items, None, document["evaluation"], document["runs"], retired)
    behavior_map.retain_savings(
        document["evaluation"], items, document["runs"], candidate,
        lambda ref: (read_doc(ref) or {}).get("values", [None])[0],
        evaluate_tree=lambda run, tree: evaluate_tree_meter(identity, run, tree, document["runs"]),
        accepted=accepted,
        replay_units=lambda run, *, original_only=False: replay_workload(identity, state, run, document["runs"], original_only=original_only),
    )
    staged.update((write.evidence_id, write) for write in archive_savings(identity, state["workflowId"], document))
    document["behaviorMap"] = items
    return behavior_map.settle_finding_proof(state.get("findingStates", []), items, document["runs"],
                                             evaluation=document["evaluation"], measured=tuple(state.get("measuredItems", ())), retired=retired, candidate=candidate)


def _probe_outcome(arm: JsonObject) -> str:
    return "timed-out" if arm["timedOut"] else str(arm["outcome"])


def _run_probe(identity: RepoIdentity, probe: object, candidate: str, original: str | None,
               timeout: float = MAX_CASE_SECONDS, cached: list[JsonObject] | None = None, frozen: JsonObject | None = None) -> JsonObject:
    try:
        frozen = frozen or _probe_capture(identity, probe, candidate, timeout)
        compared = _compare(identity, original or candidate, candidate, frozen, cached if cached is not None else [], passing_original=original is not None)
        result = {"kind": "probe", "comparison": compared, "candidate": _probe_outcome(compared["arms"][-1])}
        if original is not None:
            result["original"] = _probe_outcome(compared["arms"][0])
        if any(_probe_outcome(arm) == "incomplete" for arm in compared["arms"]):
            result["error"] = "; ".join(dict.fromkeys(str(arm.get("error") or "unproved execution") for arm in compared["arms"] if _probe_outcome(arm) == "incomplete"))
        return result
    except (RuntimeError, ValueError) as exc:
        return {"kind": "probe", "error": f"probe: {exc}"}


def _maintained_tests(identity: RepoIdentity, batches: list[JsonObject], before: str, after: str, cached: list[JsonObject], changed_tests: list[str]) -> tuple[list[tuple[JsonObject, JsonObject]], str | None]:
    if not changed_tests:
        return [], None
    changed = set(changed_tests)
    def live(run: JsonObject, tree: str, present: set[str]) -> JsonObject | None:
        selected = _command_files(identity, run) or (set(run["probeFiles"]) & changed)
        if not selected & present:
            return None
        return {**run, "probeTree": tree, "probeFiles": [path for path in run["probeFiles"] if path in present]}
    refusal = lambda run, delivery: "required surviving named case fails: " + run["command"] + "\n" + str(delivery.get("output") or "")[-800:]
    present = set(_tree_entries(identity, after))
    probes = [(run, probe) for run in batches if (probe := live(run, after, present))]
    failed = []
    for (run, _), compared in zip(probes, _compare_many(identity, after, after, [probe for _, probe in probes], cached) if probes else ()):
        delivery = compared["arms"][-1]
        if delivery["outcome"] == "failed" and not delivery["timedOut"]:
            failed.append((run, delivery))
        elif delivery["outcome"] != "passed":
            if failed:
                break
            return [], refusal(run, delivery)
    present, broken = set(_tree_entries(identity, before)) if failed else set(), []
    for (run, delivery), control in zip(failed, _compare_many(identity, before, before, [live(run, before, present) or dict(run) for run, _ in failed], cached) if failed else ()):
        if control["arms"][-1]["outcome"] == "passed":
            broken.append((run, delivery))
        elif not broken:
            return [], refusal(run, delivery)
    return broken, None


def _cost_failures(counts: JsonObject, now: JsonObject | None = None, *, limits: JsonObject | None = None) -> list[JsonObject]:
    """One acceptance rule for a cost repair and its recheck: approved workload limits hold and the cost saving remains."""
    if now is None:
        if not counts or not any(a < b for b, a in counts.values()) or any(a > b for b, a in counts.values()):
            return [{"check": "WORKFLOW_METRICS", "observed": counts, "required": "lower a count and raise none"}]
        return [{"check": name, "observed": after, "required": f"<= {limit}"}
                for name, (_, after) in counts.items() if (limit := (limits or {}).get(name)) is not None and after > limit]
    failures = [{"check": name, "observed": now.get(name), "required": f"<= {limit}"}
                for name, limit in (limits or {}).items() if now.get(name) is None or now[name] > limit]
    if not failures and not any(now.get(name) is not None and now[name] < before
                                for name, (before, repaired) in counts.items() if repaired < before):
        failures = [{"check": name, "observed": now.get(name), "required": f"< {before}"}
                    for name, (before, repaired) in counts.items() if repaired < before]
    return failures


def _run_change(identity: RepoIdentity, maintained: list[JsonObject], change: object, candidate: str, probe: object,
                timeout: float, cached: list[JsonObject], frozen: JsonObject | None, cost_recheck: bool,
                prior_counts: JsonObject | None = None) -> JsonObject:
    batches = list({entry["comparison"]["runIndex"]: entry["comparison"] for entry in maintained}.values())
    if not isinstance(change, str) or not change.strip():
        return {"kind": "change", "error": "change must be a unified diff"}
    if not batches:
        return {"kind": "change", "error": "no recorded comparison batch to rerun"}
    tested = _run_probe(identity, probe, candidate, None, timeout, cached, frozen)
    if "error" in tested and not cost_recheck:
        return {"kind": "change", "error": tested["error"]}
    patch = change.encode("utf-8", "replace") + (b"" if change.endswith("\n") else b"\n")
    try:
        changed = cr._indexed(identity, candidate, (("apply", "--cached", "-"), patch))
        before, after = candidate, changed
    except RuntimeError:
        if cost_recheck:
            changed = None
        else:
            return {"kind": "change", "error": "change does not apply to the candidate"}
    if cost_recheck:
        if not prior_counts or tested.get("candidate") != "passed":
            return tested
        now = {k: a for k, (_, a) in (tested["comparison"].get("counts") or {}).items()}
        limits = {e["id"]: e["remaining"] for e in maintained if "remaining" in e and (e.get("comparison") or {}).get("command") == probe["command"]}
        failures = _cost_failures(prior_counts, now, limits=limits)
        if not failures and changed and changed != candidate and (again := _compare(identity, candidate, changed, frozen or probe, cached)).get("valid") and not _cost_failures(again.get("counts") or {}):
            failures = [{"check": k, "observed": b, "required": f"< {b}"} for k, (b, a) in again["counts"].items() if a < b]
        return {**tested, "counts": {k: [b, now.get(k)] for k, (b, _) in prior_counts.items()},
                **({"candidate": "failed", "failures": failures} if failures else {})}
    if changed is None:
        return {"kind": "change", "error": "change does not apply to the candidate"}
    changed_tests = sorted(path for path in _changed_entries(identity, before, after) if is_test_path(path))
    maintenance = bool(changed_tests)
    if not maintenance and tested["candidate"] not in {"failed", "passed"}:
        return {"kind": "change", "error": "a cause's test did not finish on the candidate"}
    repair_probe = {**tested["comparison"], "armFiles": changed_tests} if changed_tests else tested["comparison"]
    cost = _compare(identity, candidate, after, repair_probe, cached)
    counts = {}
    if tested["candidate"] == "passed" and cost["valid"]:
        counts = cost.get("counts") or {}
        if not any(after != before for before, after in counts.values()):  # it passes on the reviewed tree and the repair moves no count
            return {"kind": "diagnostic", "candidate": "passed", "comparison": cost}
        if _cost_failures(counts):
            return {"kind": "change", "error": f"the repair lowers a count and raises none: {counts}", "comparison": cost}
    elif (not cost["valid"] or not cost.get("sensitive")) and not maintenance:
        return {"kind": "change", "error": "a cause's test does not pass with the repair", "comparison": cost}
    elif maintenance and cost["arms"][-1]["outcome"] != "passed":
        return {"kind": "change", "error": "a cause's test does not pass with the repair", "comparison": cost}
    broken, error = _maintained_tests(identity, batches, before, after, cached, changed_tests)
    if error:
        return {"kind": "change", "error": error}
    if broken:
        owners_by_idx: dict[int, list[str]] = {}
        for entry in maintained:
            owners_by_idx.setdefault(entry["comparison"]["runIndex"], []).append(entry["id"])
        names = {}
        for run, _ in broken:
            for owner_id in dict.fromkeys(owners_by_idx.get(run.get("runIndex")) or ["-"]):
                names.setdefault(run["command"], []).append(behavior_map.case_key(owner_id, run))
        return {"kind": "change", "applied": after == candidate, "candidate": "failed",
                "failure": "the change breaks bound cases: " + "; ".join(", ".join(keys) + " " + command for command, keys in names.items())
                           + "\n" + str(broken[0][1].get("output") or "")[-800:]}
    replayed = _compare_many(identity, batches[0]["originalTree"], after, [dict(run) for run in batches], cached)
    replays = {run["runIndex"]: replay for run, replay in zip(batches, replayed)}
    for run in batches:
        if (arm := replays[run["runIndex"]]["arms"][-1])["timedOut"] or arm["outcome"] not in {"passed", "failed"}:
            reason = (f"recorded batch `{run['command']}` ran past {run['timeout']:g} s: replace it with direct probes of the changed code"
                      if arm["timedOut"] else f"recorded batch `{run['command']}` {arm['outcome']} with the change applied")
            return {"kind": "change", "applied": after == candidate, "candidate": "timed-out", "timedOut": reason} if arm["timedOut"] else {"kind": "change", "error": reason}
    broken = [f"recorded batch `{entry['comparison']['command']}` with the change applied: " + "; ".join(reasons) for entry in maintained
              if not behavior_map._case_question(entry)
              and (reasons := behavior_map._case_question({**entry, "comparison": replays[entry["comparison"]["runIndex"]]}))]
    if broken:
        return {"kind": "change", "applied": after == candidate, "candidate": "failed", "failure": "\n".join(broken)}
    return {"kind": "change", "applied": after == candidate, "candidate": "passed", "tree": after, "comparison": cost, **({"counts": counts} if counts else {}),
            "selection": "proposer-selected command; exit result checked, source-line reachability and relevance not traced"}


def binds(execution: JsonObject) -> bool:
    """Observed regressions and measured cost failures bind; implementation sketches remain review evidence."""
    if "error" in execution:
        return False
    if execution["kind"] == "change":
        comparison = execution.get("comparison", {})
        return bool(comparison.get("valid") and (comparison["arms"][0]["outcome"] == "failed" or execution.get("counts"))
                    and execution.get("candidate") == "passed")
    return execution.get("candidate") in {"failed", "timed-out"} and execution.get("original") == "passed"


def _retained(identity: RepoIdentity, state: JsonObject) -> list[tuple[JsonObject, JsonObject]]:
    retained, rejected, intakes = [], set(), {}
    for entry in state.get("findingStates", ()):
        if entry.get("status") == "rejected":
            continue
        for ref in ({"evidenceId": entry["intakeEvidenceId"], "id": entry["findingId"]}, *entry.get("observations", ())):
            ref = {"evidenceId": ref["evidenceId"], "id": ref["id"]}
            if ref["evidenceId"] not in intakes:
                intakes[ref["evidenceId"]] = evidence_document(identity, ref["evidenceId"], restore_runs=False) or {}
            intake = intakes[ref["evidenceId"]]
            finding = next((item for item in intake.get("findings", []) if item["id"] == ref["id"]), None)
            if finding and finding.get("rejected") is True:
                rejected.add((finding["priorFinding"]["evidenceId"], finding["priorFinding"]["id"]))
            if intake.get("stage") in {"code-review", "final"} and finding and "execution" in finding and binds(finding["execution"]):
                retained.append((entry, {**finding, "ref": ref, "sourceTree": intake["candidateTree"], "stage": intake["stage"]}))
    return [(entry, finding) for entry, finding in retained
            if (finding["ref"]["evidenceId"], finding["ref"]["id"]) not in rejected]


def execute_findings(identity: RepoIdentity, state: JsonObject, findings: list[JsonObject], *, captured: JsonObject | None = None,
                     retained: list[tuple[JsonObject, JsonObject]] | None = None, candidate: str | None = None,
                     current: JsonObject | None = None) -> JsonObject:
    candidate = candidate or active_candidate_tree(identity)
    rejected = [finding["priorFinding"] for finding in findings if finding.get("rejected") is True]
    withdrawn = []
    if rejected:
        targets = [_finding_state(state, ref["evidenceId"], ref["id"]) for ref in rejected]
        selected = [entry for entry in state.get("findingStates", []) if any(entry is target for target in targets)]
        remaining = [entry for entry, finding in _retained(identity, {**state, "findingStates": selected})
                     if finding["ref"] not in rejected]
        withdrawn = [{**ref, "execution": {"kind": "claim"}} for ref, target in zip(rejected, targets)
                     if target is not None and all(target is not entry for entry in remaining)]
    if retained is None and not any("probe" in finding for finding in findings):
        return {"measuredTree": candidate, "measuredEvidence": state.get("tddEvidence"),
                "findings": [{**finding, "execution": {"kind": "claim"}, "material": False} for finding in findings],
                "reexecuted": withdrawn, "runs": []}
    original = _git(identity, "rev-parse", f"{state['passStartOid']}^{{tree}}").decode().strip()
    current = current if current is not None else evidence_document(identity, state.get("tddEvidence")) or {}
    maintained = [*behavior_map.current_cases(current.get("behaviorMap", []), current.get("runs", []), behavior_map.retired_keys(state)),
                  *({**entry, "comparison": current["runs"][entry["runIndex"]]} for entry in behavior_map.evaluation_map(state, current, True).values())]
    cached = list(current.get("runs", []))
    loaded_keys = {tuple(arm.get("key") for arm in run["arms"]) for run in cached}
    retained = [(entry, finding) for entry, finding in retained or () if finding["ref"] not in rejected]
    def run(finding: JsonObject, fresh: bool) -> JsonObject:
        if "probe" not in finding:
            return {"kind": "claim"}
        prior = finding.get("execution", {}).get("comparison") if not fresh else None
        timeout = float(finding["probe"].get("timeout", MAX_CASE_SECONDS))
        frozen = prior or (captured or {}).get(finding["probe"]["command"])
        counts = finding.get("execution", {}).get("counts") if not fresh else None
        recheck = bool(not fresh and prior and prior.get("arms") and (prior["arms"][0]["outcome"] == "failed" or counts))
        result = (_run_change(identity, maintained, finding["change"], candidate, finding["probe"], timeout, cached, frozen, recheck, counts)
                  if "change" in finding
                  else _run_probe(identity, finding["probe"], candidate, original, timeout, cached, frozen))
        if not fresh and result.get("candidate") not in {"passed", None} and not result.get("failures"):
            arm = (result.get("comparison") or {}).get("arms", [{}])[-1]
            detail = behavior_map.failure_line(arm) if arm else ""
            result = {**result, "failures": [{"check": "exitCode", "observed": arm.get("exitCode") if arm else result.get("candidate"),
                                              "required": 0, **({"detail": detail} if detail else {})}]}
        return result
    for replacement in (False, True):
        probes = [captured[finding["probe"]["command"]] for finding in findings if captured and "probe" in finding and ("change" in finding) == replacement]
        probes.extend(finding["execution"]["comparison"] for _, finding in retained
                      if ("change" in finding) == replacement and finding["execution"].get("comparison"))
        if probes:
            _compare_many(identity, candidate if replacement else original, candidate, probes, cached, passing_original=not replacement)
    executed = [{**finding, "execution": (ex := run(finding, True)), "material": binds(ex)} for finding in findings]
    again = list(withdrawn)
    for _, finding in retained:
        execution = run(finding, False)
        again.append({**finding["ref"], "execution": {**execution, **{key: finding["execution"][key]
                                                                     for key in ("original",) if key in finding["execution"]}}})
    return {"measuredTree": candidate, "measuredEvidence": state.get("tddEvidence"), "findings": executed, "reexecuted": again,
            "runs": list({tuple(arm.get("key") for arm in run["arms"]): run for run in cached
                          if tuple(arm.get("key") for arm in run["arms"]) not in loaded_keys}.values())}


def _resolve_prior_finding(state: JsonObject, stage: str, producer: str, prior: object, *, withdrawn: bool = False) -> JsonObject:
    """Resolve a string finding id to its unique open `{evidenceId, id}` ref, falling back to the author's unique recorded finding."""
    if isinstance(prior, dict):
        return prior
    if not isinstance(prior, str):
        raise WorkflowError("priorFinding requires {evidenceId, id} or an open finding id")
    def _refs(entries: list[JsonObject]) -> list[JsonObject]:
        seen: dict[tuple[str, str], JsonObject] = {}
        for entry in entries:
            if withdrawn and entry.get("bindings"):
                for bound_key in entry["bindings"]:
                    ev_id, _, fid = bound_key.partition(":")
                    if fid == prior or entry.get("findingId") == prior:
                        seen[(ev_id, fid)] = {"evidenceId": ev_id, "id": fid}
            elif entry.get("findingId") == prior:
                seen[(entry["intakeEvidenceId"], entry["findingId"])] = {
                    "evidenceId": entry["intakeEvidenceId"],
                    "id": entry["findingId"],
                }
            else:
                for obs in entry.get("observations", ()):
                    if obs.get("id") == prior:
                        seen[(obs["evidenceId"], obs["id"])] = {"evidenceId": obs["evidenceId"], "id": obs["id"]}
        return list(seen.values())

    entries = state.get("findingStates", ())
    own_entries = [entry for entry in entries if entry.get("stage") == stage and entry.get("producer") == producer]
    open_own = [entry for entry in own_entries if _finding_unresolved(entry)]
    open_all = [entry for entry in entries if _finding_unresolved(entry)]
    matches = _refs(open_own) or (not withdrawn and _refs(open_all)) or _refs(own_entries)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise WorkflowError(f"priorFinding {prior!r} matches multiple open findings; specify evidenceId and id")
    raise WorkflowError(f"priorFinding {prior!r} does not match any open finding")


def execute_verdict(identity: RepoIdentity, state: JsonObject, verdict: JsonObject, candidate: str, *, decision_verdict: str | None = None) -> JsonObject:
    stage = "code-review" if verdict.get("stage") == "review" else str(verdict.get("stage") or "")
    producer = str(verdict.get("producer") or ("code-review" if stage == "code-review" else ""))
    if decision_verdict is None and isinstance(verdict.get("verdict"), str):
        decision_verdict = str(verdict["verdict"])
    resolved_findings = [
        {**raw_item, "priorFinding": _resolve_prior_finding(state, stage, producer, raw_item["priorFinding"], withdrawn=bool(raw_item.get("rejected")))}
        if "priorFinding" in raw_item else raw_item
        for raw_item in verdict["findings"]
    ]
    findings, causes, failures, lines = {item["id"]: item for item in resolved_findings}, verdict.get("causes", []), [], []
    def report(item, reason):
        lines.append({"id": item["id"], "claim": f"{item.get('claim') or item.get('cause') or item['id']} (report line: {reason})",
                      "kind": "behavioral", "execution": {"kind": "claim"}, "material": False})
    request, covered = " ".join((state.get("intent") or "").split()), {name for cause in causes for name in cause["findings"]}
    named = {name for item in resolved_findings for name in item.get("items", ())}
    retiring_any = any(cause.get("retires") for cause in causes)
    items, current = current_map(identity, state) if named or retiring_any else (None, None)
    current = current or {}
    mapped = {entry["id"] for entry in items or []}
    repair = verdict.get("repair")
    if repair is not None:
        if (path := Path(repair).resolve()).is_file() and not path.is_relative_to(identity.root):
            repair = path.read_text(encoding="utf-8", errors="replace")
        else:
            failures.append(f"the repair is no diff file outside the checkout: {repair}")
            repair = None
    retained, available = {}, {}
    if retiring_any:
        retained = behavior_map.evaluation_map(state, current)
        available = {entry["id"]: {"id": entry["id"], "key": None} for entry in items or []}
        for alias, entry in [*retained.items(), *((None, entry) for entry in behavior_map.current_cases(items or [], current.get("runs", [])))]:
            if "runIndex" in entry.get("comparison", entry):
                key = behavior_map.case_key(entry["id"], current["runs"][(entry.get("comparison") or entry)["runIndex"]])
                available[key] = {"id": entry["id"], "key": key}
                if alias is not None:
                    available[alias] = available[key]
    opened = {entry["findingId"]: {"evidenceId": entry["intakeEvidenceId"], "id": entry["findingId"]}
              for entry in state.get("findingStates", []) if _finding_unresolved(entry)}
    scratch = scratch_path(identity, state)
    executable, captured, retiring, inventory = [], {}, [], _probe_files([], identity, []) if causes else None
    for cause in causes:
        named = cause["findings"]
        wanted = _case_keys(identity, items or [], current.get("runs", []), retained, [[value] if isinstance(value, str) else list(value) for value in cause.get("retires", [])], scratch)
        if not named and verdict["stage"] == "review" or any(not findings.get(name, {}).get("decides") for name in named):
            report(cause, "a cause names the findings of this verdict it decides, each recording what decides its input")
            continue
        if missing := [key for key in wanted if key not in available]:
            report(cause, "it retires no recorded case: " + ", ".join(missing))
            continue
        retires = [available[key] for key in dict.fromkeys(wanted)]
        retiring += [case["key"] for case in retires if case["key"]]
        probe = _probe_capture(identity, {"command": cause["test"]}, candidate, MAX_CASE_SECONDS, None, inventory, scratch=scratch)
        captured[probe["command"]] = probe
        prior = next((opened[name] for name in named if name in opened), None)
        executable.append({"id": cause["id"], "claim": "\n".join([str(cause.get("cause") or cause["id"]), *(f"{name}: {findings[name]['claim']} (decided by {findings[name]['decides']})" for name in named)]),
                           "findings": named, **{key: cause[key] for key in ("rule", "lines", "functions") if key in cause}, "probe": {"command": probe["command"]}, **({"change": repair} if repair is not None else {}),
                           **({"retires": retires} if retires else {}), **({"priorFinding": prior} if prior else {})})
    rejected_items = [item for item in resolved_findings if item.get("rejected")]
    execution = execute_findings(identity, {**state, "retiring": retiring}, [*executable, *rejected_items], captured=captured, candidate=candidate, current=current if items is not None else None)
    execution["findings"] = execution["findings"][:len(executable)]
    final = verdict["stage"] == "final"  # a test passing on the reviewed tree that no repair moves is coverage, reported in the verdict
    passing = lambda finding: final and (finding["execution"].get("kind") == "diagnostic"
                                         or "change" not in finding and finding["execution"].get("candidate") == "passed")
    diagnostics = [f"{finding['id']}: its test passes on the reviewed tree: coverage, not a defect; it belongs in the verdict, owing no diff or count"
                   for finding in execution["findings"] if passing(finding)]
    for finding in execution["findings"]:
        result = finding["execution"]
        if not passing(finding) and final and "change" not in finding:
            failures.append(f"{finding['id']}: " + (result.get("error") or result.get("failure") or "its test fails on the reviewed tree: record it with the repair that makes it pass (--change REPAIR.diff)"))
        elif not passing(finding) and "change" in finding and not finding["material"]:
            failures.append(f"{finding['id']}: {result.get('error') or result.get('failure') or 'its test does not fail on the reviewed tree and pass with the repair'}")
    execution["findings"] = [finding for finding in execution["findings"] if not passing(finding)]
    if failures and verdict["stage"] == "review":
        execution["findings"] = [{**{key: value for key, value in finding.items() if key != "retires"},
                                  **({"claim": finding["claim"] + " (report line: the repair is unusable)", "execution": {"kind": "claim"}, "material": False}
                                     if finding["material"] else {})}
                                 if "change" in finding else finding
                                 for finding in execution["findings"]]
    elif not failures and repair is not None and execution["findings"]:
        execution["repairTree"] = execution["findings"][0]["execution"]["tree"]
    binding_causes = {name for finding in execution["findings"] if finding.get("material") for name in finding.get("findings", ())}
    for item in resolved_findings:
        if item.get("rejected"):
            lines.append({**item, "execution": {"kind": "claim"}, "material": False})
        elif decision_verdict in {"complete", "commit-ready"} and item["id"] not in binding_causes and not item.get("decision"):
            lines.append({**item, "execution": {"kind": "claim"}, "material": False})
        elif item.get("quote") and " ".join(item["quote"].split()) not in request:
            report(item, "its quote is not in the request")
        elif missing := [name for name in item.get("items", ()) if name not in mapped]:
            report(item, "it names no recorded map item: " + ", ".join(missing))
        elif "items" in item:
            lines.append({**item, "execution": {"kind": "claim"}, "material": True, "proof": list(item["items"])})
        elif item["id"] not in covered and item.get("decides") and not item.get("decision"):
            report(item, "a finding its input decides needs a cause and the repair, or the user's decision")
        elif item["id"] not in covered:
            lines.append({**item, "execution": {"kind": "claim"}})
    return {**execution, "findings": [*execution["findings"], *lines], "failures": failures, **({"diagnostics": diagnostics} if diagnostics else {})}


def apply_repair(identity: RepoIdentity, execution: JsonObject, reviewed: str) -> str | None:
    if not execution.get("repairTree"):
        return None
    if not _candidate_matches(identity, reviewed):
        return "not applied: the checkout no longer is the reviewed tree"
    change = next(finding["change"] for finding in execution["findings"] if "change" in finding)
    try:
        _git(identity, "apply", "-", stdin=(change if change.endswith("\n") else change + "\n").encode("utf-8", "replace"))
    except RuntimeError as exc:
        return f"not applied: {exc}"
    _EXECUTION.get()["candidates"].pop(identity.root, None)
    return "applied to the checkout"


@comparison_scope()
def check_retained(identity: RepoIdentity, slug: str | None, workflow_id: str | None) -> JsonObject:
    """Check each retained observation on the current tree, restoring already-recorded results for this tree."""
    state = _bound_instance_state(ws.read_workflow(identity), slug, workflow_id)
    tree, references = active_candidate_tree(identity), ws.finding_references(state)
    checked = state.get("retainedChecks", {}).get(tree)
    cached = evidence_document(identity, checked, restore_runs=False) or {}
    rejudge = {(row["evidenceId"], row["id"]) for row in cached.get("results", ())
               if row["execution"].get("candidate") == "failed" and "failures" not in row["execution"]}
    known = {key: row for row in cached.get("results", ()) if (entry := _finding_state(state, *(key := (row["evidenceId"], row["id"]))))
             and entry.get("status") != "rejected" and key not in rejudge}
    restore = any(_finding_state(state, *key).get("dispositionEvidenceId") != checked for key in known)
    reports = [{"evidenceId": entry["intakeEvidenceId"], "id": entry["findingId"], "execution": {"kind": "claim"}}
               for entry in state.get("findingStates", []) if _finding_unresolved(entry) and not entry.get("decision") and not entry.get("proof")
               and not entry.get("bindings") and (entry["intakeEvidenceId"], entry["findingId"]) not in known]
    execution = {"measuredTree": tree, "measuredEvidence": state.get("tddEvidence"), "findings": [], "reexecuted": list(known.values()), "runs": []}
    if "results" in cached and cached["findingRefs"] == references and not reports and not ws.retained_stale(identity, state, tree):
        return commit_retained_checks(identity, state["slug"], state["workflowId"], execution, references) if restore else state
    results, stale = [], []
    for entry, finding in _retained(identity, state):
        run = finding["execution"]
        if (key := (finding["ref"]["evidenceId"], finding["ref"]["id"])) in known:
            results.append(known[key])
        elif tree in (finding["sourceTree"], run.get("tree")):
            results.append({**finding["ref"], "execution": {**run, "applied": run.get("tree") == tree}})
        else:
            stale.append((entry, finding))
    if not (results or stale or reports):
        return state
    if stale:
        _execution_cache(identity, state)
        execution = execute_findings(identity, state, [], retained=stale)
    execution["reexecuted"] = reports + execution["reexecuted"] + results
    return commit_retained_checks(identity, state["slug"], state["workflowId"], execution, references)


def _unexpected(entry: JsonObject | None, run: JsonObject, baseline: bool, shared: tuple[str, ...] = ()):
    """Raw execution diagnostics for baseline/unbound runs; delegates candidate requirement judgment to behavior_map._proof_issue."""
    arms = run["arms"]
    if entry is not None and not baseline:
        if run.get("fresh") is False or entry.get("kind") not in behavior_map.KINDS or behavior_map.readings_unsettled(entry):
            return [], None
        issue = behavior_map._proof_issue(entry, run, entry.get("measured") is True, check_count=False, shared=shared)
        if issue is None:
            return [], None
        failed_arm = next((a for a in (arms[0], arms[-1]) if a.get("outcome") != "passed"), None)
        return [issue.message], ((0, failed_arm) if failed_arm is not None else None)
    original = behavior_map.original_outcome(run)
    if entry is None:
        expected = original
    elif entry.get("assert") and entry.get("kind") == "contract" and not entry.get("measured") and original in {"passed", "failed"}:
        expected = original
    else:
        expected = original if behavior_map._own_count(entry["id"], run, entry.get("remaining")) else "passed" if entry.get("kind") == "preservation" or entry.get("measured") else "failed"
    errors, failure = [], None
    for side, outcome, arm, wanted in (("original", original, arms[0], expected),
                                       ("candidate", arms[-1]["outcome"], arms[-1], expected if baseline and entry else "passed")):
        if outcome != wanted:
            if outcome != "passed" and failure is None:
                failure = len(errors), arm
            errors.append(f"{side} {outcome}")
    return errors + (["results differ at " + run["differs"]] if run.get("differs") else []), failure


def _cmd_id(identity: RepoIdentity, text: str, scratch: str | None) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    try:
        return case_command_identity(identity, text, scratch)
    except ValueError:
        return ((), (text,))


def _protected_live(entry: JsonObject, run: JsonObject) -> bool:
    """A live measured binding with a real original-tree measurement cannot be retired without coverage."""
    arms = run.get("arms") or ()
    if entry.get("measured") is not True or not arms or arms[0].get("outcome") != "passed":
        return False
    return entry["id"] in (arms[0].get("metrics") or {}) or (len(arms) == 4 and arms[1].get("outcome") == "passed")


def _known_cases(items: list[JsonObject], runs: list[JsonObject], evaluation: JsonObject) -> list[tuple[str, str, JsonObject, bool]]:
    """Every live and retained evaluation binding as `(item_id, case_key, run, is_protected)`."""
    return [
        *((f["id"], behavior_map.case_key(f["id"], r := runs[f["runIndex"]]), r, bool(f.get("measured"))) for f in evaluation.values()),
        *((c["id"], behavior_map.case_key(c["id"], c["comparison"]), c["comparison"], _protected_live(c, c["comparison"]))
          for c in behavior_map.current_cases(items, runs)),
    ]


def _case_keys(identity: RepoIdentity, items: list[JsonObject], runs: list[JsonObject], evaluation: JsonObject,
               selections: list[list[str]], scratch: str | None) -> list[str]:
    """Resolve case selections (caseKeys, item ids, `[item, command]`, or bare commands) via one canonical identity."""
    if not selections:
        return []
    records = [(eid, key, _cmd_id(identity, run["command"], scratch)) for eid, key, run, _ in _known_cases(items, runs, evaluation)]
    names = {entry["id"] for entry in (*items, *evaluation.values())}
    known = names | {key for _, key, _ in records}
    keys: list[str] = []
    for selection in selections:
        if len(selection) == 2 and selection[0] in names and selection[1] not in known:
            target = _cmd_id(identity, selection[1], scratch)
            keys += list(dict.fromkeys(key for eid, key, cid in records if eid == selection[0] and cid == target)) or [shlex.join(selection)]
            continue
        for token in selection:
            if token in known:
                keys.append(token)
            else:
                target = _cmd_id(identity, token, scratch)
                keys += list(dict.fromkeys(key for _, key, cid in records if cid == target)) or [token]
    return keys


def _stateless_rows(
    identity: RepoIdentity, scratch: str | None, rows: list[tuple[JsonObject, JsonObject | str | None]],
) -> tuple[list[JsonObject], dict[str, str]]:
    """Format stateless reply rows, deduplicating repeated commands and counts within one reply."""
    sent, seen_commands, seen_counts, paths = [], {}, {}, {}
    for row, source in rows:
        out = dict(row)
        key = out.get("caseKey") or out.get("findingId")
        if source is not None:
            raw_cmd = source["command"] if isinstance(source, dict) else source
            holder = seen_commands.setdefault(raw_cmd, key) if key else key
            if holder != key and holder is not None:
                out = {"commandOf": holder, **out}
            else:
                out = {"case": compact_case_command(identity, raw_cmd, scratch, paths), **out}
        if "counts" in out and key:
            sig = json.dumps(out["counts"], sort_keys=True)
            holder = seen_counts.setdefault(sig, key)
            if holder != key:
                out.pop("counts")
                out["countsOf"] = holder
        sent.append(out)
    return sent, paths


def _lead_reply(identity: RepoIdentity, state: JsonObject, readiness: JsonObject | None = None, **fields) -> JsonObject:
    return operation_receipt(state, identity, kind="tdd", readiness=readiness or _readiness_lines(identity, state, keys=True), **fields)


def _retire_keys(items: list[JsonObject], runs: list[JsonObject], evaluation: JsonObject,
                 keys: list[str], reason: str | None = None) -> tuple[list[JsonObject], list[str]]:
    """Remove named case keys from current item bindings and non-saving evaluation entries; report protected savings."""
    by_id = {entry["id"]: entry for entry in items}
    ev_by_key = {behavior_map.case_key(f["id"], runs[f["runIndex"]]): name for name, f in evaluation.items()}
    gone, protected = [], []
    for key in keys:
        target_id = key.rpartition(":")[0]
        entry, removed_run = by_id.get(target_id), None
        ev_name = ev_by_key.get(key)
        if ev_name and evaluation[ev_name].get("measured"):
            if not behavior_map.has_saving(evaluation[ev_name]):
                protected.append(f"{key}: measured workload (runIndex {evaluation[ev_name]['runIndex']}); replace it with a covering case: tdd --case {key} 'NEW'")
                continue
            ev = evaluation[ev_name]
            protected.append(f"{key}: protected earned saving on {ev['saving']['tree'][:12]} (runIndex {ev['runIndex']}, original {ev['saving']['original']}, best {ev['saving']['best']}) cannot be retired")
            continue
        if entry is not None and (proof := entry.get("comparison")):
            case_runs = proof.get("caseRuns", {})
            kept = {cmd: idx for cmd, idx in case_runs.items() if behavior_map.case_key(target_id, runs[idx]) != key}
            if len(kept) < len(case_runs):
                removed_run = next(runs[idx] for idx in case_runs.values() if behavior_map.case_key(target_id, runs[idx]) == key)
                if _protected_live(entry, removed_run):
                    protected.append(f"{key}: measured workload (runIndex {removed_run['runIndex']}); replace it with a covering case: tdd --case {key} 'NEW'")
                    continue
                entry["comparison"] = behavior_map.binding(proof, runs[max(kept.values())], kept) if kept else None
                if entry["comparison"] is None:
                    entry.pop("comparison", None)
        if ev_name:
            ev_run = runs[evaluation.pop(ev_name)["runIndex"]]
            removed_run = removed_run or ev_run
        if removed_run is not None:
            gone.append({"caseKey": key, "command": removed_run["command"], "exits": [a["exitCode"] for a in removed_run["arms"]], **({"reason": reason} if reason else {})})
    return gone, protected


def _case_entries(entries: list[tuple[bool, list[str]]], only: list[str]) -> tuple[list[list[str]], list[str] | None]:
    """--case/--correct words in call order as additions [ITEM, COMMAND] and the last replacement [ITEMS, OLD?, NEW].
    ITEM COMMAND adds; ITEM OLD COMMAND and ITEM:KEY COMMAND replace; ITEM:COMMAND adds; a lone ITEM or ITEM:KEY joins
    the next itemless command; an itemless command binds under a sole --only item. --correct ITEM COMMAND replaces the
    item's sole failing case, as recorded leads use it."""
    items = lambda word: all(behavior_map.IDENTIFIER.match(name) for name in word.split(","))
    adds, replacing, pending = [], None, None
    for implicit, words in entries:
        if len(words) > 3:
            raise WorkflowError(f"--case takes ITEM[,ITEM] [OLD] COMMAND: {words[0]!r} is followed by {len(words) - 1} values")
        head, colon, tail = words[0].partition(":")
        keyed = bool(colon and items(head) and CASE_KEY.fullmatch(tail))
        if len(words) == 1 and (keyed or items(words[0])):
            pending = (head, words[0], implicit) if keyed else (words[0], None, implicit)
            continue
        if len(words) == 3:
            item, old, command = words
        elif len(words) == 2:
            (item, old), command = ((head, words[0]) if keyed else (words[0], pending[1] if pending and pending[0] == words[0] else None)), words[1]
            implicit = implicit or bool(pending and pending[0] == item and pending[2])
        elif colon and (head == "-" or items(head)) and tail.strip():
            item, old, command = head, None, tail
        elif pending or len(only) == 1:
            (item, old, implicit), command = (pending if pending else (only[0], None, implicit)), words[0]
        else:
            raise WorkflowError(f"--case needs the case's item, or - for none, before its command: {words[0]!r} names none")
        pending = None
        if old or implicit:
            replacing = [item, *([old] if old else []), command]
        else:
            adds.extend([name, command] for name in item.split(","))
    if pending:
        raise WorkflowError(f"--case {pending[1] or pending[0]} needs the command that replaces or binds it")
    return adds, replacing


@interruptible()
@comparison_scope()
def _run_tdd(values: list[str], *, update: list[JsonObject] | None = None,
             superseded: dict[str, str | None] | None = None, tree_before=None, emit=_emit_json, due: set[tuple[int | None, bool]] | None = None) -> int | JsonObject:
    dash = values.index("--") if "--" in values else len(values)
    class Forms(argparse.HelpFormatter):
        def _format_args(self, action, default_metavar):
            return action.metavar if isinstance(action.metavar, str) and action.nargs == "+" else super()._format_args(action, default_metavar)
    class Entry(argparse.Action):  # --case and --correct share one grammar; their order joins a lone item to its command
        def __call__(self, parser, namespace, words, option_string=None):
            namespace.case.append((option_string == "--correct", words))
    parser = argparse.ArgumentParser(prog="workflow tdd", description="Compare and record probes; the reviewer records its verdict from its checkpoint command",
                                     epilog=binds.__doc__, formatter_class=Forms)
    parser.add_argument("--repo", "--cwd", dest="repo", default=".")
    parser.add_argument("--slug")
    parser.add_argument("--workflow-id")
    parser.add_argument("--expected-candidate-tree")
    parser.add_argument("--tdd-evidence", default=argparse.SUPPRESS)
    parser.add_argument("--verdict", help="reviewer verdict (complete or incomplete) from checkpoint")
    parser.add_argument("--report", action="append", default=[], help="reason for --retire, or cause for --as final")
    parser.add_argument("--change", help="with --as final: the repair's unified diff outside the checkout; a test passing on the reviewed tree needs none")
    parser.add_argument("--dispute", action="append", nargs="+", default=[], metavar="ID 'REASON' ['COMMAND'] | 'ID: REASON'",
                        help="reject a final or decision finding, or decline an approved item to its advisor; COMMAND's output disproves its premise")
    parser.add_argument("--reject", action="append", nargs="+", default=[], metavar="EVIDENCE:ID=REASON", help="with --as review: withdraw an observation")
    parser.add_argument("--retire", action="append", nargs="+", default=[], metavar="CASE [CASE ...] | ITEM COMMAND", help="retire recorded cases by caseKey or item+command")
    parser.add_argument("--as", dest="author", choices=("review", "final"), help="reviewer verdict/withdrawal or final advisor cause recording")
    parser.add_argument("--input", help="with --as review --verdict: verdict JSON file")
    parser.add_argument("--only", "--behavior-id", dest="behavior_id", action="append", nargs="+", default=[], metavar="ID",
                        help="replay these map items, or rerun these findings' and causes' tests on the current tree")
    parser.add_argument("--case", "--correct", dest="case", action=Entry, nargs="+", default=[], metavar="ITEM[,ITEM] [OLD] COMMAND",
                        help="bind COMMAND under ITEM, replacing OLD (a case key or command) when named; ITEM:COMMAND and ITEM:KEY COMMAND "
                             "also work; a new ITEM is a preservation item; '-' binds none; --correct ITEM COMMAND replaces its one failing case")
    parser.add_argument("--support", action="append", default=[], help="in-checkout test file overlaid on candidate bytes")
    args, extra = parser.parse_known_args(values[:dash])
    if any(word.startswith("-") for word in extra):
        parser.error("unrecognized arguments: " + " ".join(extra))
    args.behavior_id = [name for group in args.behavior_id for word in group for name in word.split(",") if name]
    args.case, args.correct = _case_entries([*args.case, *((False, [word]) for word in extra)], args.behavior_id)
    if len(args.behavior_id) > 1 and values[dash + 1:]:
        raise WorkflowError("one Behavior Map item per case command")
    command = values[dash + 1:]
    identity = resolve_repo_identity(args.repo)
    state = _bound_instance_state(read_active(identity), args.slug, args.workflow_id)
    if state.get("preflight") != "passed" or not state.get("preflightEvidence"):
        raise WorkflowError("tdd requires recorded preflight evidence")
    slug, workflow_id = state["slug"], state["workflowId"]
    scratch = scratch_path(identity, state)
    disputes = [[*named.groups(), *words[1:]] if len(words) in (1, 2) and (named := re.fullmatch(r"\s*(\S+?):\s+(.*\S)\s*", words[0], re.DOTALL)) else words
                for words in args.dispute] or [[words[0], " ".join(args.report), *words[1:]] for words in args.reject if not args.author]
    if disputes:
        if args.author or any(len(words) not in (2, 3) for words in disputes) or any((command, args.case, args.correct, args.retire, args.change, args.verdict, args.behavior_id)):
            raise WorkflowError("a dispute call carries only --dispute ID 'REASON' ['COMMAND'], one per disputed id")
        emit(_reject(identity, ws.read_workflow(identity), disputes))
        return 0
    if args.author:
        recording = args.author == "final"
        if recording:
            if (any((command, args.verdict, args.reject, args.input, args.behavior_id, args.correct))
                    or not (args.case and "".join(args.report).strip()) or any(item != "-" for item, _ in args.case)):
                raise WorkflowError("the final advisor records a cause as --report 'CAUSE' --case - 'TEST' [--change REPAIR.diff], with --retire for a recorded case it disproves")
        elif (any((command, args.case, args.retire, args.report, args.change, args.behavior_id, args.correct))
              or bool(args.verdict) == bool(args.reject) or args.verdict not in {None, "complete", "incomplete"} or bool(args.input and not args.verdict)):
            raise WorkflowError("the reviewer records its findings with its verdict, the checkpoint's verdict command with --input VERDICT.json, "
                                "or withdraws its own observation with --reject EVIDENCE:ID=REASON")
        candidate = active_candidate_tree(identity)
        if args.verdict:
            if not args.workflow_id or not args.expected_candidate_tree or not hasattr(args, "tdd_evidence"):
                raise WorkflowError("use the source-bound verdict command from checkpoint")
            reviewed_evidence = None if args.tdd_evidence == "null" else args.tdd_evidence
            if args.expected_candidate_tree != candidate or reviewed_evidence != state.get("tddEvidence"):
                raise WorkflowError("reviewed source or comparison evidence changed; inspect the current checkpoint")
        findings = []
        for value in map(" ".join, args.reject):
            if not (withdrawal := re.fullmatch(r"([^:=]+):([^=]+)=(.*\S.*)", value, re.DOTALL)):
                raise WorkflowError("withdrawal needs EVIDENCE:ID=REASON")
            ev, ident, reason = withdrawal.groups()
            findings.append({"id": "REPORT-" + hashlib.sha256(value.encode()).hexdigest()[:16],
                             "claim": reason.strip(), "kind": "nonbehavioral", "rejected": True,
                             "priorFinding": {"evidenceId": ev, "id": ident}})
        if args.input or recording:
            _execution_cache(identity, state)
            verdict = advisor_envelope(args.input, slug=slug, workflow_id=workflow_id, stage="review", producer="code-review")[0] if args.input else {
                "stage": "final", "findings": [], "repair": args.change, "causes": [
                    {"id": "FINDING-" + hashlib.sha256(json.dumps([args.report, test], sort_keys=True).encode()).hexdigest()[:12],
                     "cause": "\n".join(args.report), "findings": [], "test": test, "retires": args.retire} for _, test in args.case]}
            execution = execute_verdict(identity, state, verdict, candidate, decision_verdict=args.verdict)
        else:
            execution = execute_findings(identity, state, findings, candidate=candidate)
        document = {"schemaVersion": 1, "kind": "intake", "workflowId": workflow_id, "slug": slug,
                    **({"stage": "final", "producer": "codex-advisor"} if recording else {"stage": "code-review", "producer": "code-review"}),
                    "candidateTree": args.expected_candidate_tree if args.verdict else execution["measuredTree"],
                    "tddEvidence": reviewed_evidence if args.verdict else execution["measuredEvidence"],
                    "findings": execution["findings"], **({"verdict": args.verdict} if args.verdict else {})}
        unusable = [*execution["failures"], *(f["claim"] for f in execution["findings"] if f["execution"]["kind"] == "claim")] if recording else []
        state, evidence = ws.commit_findings(identity, slug, workflow_id, document, execution) if not unusable and (document["findings"] or args.verdict) else (state, None)
        applied = None
        if not recording and (applied := apply_repair(identity, execution, candidate)):
            state = ws.read_workflow(identity)
        receipt = operation_receipt(state, identity, kind="tdd", obligations=False,
                                    **({"repair": applied} if applied else {}),
                                    **({"notRecorded": unusable} if unusable else {}),
                                    **({"diagnostics": execution["diagnostics"]} if execution.get("diagnostics") else {}))
        if not recording:
            action, step = receipt.pop("nextAction"), receipt.pop("next")
            repair = action == "tdd" and _allows_next(state, "tdd") and _allows_next(state, "verification") and ws._stage_unresolved(state, "code-review", "code-review", decisions=False)
            del receipt["phase"]
            unresolved = [entry for entry in state.get("findingStates", []) if entry["stage"] == "code-review" and entry["producer"] == "code-review" and _finding_unresolved(entry)]
            delivered = {finding["id"] for finding in execution["findings"]}
            waiting = [entry["findingId"] for entry in unresolved if not entry.get("decision") and (candidate in entry.get("bindings", {}).values() or entry.get("proof"))]
            owed = [entry["findingId"] for entry in unresolved if entry["findingId"] not in {*waiting, *delivered}]
            if action != "code-review" and not repair:
                receipt["leadNext"] = step
            if owed and args.verdict:
                receipt["needsDisposition"] = [f"{name}: restate it by id in this verdict's findings, without a decision once current evidence settles it, with its decision while it holds" for name in owed]
            if waiting:
                receipt["waiting"] = f"{', '.join(waiting)} binds on this tree: the review waits for the lead's repair"
            if "waiting" not in receipt:
                receipt.update(ws.review_commands(identity, state, candidate, repo=False))
        if args.input or args.reject or recording:
            rows = []
            for finding in execution["findings"]:
                result, compared = finding["execution"], finding["execution"].get("comparison", {})
                settled = any(entry["findingId"] == finding["id"] and (entry.get("status"), entry.get("dispositionEvidenceId")) == ("resolved", evidence) for entry in state.get("findingStates", []))
                row = {"findingId": finding["id"], "result": "withdrawn" if finding.get("rejected") else "not recorded" if unusable else "binds" if finding["material"] else "resolved" if settled else "report line",
                       **({"retired": sorted({case["id"] for case in finding["retires"]})} if finding.get("retires") else {}),
                       **{key: result[key] for key in ("failure", "error", "counts") if key in result},
                       **({"arms": behavior_map.comparison_view(compared, detail=True)["arms"]} if compared else {})}
                rows.append((row, (finding.get("probe") or {}).get("command")))
            receipt["cases"], paths = _stateless_rows(identity, scratch, rows)
            if paths:
                receipt["paths"] = paths
        _emit_json(receipt)
        return 0
    if args.case and command:
        raise WorkflowError("use repeated --case entries or one trailing command")
    _execution_cache(identity, state)
    recorded, current = current_map(identity, state)
    items = update if update is not None else recorded
    if items is None:
        raise WorkflowError("tdd requires a recorded probe list")
    known = {entry["id"] for entry in items}
    if named := [name for name in args.behavior_id if name not in known]:  # findings and causes: their items, or their own tests
        refs = {ref["id"]: entry for entry in state.get("findingStates", ()) for ref in ({"id": entry["findingId"]}, *entry.get("observations", ()))}
        if unknown := [name for name in named if name not in refs]:
            raise WorkflowError("unknown Behavior Map item or finding: " + ", ".join(unknown))
        args.behavior_id = list(dict.fromkeys([*(name for name in args.behavior_id if name in known),
                                               *(item for name in named for item in refs[name].get("proof", ()) if item in known)]))
        if not (args.behavior_id or args.case or args.correct or command):
            state = check_retained(identity, slug, workflow_id)
            status = {entry["findingId"]: entry["status"] for entry in state.get("findingStates", ())}
            pending = {row["findingId"]: row for row in ws.open_findings(identity, state)}
            emit({**operation_receipt(state, identity, kind="tdd"), "cases": [
                pending.get(found) or {"findingId": found, "status": status.get(found)} for found in dict.fromkeys(refs[name]["findingId"] for name in named)]})
            return 0
    signature = json.dumps(recorded, sort_keys=True)
    runs = list((current or {}).get("runs", []))
    evaluation = behavior_map.evaluation_map(state, current)
    args.retire = _case_keys(identity, items, runs, evaluation, args.retire, scratch)
    correct_retire: dict[str, tuple[str, str]] = {}
    prot_keys: set[str] = set()
    correct_filter = None
    if args.correct:
        first, replaced, corrected = args.correct[0], args.correct[1:-1], args.correct[-1]
        if not replaced and ":" in first and behavior_map.IDENTIFIER.fullmatch(first.partition(":")[0]):
            correct_ids, replaced = [first.partition(":")[0]], [first]
        else:
            correct_ids = first.split(",")
        try:
            bound_new = parse_case_command(identity, corrected, scratch)[3]
        except ValueError:
            bound_new = corrected
        new_id, old_id = _cmd_id(identity, corrected, scratch), (_cmd_id(identity, replaced[0], scratch) if replaced else None)
        correct_filter = (set(correct_ids), bound_new)
        known_all = _known_cases(items, runs, evaluation)
        prot_keys = {key for _, key, _, is_prot in known_all if is_prot}
        if replaced and (shared_run := next((run for _, key, run, _ in known_all if key == replaced[0]), None)) is not None:
            old_id = _cmd_id(identity, shared_run["command"], scratch)
        plan = []
        for identifier in correct_ids:
            entry = behavior_map.item(items, identifier)
            declared, recorded_cases = list(entry.get("cases", ())), behavior_map.current_cases([entry], runs)
            if replaced:
                target = replaced[0]
                decl_match = next((cmd for cmd in declared if _cmd_id(identity, cmd, scratch) == old_id), None)
                ret_keys = list(dict.fromkeys(key for eid, key, run, _ in known_all
                                              if eid == identifier and (key == target or _cmd_id(identity, run["command"], scratch) == old_id)))
                if decl_match is None and not ret_keys:
                    raise WorkflowError(f"{identifier} declares and recorded no case {target!r}")
            else:
                # Reuse exact match, sole binding, or sole non-holding target; otherwise bind NEW without guessing which proof to delete.
                if recorded_cases:
                    refresh_proof(identity, recorded_cases, workflow_id)
                all_cmds = (*declared, *dict.fromkeys(case["comparison"]["command"] for case in recorded_cases))
                nonholding = [*declared, *(c["comparison"]["command"] for c in recorded_cases if behavior_map._case_question(c))]
                chosen = (nonholding[0] if len(nonholding) == 1 and _cmd_id(identity, nonholding[0], scratch) != new_id else None) or (
                          next((cmd for cmd in all_cmds if _cmd_id(identity, cmd, scratch) == new_id), None)
                          or (all_cmds[0] if len(all_cmds) == 1 else nonholding[0] if len(nonholding) == 1 else None))
                decl_match = chosen if chosen in declared else None
                ret_keys = [behavior_map.case_key(identifier, c["comparison"]) for c in recorded_cases if decl_match is None and c["comparison"]["command"] == chosen]
            plan.append((entry, decl_match, ret_keys))
        for entry, decl_match, ret_keys in plan:
            identifier = entry["id"]
            if decl_match is not None and not unstartable(identity, [{"id": identifier, "cases": [corrected]}], refuse=False, scratch=scratch):
                entry["cases"] = [bound_new if value == decl_match else value for value in entry.get("cases", ())]
            else:
                correct_retire.update(dict.fromkeys(ret_keys, (identifier, corrected)))
                args.case.append([identifier, corrected])
    frozen_signature = json.dumps(evaluation, sort_keys=True)
    candidate = active_candidate_tree(identity)
    before = candidate if tree_before is None else tree_before
    original = _git(identity, "rev-parse", f"{state['passStartOid']}^{{tree}}").decode().strip()
    retired = behavior_map.retired_keys(state)
    # Reconcile superseded bindings BEFORE scheduling any arms so obsolete setups never launch or linger.
    gone, protected_retire = _retire_keys(items, runs, evaluation, list(superseded)) if superseded else ([], [])
    target_items = [entry for entry in items if not args.behavior_id or entry["id"] in args.behavior_id]
    target_ids = {entry["id"] for entry in target_items}
    specs = [(None if item == "-" else item, value) for item, value in args.case] + ([(args.behavior_id[0] if args.behavior_id else None, shlex.join(command))] if command else [])
    drafted = [] if specs and args.behavior_id and update is None else list(dict.fromkeys(
        (entry["id"], value) for entry in target_items for value in entry.get("cases", [])
        if not behavior_map.readings_unsettled(entry)
        and (correct_filter is None or (entry["id"] in correct_filter[0] and value == correct_filter[1]))))
    selected, support_overrides = [], {}
    if not specs and not args.correct:
        if set(args.behavior_id) - target_ids:
            raise WorkflowError("unknown Behavior Map item")
        selected = [(entry, {k: v for k, v in case["comparison"].items() if k != "measuring"}, True)
                    for entry in target_items for case in behavior_map.current_cases([entry], runs, retired)
                    if due is None or (case["comparison"]["runIndex"], False) in due]
        if args.support:
            names = {_repo_rel(identity, name) for name in args.support}
            owners = {entry["id"] for entry, _, _ in selected} | {e["id"] for e in evaluation.values() if not args.behavior_id or e["id"] in args.behavior_id}
            targets = {probe["runIndex"] for _, probe, _ in selected} | {entry["runIndex"] for entry in evaluation.values() if entry["id"] in owners}
            eligible = set()
            for index in targets:
                probe = runs[index]
                support = probe.get("support", ())
                inputs = {name for name in probe["probeFiles"] if is_test_path(name)} | _command_files(identity, {**probe, "support": [*support, *names]})
                eligible.update(inputs)
                declared_sup = {_repo_rel(identity, name) for name in support}
                support_overrides[index] = {**probe, "support": [*support, *sorted((names & inputs) - declared_sup)]}
            if names - eligible:
                raise WorkflowError("recorded replay support must name a captured test or command input; supply a command to capture new support")
            selected = [(entry, support_overrides[probe["runIndex"]], is_live) for entry, probe, is_live in selected]
    created = list(dict.fromkeys(name for name, _ in specs if name and name not in known))
    for name in created:  # a new item is the lead's standalone preservation probe
        items.append(behavior_map.validate_items([{"id": name, "kind": "preservation", "behavior": "the original's results of its cases stay unchanged",
                                                   "seam": next(value for owner, value in specs if owner == name)}], allow_runtime=False)[0])
    inventory = _probe_files([], identity, args.support or []) if specs or drafted else None
    refused, asked, captures, captured_pairs = [], [], {}, set()
    for identifier, value in dict.fromkeys([*specs, *drafted]):
        entry = None
        try:
            entry = behavior_map.item(items, identifier) if identifier else None
            kept = original if entry and entry.get("kind") == "preservation" else None
            if (value, kept) not in captures:
                captures[value, kept] = _probe_capture(identity, {"command": value}, candidate, MAX_CASE_SECONDS, args.support, inventory, kept, scratch=scratch)
                cr._comparison_input(identity, captures[value, kept], scratch)
            captured = dict(captures[value, kept])
        except (ValueError, RuntimeError, OSError) as exc:
            refused.append({"case": value, "refused": str(exc), "item": identifier})
            if entry is not None and value not in entry.get("cases", []) and not isinstance(exc, Unstartable):
                entry.setdefault("cases", []).append(value)
            continue
        if (identifier, value) in drafted:
            entry["cases"] = [other for other in entry["cases"] if other != value]
            if not entry["cases"]:
                del entry["cases"]
        captured_pairs.add((identifier, value))
        selected.append((entry, captured, entry is not None))
        asked += [captured] if (identifier, value) in specs else []
    for name in created:  # a new item stands only on a captured case
        if not any(owner == name for owner, _ in captured_pairs):
            items.remove(behavior_map.item(items, name))
    verified_correct = [key for key, pair in correct_retire.items() if pair in captured_pairs]
    if plain_correct := [key for key in verified_correct if key not in prot_keys]:
        gone.extend(_retire_keys(items, runs, evaluation, plain_correct)[0])
    named = {(owner["id"] if owner else None, probe["command"]) for owner, probe, _ in selected if "runIndex" not in probe}
    replayed = {(owner["id"], probe["runIndex"]): position for position, (owner, probe, is_live) in enumerate(selected)
                if is_live and owner is not None and "runIndex" in probe}
    again = set()
    for case in behavior_map.current_cases(target_items, runs):
        run, key = case["comparison"], behavior_map.case_key(case["id"], case["comparison"])
        source = (case["id"], run["command"])
        if due is not None and (run["runIndex"], False) not in due:
            continue
        if source in named or key in args.retire or key in verified_correct or not (key in retired or behavior_map._case_question(case)):
            continue
        entry, captured = behavior_map.item(items, case["id"]), None
        try:
            captured = cr.revised_probe(identity, run, candidate, original if case.get("kind") == "preservation" else None)
        except (ValueError, RuntimeError, OSError) as exc:
            refused.append({"case": source[1], "refused": str(exc), "item": source[0]})
        if captured:
            again.add(source)
        position = replayed.get((entry["id"], run["runIndex"]))
        if captured and position is not None:
            selected[position] = (entry, captured, True)
        elif captured or position is None and key not in retired:
            selected.append((entry, captured or {k: v for k, v in run.items() if k != "measuring"}, True))
    selected_keys = {(owner["id"] if owner else None, probe.get("runIndex"), "measuring" in probe) for owner, probe, _ in selected}
    replacing = {(owner["id"] if owner else None, probe["command"]) for owner, probe, _ in selected if "runIndex" not in probe and not probe["support"]}
    corrected_ids = correct_filter[0] if correct_filter else ()
    selected.extend((frozen, dict(support_overrides.get(index, runs[index])), False)
                    for frozen in evaluation.values() if (due is None or (frozen["runIndex"], bool(runs[frozen["runIndex"]].get("measuring"))) in due) and (not args.behavior_id or frozen["id"] in args.behavior_id)
                    and ((saved := bool(frozen.get("measured"))) or behavior_map.case_key(frozen["id"], runs[frozen["runIndex"]]) not in retired)
                    and (frozen["id"], (index := frozen["runIndex"]), "measuring" in runs[index]) not in selected_keys
                    and (saved or (frozen["id"], runs[index]["command"]) not in again | replacing)
                    and (behavior_map.case_key(frozen["id"], runs[index]) not in verified_correct)
                    and (saved and runs[index]["candidateTree"] != candidate and frozen["id"] not in corrected_ids
                         or not specs or (frozen["id"] not in corrected_ids and behavior_map._case_question({**frozen, "comparison": runs[index]}))))
    held = {key: run for _, key, run, _ in _known_cases([], runs, evaluation)} if args.retire else {}
    retiring = {}
    live = {behavior_map.case_key(case["id"], case["comparison"]): case for case in behavior_map.current_cases(items, runs)}
    for key in (named_ret := list(dict.fromkeys(args.retire))):
        case = live.get(key)
        run = case["comparison"] if case else held.get(key)
        if run is None:
            continue
        retiring[key] = run["runIndex"]
        if case and (row := _unexpected(case, run, candidate == original)[0]):
            exits = [arm["exitCode"] for arm in run["arms"]]
            named_ret += [other for other, alike in live.items()
                          if other not in named_ret and (alike["comparison"]["command"], [a["exitCode"] for a in alike["comparison"]["arms"]],
                                                         _unexpected(alike, alike["comparison"], candidate == original)[0]) == (run["command"], exits, row)]
    pres_runs = {(p["runIndex"], "measuring" in p) for o, p, _ in selected if o is not None and o.get("kind") == "preservation" and "runIndex" in p}
    for owner, probe, _ in selected:
        probe["failing"] = () if (owner and owner.get("kind") == "preservation") or (probe.get("runIndex"), "measuring" in probe) in pres_runs else (original,)
    edited = {name for name in _changed_entries(identity, original, candidate) if is_test_path(name)}
    recaptured, leaving = {}, set(retiring.values())
    def retake(position: int, probe: JsonObject, read: list[str], arms: list[JsonObject]) -> JsonObject | None:
        if arms[0]["outcome"] != "failed" or arms[0]["timedOut"]:
            return None
        try:
            recaptured[position] = {**_probe_capture(identity, {"command": probe["command"]}, candidate, min(MAX_CASE_SECONDS, probe["timeout"]),
                                                     [*(probe.get("support") or []), *read], None, original, scratch=scratch),
                                    "failing": ()}
        except (ValueError, RuntimeError, OSError):
            return None
        return recaptured[position]
    recapture = {position: (lambda arms, position=position, probe=probe, read=read: retake(position, probe, read, arms))
                 for position, (owner, probe, is_live) in enumerate(selected)
                 if is_live and owner is not None and owner.get("kind") == "preservation" and probe.get("runIndex") not in leaving
                 and not (probe.get("support") and set(probe["support"]).issuperset(edited))
                 and (read := sorted(edited & (set(_command_files(identity, probe)) or set(probe["probeFiles"]))))}
    compared = _compare_many(identity, original, candidate, [probe for _, probe, _ in selected], runs, recapture=recapture) if selected else []
    moved = {id(selected[position][1]): probe for position, probe in recaptured.items()}
    asked = [moved.get(id(probe), probe) for probe in asked]
    for position, run in zip(recaptured, compared[len(selected):]):
        selected[position], compared[position] = (selected[position][0], recaptured[position], selected[position][2]), run
    del compared[len(selected):]
    indexes = {(probe["runIndex"], "measuring" in probe): run["runIndex"] for (_, probe, _), run in zip(selected, compared) if "runIndex" in probe}
    released = []
    asked_ids = set(map(id, asked))
    keep_named = {*((owner["id"] if owner else None, probe["command"]) for owner, probe, _ in selected if id(probe) in asked_ids),
                  *((name, case) for name, entry in approved_items(identity, state).items() for case in entry.get("cases", ()))}
    for (entry, probe, is_live), run in zip(selected, compared):
        if not is_live or entry is None:
            continue
        prior = entry.get("comparison", {})
        earlier = runs[prior.get("caseRuns", {}).get(run["command"], run["runIndex"])]
        if earlier is not run and earlier.get("arms") and candidate != original and run["arms"][-1]["outcome"] == "passed":
            last = earlier["arms"][-1]
            if failed := earlier.get("failedOnSameCode") or (earlier["candidateTree"], last["outcome"], last["timedOut"]) == (candidate, "failed", False) and str(last.get("output"))[-600:]:
                run["failedOnSameCode"] = failed
        references = {**(prior.get("caseRuns") or {case["comparison"]["command"]: case["comparison"]["runIndex"]
                                                   for case in behavior_map.current_cases([entry], runs)}), run["command"]: run["runIndex"]}
        obligation = behavior_map.obligation(entry)
        if prior.get("caseRuns") != references or any(prior.get(key) != run.get(key) for key in ("runIndex", "candidateKey", "sensitive")) or prior.get("obligation") != obligation:
            entry["comparison"] = behavior_map.binding({**prior, "obligation": obligation}, run, references)
        if (specs or drafted) and not behavior_map._case_question(entry):
            behavior_map.release(items, entry, run, runs, keep_named)
            released.append((entry, run))
        behavior_map.retain_evaluation(items, [entry], evaluation, runs, retired)
    for entry, run in released:
        behavior_map.release(items, entry, run, runs, keep_named)
    if indexes:
        for frozen in evaluation.values():
            if behavior_map.has_saving(frozen) or behavior_map.case_key(frozen["id"], runs[frozen["runIndex"]]) not in retired:
                idx = frozen["runIndex"]
                frozen["runIndex"] = indexes.get((idx, "measuring" in runs[idx]), indexes.get((idx, False), idx))
        for entry in items:
            proof = entry.get("comparison", {})
            if references := proof.get("caseRuns"):
                updated = {command: indexes.get((index, False), index) for command, index in references.items()}
                new_idx = indexes.get((proof["runIndex"], False), proof["runIndex"])
                if updated != references or new_idx != proof["runIndex"]:
                    entry["comparison"] = behavior_map.binding(proof, runs[new_idx], updated)
    if retiring:
        retired_now, protected_now = _retire_keys(items, runs, evaluation, list(retiring), " ".join(args.report) or None)
        gone.extend(retired_now)
        protected_retire.extend(protected_now)
    cases = behavior_map.current_cases(items, runs, retired)
    selected_only = bool(args.behavior_id) and update is None
    staged = _EXECUTION.get().setdefault("resultEvidence", {})
    read_doc = lambda ref: (staged[ref].document if ref in staged else evidence_document(identity, ref))
    assertions_changed = _evaluate_assertions(identity, state, items, runs, evaluation, read_doc)
    unchanged_doc = (not assertions_changed and current and len(runs) == len(current.get("runs", [])) and signature == json.dumps(items, sort_keys=True)
                     and frozen_signature == json.dumps(evaluation, sort_keys=True) and not gone)
    finding_updates = None
    if unchanged_doc:
        finding_updates = behavior_map.settle_finding_proof(state.get("findingStates", []), items, runs,
                                                            evaluation=evaluation, measured=tuple(state.get("measuredItems", ())), retired=retired, candidate=candidate)
    if unchanged_doc and not finding_updates:
        readiness = None if selected_only else _readiness_lines(identity, state, items,
                    documents=(current, None), candidate=active_candidate_tree(identity), keys=True)
    else:
        document = {"workflowId": workflow_id, "slug": slug, "kind": "comparison", "behaviorMap": items,
                    "evaluation": evaluation, "runs": runs, "comparedRuns": [run["runIndex"] for run in compared],
                    "candidateTree": candidate, "updatedAt": utc_timestamp(),
                    **({"retired": lapsed} if (lapsed := [*((current or {}).get("retired") or []), *gone]) else {})}
        if finding_updates is None:
            finding_updates = _settle_document(identity, state, document, candidate, run_asserts=False)
        items, evaluation, runs = document["behaviorMap"], document["evaluation"], document["runs"]
        cases = behavior_map.current_cases(items, runs, retired)
        state, _, readiness = commit_tdd(identity, slug, workflow_id, document,
                    expected_evidence_id=state.get("tddEvidence"), tree_before=before, selected_only=selected_only,
                    finding_updates=finding_updates)
    if readiness and not readiness["open"] and not selected_only and _retained(identity, state) and candidate not in (state.get("retainedChecks") or ()):
        state = check_retained(identity, slug, workflow_id)
    if prot_keys:
        settled_doc = evidence_document(identity, state.get("tddEvidence")) or {}
        settled_eval = behavior_map.evaluation_map(state, settled_doc)
        settled_runs = settled_doc.get("runs", runs)
        settled_items = settled_doc.get("behaviorMap") or []
        protected_retire.extend(_retire_keys(settled_items, settled_runs, settled_eval, [k for k in verified_correct if k in prot_keys])[1])
    rows, baseline = [], candidate == original
    live_owners = {owner["id"] for owner, _, is_live in selected if is_live and owner is not None}
    called = {(owner["id"] if owner else "-", run["runIndex"])
              for (owner, probe, is_live), run in zip(selected, compared)
              if (args.behavior_id or id(probe) in asked_ids or update is not None)
              and (owner is None or is_live or owner["id"] not in live_owners)}
    recorded_runs = {(frozen["id"], frozen["runIndex"]): (frozen, runs[frozen["runIndex"]]) for frozen in evaluation.values()
                     if behavior_map.case_key(frozen["id"], runs[frozen["runIndex"]]) not in retired}
    recorded_runs.update(((case["id"], case["comparison"]["runIndex"]), (case, case["comparison"])) for case in cases)
    shown_runs = {**{k: pair for k, pair in recorded_runs.items() if pair[1]["candidateTree"] == candidate},
                  **{("-", run["runIndex"]): (None, run) for (owner, probe, _), run in zip(selected, compared) if owner is None and id(probe) in asked_ids}}
    listed, failing, merged, divergent = set(), False, {}, []
    diagnostic = True
    for pair_key, (entry, run) in shown_runs.items():
        owner_id = entry["id"] if entry is not None else "-"
        key, source = behavior_map.case_key(owner_id, run), run["command"]
        row = {"caseKey": key, "exits": [arm["exitCode"] for arm in run["arms"]]}
        if run.get("counts"):
            row.update(counts=run["counts"], work=behavior_map.comparison_view(run)["work"])
        if divergence := behavior_map.proxy_divergence(run, owner_id) if entry is not None else None:
            divergent.append(divergence)
        errors, failure = _unexpected(entry, run, baseline, behavior_map.shared_changes(entry, run, cases) if entry is not None else ())
        if run.get("differs") and (refs := run.get("resultRefs")) and (entry is None or behavior_map.matches_result(entry)):
            row["resultRefs"] = refs
        if errors:
            row["unexpected"] = errors
            if (first := merged.setdefault((source, json.dumps([row["exits"], errors])), row)) is not row:
                if owner_id != first["caseKey"].rpartition(":")[0] and owner_id not in (names := first.setdefault("items", [first["caseKey"].rpartition(":")[0]])):
                    names.append(owner_id)
                listed.add(pair_key)
                continue
            if failure and diagnostic:
                position, failed_arm = failure
                row["unexpected"] = list(errors)
                row["unexpected"][position] += ": " + behavior_map.failure_line(failed_arm)
                diagnostic = False
            failing = True
            rows.append((row, run))
            listed.add(pair_key)
        elif run.get("bindingError") or pair_key in called or divergence:
            rows.append((row, run))
            listed.add(pair_key)
    if readiness is not None and not selected_only:  # the receipt's open states each item's failure: a row keeps what it does not say
        stated = {(name, issue.message) for name, issues in readiness["work"].items() for issue in issues}
        for row, _ in rows:
            names = row.get("items") or [row["caseKey"].rpartition(":")[0]]
            if kept := [error for error in row.pop("unexpected", ())
                        if not (any((name, error) in stated for name in names) and all(name in readiness["work"] for name in names))]:
                row["unexpected"] = kept
    receipt = operation_receipt(state, identity, kind="tdd", readiness=readiness, obligations=not selected_only,
                                otherCases=len(recorded_runs.keys() - listed),
                                **({"proxyDivergence": list(dict.fromkeys(divergent))} if divergent else {}),
                                **({"retired": [done["caseKey"] for done in gone]} if gone else {}),
                                **({"protected": list(dict.fromkeys(protected_retire))} if protected_retire else {}),
                                **({"unmatched": missing} if (missing := [key for key in dict.fromkeys(args.retire) if key not in retiring]) else {}))
    code = 2 if refused or any(run.get("bindingError") for _, run in shown_runs.values()) else 1 if failing else 0
    if update is None and not any((code, receipt.get("open"), specs, args.behavior_id, args.retire, args.correct, args.support, rows)):
        receipt["cases"] = []
    else:
        grouped = {}
        for row in refused:
            if (name := row["item"] or "-") not in (names := grouped.setdefault((row["case"], row["refused"]), [])):
                names.append(name)
        refusal_rows = [({"refused": case and reason.partition(case)[0].rstrip(" :-") or reason, **({"items": names} if names[1:] else {})}, case)
                        for (case, reason), names in grouped.items()]
        receipt["cases"], paths = _stateless_rows(identity, scratch, [*rows, *refusal_rows])
        if paths:
            receipt["paths"] = paths
    if update is not None:
        receipt.pop("otherCases", None)
        return receipt
    emit(receipt)
    return code


def approved_items(identity: RepoIdentity, state: JsonObject) -> dict[str, JsonObject]:
    ref = state.get("preflightEvidence")
    return cr._sample_input(("approved-items", identity.root, ref), lambda: {
        item["id"]: item for item in behavior_map.recorded_map(None, evidence_document(identity, ref)) or []})


def qualify_cases(identity: RepoIdentity, state: JsonObject, items: list[JsonObject], *, scratch: str | None = None) -> tuple[list[str], list[JsonObject]]:
    """Qualify preflight cases on frozen `passStartOid^{tree}` through TDD's own runner, returning `(errors, runs)`.
    The approved map is the one TDD judges: a count a case reports for an item is that item's measured target with a
    numeric remaining; a declared case that cannot prove its item, or a whole-result item (behavior_map.matches_result) whose
    case also carries a requested output change, is refused, never dropped."""
    _execution_cache(identity, state)
    original = _git(identity, "rev-parse", f"{state['passStartOid']}^{{tree}}").decode().strip()
    inventory, runs, compared_by_key, errors = _probe_files([], identity, []), [], {}, []

    def run_batch(pairs: list[tuple[JsonObject, str]]) -> None:
        keys, probes = [], []
        for entry, cmd in pairs:
            kept = original if entry.get("kind") == "preservation" else None
            key = (cmd, kept)
            if key in compared_by_key or key in keys:
                continue
            try:
                probe = _probe_capture(identity, {"command": cmd}, original, MAX_CASE_SECONDS, None, inventory, kept, scratch=scratch)
                if "WORKFLOW_GROWTH" in cr._comparison_input(identity, probe, scratch)[1]["assignments"]:
                    compared_by_key[key] = None
                    continue
            except (ValueError, RuntimeError, OSError) as exc:
                compared_by_key[key] = str(exc)
                continue
            probe["failing"] = () if kept else (original,)
            keys.append(key)
            probes.append(probe)
        if probes:
            compared_by_key.update(zip(keys, _compare_many(identity, original, original, probes, runs)))

    def issue(entry: JsonObject, cmd: str) -> str | None:
        result = compared_by_key.get((cmd, original if entry.get("kind") == "preservation" else None))
        if result is None:
            return None  # WORKFLOW_GROWTH case skipped
        if isinstance(result, str):
            return result
        arm = result["arms"][0]
        if arm["outcome"] == "incomplete":
            return arm.get("error") or behavior_map.failure_line(arm)
        if arm.get("exitCode") in (126, 127):
            return f"the command could not run (exit {arm['exitCode']}): " + behavior_map.failure_line(arm)
        if entry.get("measured") is True:
            if arm["outcome"] != "passed":
                return f"the command exited {arm['exitCode']}: " + behavior_map.failure_line(arm)
            if err := arm.get("protocolError"):
                return str(err)
            if entry.get("id") not in (result.get("counts") or {}):
                return f'its measurement reports no count for {entry["id"]}: print WORKFLOW_METRICS={{"{entry["id"]}": COUNT, ...}}, a flat object of non-negative numbers, on the workload its case measures'
            return None
        return "; ".join(_unexpected(entry, result, baseline=True)[0]) or None

    active = [e for e in items if isinstance(e, dict) and not behavior_map.readings_unsettled(e)]
    run_batch([(e, c) for e in active for c in e.get("cases") or () if isinstance(c, str) and c.strip()])
    passed = {cmd: res for (cmd, _), res in compared_by_key.items()
              if isinstance(res, dict) and res["arms"][0]["outcome"] == "passed" and not res["arms"][0].get("protocolError")}
    counted = {name: cmd for cmd, res in passed.items() for name in res.get("counts") or {}}
    unproved = lambda entry, cmd: f"{entry.get('id')}: its case {cmd} cannot prove a {entry.get('kind')} item: {issue(entry, cmd)}"
    for entry in active:
        declared = [c for c in entry.get("cases") or () if isinstance(c, str) and c.strip()]
        if entry.get("measured") is not True and entry.get("id") in counted:
            errors.append(f"{entry['id']}: {counted[entry['id']]} reports its count, a target TDD enforces only measured: set measured: true and its numeric remaining")
            for cmd in declared:
                if why := issue({**entry, "measured": True}, cmd):
                    errors.append(f"{entry.get('id')}: its case {cmd}: {why}")
        elif entry.get("measured") is True:
            if type(entry.get("remaining")) is not int:
                errors.append(f"{entry.get('id')}: measured needs its numeric remaining, the count the candidate may not exceed")
            if not declared and len(shared := [cmd for cmd, res in passed.items() if entry["id"] in (res.get("counts") or {})]) == 1:
                entry["cases"] = shared
                continue
            for cmd in declared or ["-"]:
                if why := (issue(entry, cmd) if declared else "a measured item requires a runnable case command"):
                    errors.append(f"{entry.get('id')}: its case {cmd}: {why}")
        else:
            errors.extend(unproved(entry, cmd) for cmd in declared if issue(entry, cmd) is not None)
    owners: dict[str, list[JsonObject]] = {}
    for entry in active:
        for cmd in entry.get("cases") or ([counted[entry["id"]]] if entry.get("id") in counted else ()):
            owners.setdefault(cmd, []).append(entry)
    for cmd, group in owners.items():  # a whole-result item reads a requested output change on its case as its own regression
        changes = [e["id"] for e in group if behavior_map._changes_result(e)]
        if changes and cmd in passed and passed[cmd]["arms"][0].get("resultRef"):
            errors.extend(f"{e['id']}: its case {cmd} also proves {', '.join(changes)} and prints WORKFLOW_RESULT, which {e['id']} must match whole: "
                          f"keep the requested change out of that result, or judge {e['id']} by its own count (measured, remaining, dependsOn)"
                          for e in group if behavior_map.matches_result(e))
    if not errors and any(e.get("assert") for e in items):
        stamp_assertions(identity, items, scratch)
        staged = (_EXECUTION.get() or {}).get("resultEvidence", {})
        _evaluate_assertions(identity, state, active, runs, {},
                             lambda ref: staged[ref].document if ref in staged else evidence_document(identity, ref),
                             approvals={e["id"] for e in active}, declared=True)
    return errors, runs


@comparison_scope()
def map_update(identity: RepoIdentity, state: JsonObject, value: object) -> JsonObject:
    value = behavior_map.parse_input(value, creation=False)
    previous, current = current_map(identity, state)
    runs = (current or {}).get("runs", [])
    approved = approved_items(identity, state)
    evaluation = behavior_map.evaluation_map(state, current)
    recorded = {entry["id"]: entry for entry in previous or []}
    bound = {"behavior", "basis", "seam", "expected", "measured", "remaining", "dependsOn", "assert", "boundaryInputs", "kind"}
    incoming = [entry for entry in (value.get("items") if isinstance(value.get("items"), list) else ()) if isinstance(entry, dict)]
    for entry in incoming:
        if (name := str(entry.get("id") or "").strip()) in approved:
            prior = recorded.get(name, approved[name])
            norm = lambda v: v.strip() if isinstance(v, str) else v
            locked = bound | {field for field in behavior_map.READING_FIELDS if prior.get(field)}
            if changed := [field for field in sorted(locked) if field in entry and norm(entry[field]) != norm(prior.get(field))]:
                return _lead_reply(identity, state, reused=True,
                                   kept=[f"{name} is approved ({', '.join(changed)} locked): edit the code or its test and rerun tdd; tdd --dispute {name} 'REASON' asks its advisor to change the requirement"])
    scratch = scratch_path(identity, state)
    declared = [entry for entry in incoming if isinstance(entry.get("cases"), list)]
    if declared:
        keyed = {key: run["command"] for _, key, run, _ in _known_cases(previous or [], runs, evaluation)}
        for entry in declared:
            entry["cases"] = [keyed.get(case, case) if isinstance(case, str) else case for case in entry["cases"]]
        unstartable(identity, [entry for entry in declared if all(isinstance(case, str) for case in entry["cases"])], scratch=scratch)
    added = set(approved) | {entry["id"] for entry in evaluation.values() if behavior_map.has_saving(entry)}
    updates, items = behavior_map.merge(previous or [], value, tuple(added))
    explicit_case_ids = {str(item.get("id")).strip() for item in declared}
    superseded: dict[str, str | None] = {}
    for entry in updates:
        if entry["id"] in added and (pending := recorded.get(entry["id"], {}).get("cases")):
            entry["cases"] = list(dict.fromkeys([*pending, *entry.get("cases", [])]))
        prior = recorded.get(entry["id"])
        if entry["id"] in explicit_case_ids:
            bound_new = [parse_case_command(identity, cmd, scratch)[3] for cmd in entry.get("cases", [])]
            entry["cases"] = bound_new
            if prior:
                new_ids, replacement = {_cmd_id(identity, cmd, scratch) for cmd in bound_new}, (bound_new[0] if len(bound_new) == 1 else None)
                prior_runs = [run for eid, _, run, prot in _known_cases([prior], runs, evaluation) if eid == entry["id"] and not prot]
                superseded.update({behavior_map.case_key(entry["id"], run): replacement for run in prior_runs if _cmd_id(identity, run["command"], scratch) not in new_ids})
        if "runIndex" in (prior or {}).get("comparison", {}):
            entry["comparison"] = {**prior["comparison"], "obligation": prior["comparison"].get("obligation", behavior_map.obligation(prior))}
    kept = [name for name in value.get("removed", []) if name in added]
    notice = {"kept": [f"{name} stays: an approved obligation remains bound; tdd --dispute {name} 'REASON' declines it" for name in kept]} if kept else {}
    if items == previous and not superseded:
        return {**_lead_reply(identity, state, reused=True), **notice}
    before = active_candidate_tree(identity)
    document = {"workflowId": state["workflowId"], "slug": state["slug"], "kind": "comparison",
                "behaviorMap": items, "runs": runs, "updatedAt": utc_timestamp(),
                **({"retired": current["retired"]} if (current or {}).get("retired") else {})}
    touched = {update["id"] for update in updates}
    needs_exec = explicit_case_ids | {entry["id"] for entry in items if entry["id"] in touched and entry.get("cases")}
    if not superseded:
        refresh_proof(identity, [entry for entry in items if entry["id"] in touched], state["workflowId"])
        needs_exec |= {entry["id"] for entry in items if entry["id"] in touched and (entry.get("comparison") or {}).get("fresh") is False}
    rerun = [entry["id"] for entry in items if entry["id"] in needs_exec]
    if (rerun or superseded) and not CHECK_ONLY.get():
        receipt = _run_tdd(["--repo", identity.root, *(word for identifier in rerun for word in ("--behavior-id", identifier))],
                           update=items, superseded=superseded, tree_before=before)
        return {**receipt, **notice}
    finding_updates = _settle_document(identity, state, document, active_candidate_tree(identity))
    state, _, readiness = commit_tdd(identity, state["slug"], state["workflowId"], document,
                                     expected_evidence_id=state.get("tddEvidence"), finding_updates=finding_updates)
    return _lead_reply(identity, state, readiness, **notice)


@comparison_scope()
def release(identity: RepoIdentity, state: JsonObject, draft: JsonObject, intake: JsonObject) -> JsonObject:
    """Settle pending declines in one commit."""
    if not isinstance(draft, dict):
        raise ValueError("decline decisions require a draft object")
    pending = ws.declined(state)
    items, document = current_map(identity, state)
    items, document = items or [], document or {"workflowId": state["workflowId"], "runs": []}
    mapped = {entry["id"]: entry for entry in items}
    updates, _ = behavior_map.merge(items, draft)
    released = set(draft.get("removed", []))
    revised = {update["id"] for update in updates}
    if outside := (released | revised) - (pending & mapped.keys()):
        raise WorkflowError("decline decisions must use existing pending item IDs; outside this decision: " + ", ".join(sorted(outside)))
    if conflict := released & revised:
        raise WorkflowError("cannot both revise and remove " + ", ".join(sorted(conflict)))
    edits = {update["id"]: update for update in updates if update != {k: v for k, v in mapped[update["id"]].items() if k != "comparison"}}
    # Revising a verdict or ceiling does not release the workloads it governs.
    redefined = {oid for oid, update in edits.items() if update.get("cases") != mapped[oid].get("cases")}
    approvals = {oid for oid, update in edits.items() if update.get("assert") != mapped[oid].get("assert")}
    stamp_assertions(identity, [edits[oid] for oid in approvals], scratch_path(identity, state))
    # An item newly measured is measured afresh on its bound commands: its unmeasured captures carry no meter inputs to archive.
    measuring = {oid for oid, update in edits.items() if update.get("measured") is True and mapped[oid].get("measured") is not True}
    bound = lambda e: ({} if not isinstance(e.get("comparison"), dict) else {"comparison": e["comparison"]} if e["id"] not in measuring
                       else {"cases": edits[e["id"]].get("cases") or list(e["comparison"].get("caseRuns") or [e["comparison"]["command"]])})
    items = [{**edits[e["id"]], **bound(e)} if e["id"] in edits else e for e in items if e["id"] not in released]
    evaluation = {k: ({**edits[e["id"]], "runIndex": e["runIndex"], **({"guard": True} if e.get("guard") else {}), **({"saving": e["saving"]} if "saving" in e and "remaining" not in edits[e["id"]] else {})}
                      if e["id"] in edits else e)
                  for k, e in document.get("evaluation", {}).items() if e["id"] not in released | measuring}
    document = {**document, "behaviorMap": items, "updatedAt": utc_timestamp(), "evaluation": evaluation}
    settled_state = {**state, "measuredItems": ws.released_measured_items(state.get("measuredItems", []), items, released, set(edits))}
    finding_updates = _settle_document(identity, settled_state, document, intake.get("candidateTree") or active_candidate_tree(identity), accepted=redefined, approvals=approvals)
    return commit_tdd(identity, state["slug"], state["workflowId"], document, expected_evidence_id=intake["tddEvidence"],
                      release={"released": released, "decided": set(edits), "intake": intake}, finding_updates=finding_updates)[0]


def _reject(identity: RepoIdentity, state: JsonObject, requests: list[list[str]]) -> JsonObject:
    """Reject a final finding or decline explicitly named approved map items with a compact settlement receipt;
    a measured item's decline carries its measurement."""
    all_items, current = current_map(identity, state)
    approved = approved_items(identity, state)
    items = {entry["id"]: entry for entry in all_items or [] if entry["id"] in approved}
    known_cases = _known_cases(all_items or [], (current or {}).get("runs", []), behavior_map.evaluation_map(state, current))
    keyed, by_item_cmd = {key: run["command"] for _, key, run, _ in known_cases}, {eid: run["command"] for eid, _, run, _ in known_cases}
    findings = {ref["id"]: entry for entry in state.get("findingStates", []) if entry["stage"] == "final" or entry.get("decision")
                for ref in ({"id": entry["findingId"]}, *entry.get("observations", []))}
    scratch = scratch_path(identity, state)
    records, rows = [], []
    def resolve(name: str, explicit: str) -> tuple[str, str]:
        cmd = keyed.get(explicit, explicit)
        return (name.rpartition(":")[0], cmd or keyed[name]) if name in keyed else (name, cmd or (str(by_item_cmd.get(name) or (items[name].get("cases") or [""])[0]) if name in items else ""))
    commands = {resolved: (cmd, reason_text.strip() or None)
                for target, reason_text, *words in requests for name in target.split(",")
                for resolved, cmd in (resolve(name, (words[0] if len(words) == 1 else shlex.join(words)).strip()),)}
    refuse = lambda why, **fields: rows.append({"target": target, **fields, "open": why})
    for target, (command, reason) in commands.items():
        item = items.get(target)
        if not item and target not in findings:
            refuse("no approved map item or final finding has this id")
            continue
        measures = bool(item) and item.get("measured") is True
        target = target if item else findings[target]["findingId"]
        record = {"target": target, **({"kind": "item", "status": "pending"} if item else {"kind": "finding"}), **({"reason": reason} if reason else {})}
        if (not reason) if item and not measures else not command and (item or not reason):
            refuse(f"tdd --dispute {target} 'REASON' gives its advisor the reason" if item and not measures else
                   f"{target} has no recorded case; pass tdd --dispute {target} 'REASON' 'COMMAND' to run the measurement" if item
                   else f"tdd --dispute {target} 'REASON' 'COMMAND' runs a command that disproves its premise; without a command the reason gives the user's rule or decision")
            continue
        if command and (measures or not item):
            output, err = measured(identity, command, target if item else None, strict=False, scratch=scratch)
            if err:
                refuse(err, command=command)
                continue
            record.update(command=command, exitCode=0, output=output)
        elif command:
            record["command"] = command
        record["claim"] = item["behavior"] if item else next((finding["claim"] for finding in (evidence_document(
            identity, findings[target]["intakeEvidenceId"], restore_runs=False) or {}).get("findings", []) if finding["id"] == target), "")
        records.append(record)
    summary = None
    if records:
        state = ws.commit_rejections(identity, state["slug"], state["workflowId"], records)
        if any(record["kind"] == "item" for record in records):
            consult = subprocess.run(shlex.split(ws.next_operation(identity, state)["command"]), cwd=identity.root, capture_output=True, text=True, check=False)
            state = ws.read_workflow(identity)
            if (scope := _EXECUTION.get()) is not None:
                scope["samples"].clear()
            if consult.returncode:
                summary = behavior_map.bounded_excerpt(consult.stderr.strip() or consult.stdout.strip(), limit=240)
        settled = state.get("rejections", [])[-len(records):]
    else:
        settled = []
    by_status = lambda *ss: [r["target"] for r in settled if r.get("kind") == "item" and r.get("status") in ss]
    released_ids, decided_ids, kept_ids = by_status("released"), by_status("decided"), by_status("kept")
    pending_ids = by_status("pending")
    finding_ids = [r["target"] for r in settled if r.get("kind") == "finding"]
    advice_id = next((r["advice"] for r in reversed(settled) if r.get("advice")), None)
    if len(released_ids) == 1 and not any((decided_ids, kept_ids, pending_ids, finding_ids, rows, summary)):
        return {"released": released_ids[0], "evidenceId": advice_id, "nextAction": state.get("nextAction")}
    fields = {k: v for k, v in (("released", released_ids), ("decided", decided_ids), ("kept", kept_ids), ("pending", pending_ids), ("rejected", finding_ids),
                                ("evidenceId", advice_id), ("refused", [{"target": r["target"], "open": r["open"]} for r in rows])) if v}
    receipt = _lead_reply(identity, state, **fields)
    if advice_id and not summary and advice_id not in receipt.get("next", {}).get("evidence", ()):
        doc = evidence_document(identity, advice_id, restore_runs=False) or {}
        claims = "; ".join(f"{f['id']}: {f['claim']}" for f in doc.get("findings", ()) if f.get("claim"))
        summary = claims if kept_ids else behavior_map.bounded_excerpt(claims, limit=240)
    if summary:
        receipt["summary"] = summary
    return receipt
