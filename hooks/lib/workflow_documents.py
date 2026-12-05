from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import uuid
from pathlib import Path
from .behavior_map import CREATION_SHAPE, _strings, map_errors, merge, parse_input, validate_items
from .state_store import utc_timestamp

JsonObject = dict[str, object]
_NO_DECISION = frozenset({"none", "n/a", "na", "null", "no"})


def load_json(path: str, *, label: str, unique: bool = False, allow_list: bool = False):
    try:
        raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        value = json.loads(raw, object_pairs_hook=_unique if unique else None)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"cannot read {label} JSON: {exc}") from exc
    if not isinstance(value, (dict, list) if allow_list else dict):
        raise ValueError(f"{label} input must be a JSON object")
    return value


def _unique(pairs: list[tuple[str, object]]) -> JsonObject:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"document repeats field: {key}")
        result[key] = value
    return result


def preflight_document(path: str) -> JsonObject:
    raw = load_json(path, label="preflight", unique=True)
    value = parse_input(raw, creation=True)
    errors = []
    if not _text(value.get("authoritativeContract")):
        errors.append("preflight authoritativeContract must be non-empty text")
    errors.extend(map_errors(value.get("items"), allow_runtime=False))
    if errors:
        raise ValueError("; ".join(errors))
    return {"authoritativeContract": str(value["authoritativeContract"]).strip(),
            "behaviorMap": validate_items(value["items"], allow_runtime=False)}


def finalised_draft(draft: JsonObject, changes: object, *, collect: bool = False):
    """Apply `changes` to `draft`. With `collect=True`, return `(errors, merged_draft_or_none, candidate_items)` without raising;
    a merged draft is always returned when `changes` is a valid draft object so valid edits can be held across retries."""
    if not isinstance(changes, dict) or set(changes) - {"authoritativeContract", "items", "behaviorMap", "removed"}:
        err = f"an answer's draft takes authoritativeContract, items and removed (canonical {CREATION_SHAPE})"
        return ([err], None, []) if collect else (_ for _ in ()).throw(ValueError(err))
    map_fields = {k: v for k, v in changes.items() if k != "authoritativeContract"}
    try:
        normalized = parse_input(map_fields, creation=False) if map_fields else {}
    except ValueError as exc:
        return ([str(exc)], None, []) if collect else (_ for _ in ()).throw(exc)
    contract = changes.get("authoritativeContract", draft["authoritativeContract"])
    merge_errors, candidate_items = merge(draft["behaviorMap"], normalized, collect=True)
    map_validation = list(dict.fromkeys([*merge_errors, *map_errors(candidate_items, allow_runtime=False)]))
    errors = ([] if _text(contract) else ["preflight authoritativeContract must be non-empty text"]) + map_validation
    if not errors:
        candidate_items = validate_items(candidate_items, allow_runtime=False)
    merged = {"authoritativeContract": contract.strip() if _text(contract) else draft["authoritativeContract"],
              "behaviorMap": candidate_items}
    if collect:
        return errors, merged, candidate_items
    if errors:
        raise ValueError("; ".join(errors))
    return merged


def advisor_envelope(
    path: str, *, slug: str, workflow_id: str, stage: str, producer: str,
) -> tuple[JsonObject, str]:
    try:
        raw = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
        body = re.sub(r"\A```[^\n]*\n(.*)\n```\Z", r"\1", raw.decode("utf-8").strip(), flags=re.DOTALL)
        value = json.loads(body, object_pairs_hook=_unique)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read advisor envelope JSON: {exc}") from exc
    # a reviewer's verdict file carries no verdict, its command does; the recorder binds workflow, tree and evidence, an echoed id is ignored
    stage_spec = {
        "preflight": ({"schemaVersion", "findings", "verdict"}, {"draft"}, {"approved"}),
        "final": ({"schemaVersion", "findings", "verdict"}, {"workflowId", "candidateTree", "tddEvidence"}, FINAL_ENVELOPE_VERDICTS),
        "review": ({"schemaVersion", "findings"}, {"causes", "repair"}, {None}),
    }
    fields, extra, allowed = stage_spec[stage]
    if not isinstance(value, dict) or not fields <= set(value) <= fields | extra:
        raise ValueError("advisor envelope fields do not match its stage: " + ", ".join(sorted(fields)))
    findings, verdict = value.get("findings"), value.get("verdict")
    if type(value.get("schemaVersion")) is not int or value.get("schemaVersion") != 1 or not isinstance(findings, list):
        raise ValueError("advisor envelope requires schemaVersion 1 and a findings array")
    if verdict not in allowed:
        raise ValueError(f"advisor envelope verdict {verdict!r} is incompatible with stage {stage}")
    typed = []
    identifiers = set()
    for position, item in enumerate(findings, 1):
        if not isinstance(item, dict) or not {"id", "claim"} <= set(item):
            raise ValueError(f"advisor finding {position} requires id and claim")
        identifier, kind = item["id"], item.get("kind")
        if not _text(identifier) or identifier in identifiers:
            raise ValueError("advisor finding ids must be non-empty and unique")
        if not _text(item["claim"]) or not isinstance(item.get("material", False), bool):
            raise ValueError(f"advisor finding {identifier} requires claim and material boolean")
        if kind not in ("behavioral", "nonbehavioral"):
            kind = "behavioral"
        identifiers.add(identifier)
        if (stage != "preflight" and any(key in item and not _text(item[key]) for key in ("decides", "quote"))
                or stage != "preflight" and item.get("decision") is not None and not isinstance(item["decision"], str)
                or "items" in item and (stage == "preflight" or (_strings(item["items"]) or ()) != item["items"])):
            raise ValueError(f"advisor finding {identifier}: decides, quote and decision are text when given; items is a non-empty string list")
        decision = item["decision"].strip() if stage != "preflight" and _text(item.get("decision")) else None
        if decision and decision.rstrip(".").lower() in _NO_DECISION:
            decision = None
        prior, withdrawn = item.get("priorFinding"), stage == "review" and item.get("rejected") is True  # its author's withdrawal
        valid_prior = (
            isinstance(prior, dict) and set(prior) == {"evidenceId", "id"} and all(map(_text, prior.values()))
            or isinstance(prior, str) and bool(_text(prior))
        )
        if (prior is not None or withdrawn) and not valid_prior:
            raise ValueError("priorFinding requires {evidenceId, id} or an open finding id")
        prior = prior.strip() if isinstance(prior, str) else prior
        # a verdict's finding binds through its cause, or stays open with the user's decision; a preflight finding says itself
        finding = {"id": identifier, "claim": item["claim"], "kind": kind,
                   "material": item.get("material") is True if stage == "preflight" else bool(decision)}
        if prior is not None:
            finding["priorFinding"] = prior
        if withdrawn:
            finding["rejected"] = True
        if stage != "preflight":
            for key in ("decides", "quote", "items"):
                if key in item:
                    finding[key] = item[key]
            if decision:
                finding["decision"] = decision
        typed.append(finding)
    causes, repair = value.get("causes", []), value.get("repair") or None  # a blank repair names none
    if not isinstance(causes, list) or not all(isinstance(cause, dict) and _text(cause.get("id")) and _text(cause.get("test"))
                                               and isinstance(cause.get("findings"), list) and all(_text(name) for name in cause["findings"])
                                               and isinstance(cause.get("retires", []), list) and all(_text(value) or isinstance(value, list) and all(map(_text, value))
                                                                                                      for value in cause.get("retires", [])) for cause in causes) \
            or len(identifiers | {cause["id"] for cause in causes}) != len(identifiers) + len(causes):
        raise ValueError("each cause needs its own id, its findings' ids, its test command and retires as a list")
    if repair is not None and not _text(repair):
        raise ValueError("repair is the path of the one diff that repairs every cause")
    return {
        "schemaVersion": 1,
        "slug": slug,
        "workflowId": workflow_id,
        "producer": producer,
        "stage": stage,
        "verdict": verdict,
        "findings": typed,
        **({"causes": causes} if causes else {}), **({"repair": repair} if repair is not None else {}),
        **({"draft": value["draft"]} if "draft" in value else {}),  # the approving consult's changes to the lead's draft
        "sha256": hashlib.sha256(raw).hexdigest(),
        "recordedAt": utc_timestamp(),
        "observationId": uuid.uuid4().hex,
    }, str(verdict)


FINAL_ENVELOPE_VERDICTS = {"commit-ready", "fix-before-commit", "context-mismatch"}


ITEM_SHAPE = ('{"id":"BM_X","measured":true,"remaining":0,"kind":"conformance|contract|preservation","basis":"request words or preservation, deciding each input",'
              '"behavior":"the property","seam":"...","expected":"...",'
              '"boundaryInputs":["the bounds, and what a cut leaves out"],"cases":["COMMAND"],"dependsOn":["BM_PREREQ"],'
              '"interpretations":["reading a","reading b"],"interpretation":"...","authority":"..."}')
CASE = "A case is one command the workflow runs on both trees, printing WORKFLOW_RESULT=<JSON> and, for a cost, WORKFLOW_METRICS=<JSON counts by item id>."
ADVISOR_SHAPES = {
    "preflight": '{"schemaVersion":1,"findings":[{"id":"SPEC-1","claim":"..."}],"verdict":"approved","draft":{"authoritativeContract":"text","items":[' + ITEM_SHAPE + '],"removed":["BM_Y"]}}',
    "final": ('{"schemaVersion":1,"verdict":"commit-ready|fix-before-commit|context-mismatch","findings":[{"id":"F1","claim":"...",'
              '"items":["BM_X"],'
              '"decision":"omit unless an unanswered semantic question requires reconsultation: evidence and exact question"}]}'),
    # the reviewer's verdict file: its command carries the verdict
    "review": ('{"schemaVersion":1,"findings":[{"id":"F1","claim":"...",'
               '"decides":"what decides its input","quote":"request words it relies on","decision":"evidence and the exact user decision needed",'
               '"items":["BM_X"]}],'
               '"causes":[{"id":"C1","findings":["F1"],"cause":"where it starts, what else it breaks",'
               '"test":"COMMAND","lines":{"added":0,"removed":0},"functions":{"name":"why the owner could not hold it"},"retires":[["ITEM","COMMAND"]]}],'
               '"repair":"/scratch/repair.diff"}'),
}
RECORD_SHAPES = {
    "preflight": f'{{"authoritativeContract":"text","items":[{ITEM_SHAPE}]}}',
    "advisor-result": "; ".join(f"{stage}: {ADVISOR_SHAPES[stage]}" for stage in ("preflight", "final")),
    "tdd-map": f'{{"items":[{ITEM_SHAPE}],"removed":["BM_X"]}}; use tdd --case or --correct for case-only changes; approved requirements stay locked',
}


def validate_design_declaration(value: object) -> JsonObject:
    if not isinstance(value, dict) or value.get("schemaVersion") != 1:
        raise ValueError("governed design declaration requires schemaVersion 1")
    status = value.get("status")
    if status == "present":
        if not set(value) <= {"schemaVersion", "status", "sha256"}:
            raise ValueError("present governed design declaration has unknown or missing fields")
        digest = value.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("present governed design declaration requires a SHA-256 digest")
        return {"schemaVersion": 1, "status": "present", "sha256": digest}
    if status == "absent":
        if set(value) != {"schemaVersion", "status", "reason"} or not _text(value.get("reason")):
            raise ValueError("absent governed design declaration requires only a non-empty reason")
        return {"schemaVersion": 1, "status": "absent", "reason": str(value["reason"])}
    raise ValueError("governed design declaration status must be present or absent")


def design_declaration(path: str) -> JsonObject:
    return validate_design_declaration(load_json(path, label="governed design declaration"))


def validate_gate_result(value: object) -> JsonObject:
    if (not isinstance(value, dict) or not isinstance(value.get("checks"), list)
            or not isinstance(value.get("gateVersion"), str) or not isinstance(value.get("ok"), bool)):
        raise ValueError("quality-gate output is not the bundled gate's JSON verdict")
    return {"ok": value["ok"], "errors": value.get("errors") or []}


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _git_oid(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value) is not None


def _resolved_graph(value: object) -> JsonObject:
    if not isinstance(value, dict) or value.get("status") != "resolved":
        raise ValueError("the producer returned no resolved graph result; rerun Repo Context Forge")
    if value.get("unresolved_checks") != []:
        raise ValueError("the producer left graph checks unresolved; rerun Repo Context Forge")
    entries = value.get("entries")
    if not isinstance(entries, list):
        raise ValueError("the resolved graph result has no entries list")
    # How many checks a packet plans is the producer's decision, and a packet that
    # planned none still resolved. Demanding facts here would invent a refusal for
    # every surface Repo Context Forge legitimately had nothing to ask about.
    # A present file GitNexus does not index (a lockfile) resolves as "unindexed" with
    # no identity; that is the producer's resolved answer for a file_context check.
    for entry in entries:
        if not isinstance(entry, dict) or not all(_text(entry.get(field)) for field in ("kind", "file", "target")):
            raise ValueError("a graph entry is unresolved or missing its identity")
        if entry.get("status") == "unindexed" and entry.get("kind") == "file_context":
            continue
        if entry.get("status") != "resolved" or not _text(entry.get("resolved_identity")):
            raise ValueError("a graph entry is unresolved or missing its identity")
    if any(type(value.get(metric)) is not int for metric in
           ("elapsed_ms", "process_count", "graph_call_count", "output_bytes")):
        raise ValueError("the resolved graph result is missing its execution metrics")
    revision = value.get("producer_revision")
    if not isinstance(revision, dict) or not _text(revision.get("commit")):
        raise ValueError("the resolved graph result names no producer revision")
    return value


def validate_advisor_projection(
    value: object, *, candidate_tree: str | None = None,
) -> JsonObject:
    fields = {
        "schemaVersion", "producerRevision", "sourceRepo", "sourceBaseOid",
        "committedHeadOid", "expectedCandidateTree", "indexedCandidateTree",
        "targets", "graph", "coverageGaps",
    }
    if (
        not isinstance(value, dict)
        or set(value) != fields
        or type(value.get("schemaVersion")) is not int
        or value.get("schemaVersion") != 1
    ):
        raise ValueError("advisor projection requires the installed schemaVersion 1 shape")
    revision = value.get("producerRevision")
    if (
        not isinstance(revision, dict)
        or set(revision) != {"commit", "dirty"}
        or not isinstance(revision.get("dirty"), bool)
        or not _git_oid(revision.get("commit"))
    ):
        raise ValueError("advisor projection requires canonical producer provenance")
    source_repo = value.get("sourceRepo")
    if not (_text(source_repo) or source_repo == {"gap": "source_repo_unavailable"}):
        raise ValueError("advisor projection requires canonical source repository provenance")
    for field in (
        "sourceBaseOid", "committedHeadOid", "expectedCandidateTree",
        "indexedCandidateTree",
    ):
        if not _git_oid(value.get(field)):
            raise ValueError(f"advisor projection requires a canonical Git OID for {field}")
    if value["expectedCandidateTree"] != value["indexedCandidateTree"]:
        raise ValueError("advisor projection candidate trees do not match")
    if candidate_tree is not None and value["expectedCandidateTree"] != candidate_tree:
        raise ValueError("advisor projection does not describe the active candidate tree")
    for field in ("targets", "coverageGaps"):
        if not isinstance(value.get(field), list) or not all(isinstance(item, dict) for item in value[field]):
            raise ValueError(f"advisor projection {field} must be an array of objects")
    graph = value.get("graph")
    if not isinstance(graph, dict) or set(graph) != {
        "status", "references", "requiredOmissions", "optionalOmissionCount",
    } or graph.get("status") != "resolved":
        raise ValueError("advisor projection graph has an invalid or unresolved shape")
    references = graph.get("references")
    if not isinstance(references, list) or not all(_text(item) for item in references):
        raise ValueError("advisor projection graph references must be text")
    if graph.get("requiredOmissions") != [] or type(graph.get("optionalOmissionCount")) is not int or graph["optionalOmissionCount"] < 0:
        raise ValueError("advisor projection graph omissions are invalid")
    return dict(value)


def graph_evidence_document(
    path: str,
    *,
    slug: str,
    workflow_id: str,
    source_root: str,
    canonical_source_repo: str | None,
    snapshot: JsonObject | None = None,
    snapshot_gap: str | None = None,
) -> JsonObject:
    if snapshot is not None and snapshot_gap is not None:
        raise ValueError("a snapshot binding and a snapshot gap are mutually exclusive")
    packet = load_json(path, label="packet")
    real_root = os.path.realpath(source_root)
    target = packet.get("target_state") if isinstance(packet.get("target_state"), dict) else {}
    reported = target.get("source_repo")
    if not _text(reported) or os.path.realpath(str(reported)) != real_root:
        raise ValueError(f"the packet was produced for {reported!r}, not {source_root}")
    committed_head = target.get("head_sha")
    source_base = packet["git"].get("merge_base") if isinstance(packet.get("git"), dict) else None
    if not _git_oid(committed_head) or not _git_oid(source_base):
        raise ValueError("the packet requires canonical Git committed head and merge base OIDs")
    gitnexus = packet.get("gitnexus")
    graph = _resolved_graph(gitnexus.get("analysis") if isinstance(gitnexus, dict) else None)
    authority = graph.get("authority")
    graph_source = authority.get("source_repository") if isinstance(authority, dict) else None
    if not _text(graph_source) or os.path.realpath(str(graph_source)) != real_root:
        raise ValueError(f"the graph was produced for {graph_source!r}, not {source_root}")
    snapshot_candidate = None
    if snapshot is not None:
        if not _text(snapshot.get("base")) or not _text(snapshot.get("candidate")):
            raise ValueError("a snapshot binding requires its base commit and candidate tree")
        snapshot_candidate = str(snapshot["candidate"]).strip()
    projection = validate_advisor_projection(
        packet.get("advisorProjection"), candidate_tree=snapshot_candidate,
    )
    # The advisor reads which files changed, which symbols, and why each file
    # was selected; ranking signals, symbol ranges, and analysis-worktree paths
    # cost 154KB on one pass and never reached an envelope. The wrapper forwards
    # this projection whole.
    projection["targets"] = [
        {
            "path": target.get("path"), "surface_role": target.get("surface_role"),
            "rank": target.get("rank"),
            "changed_symbols": [
                symbol.get("name") for symbol in target.get("changed_symbols") or []
                if isinstance(symbol, dict)
            ],
            "why_selected": target.get("why_selected"),
        }
        for target in projection["targets"]
    ]
    expected_source_repo: object = (
        canonical_source_repo
        if canonical_source_repo is not None
        else {"gap": "source_repo_unavailable"}
    )
    for field, label, expected in (
        ("sourceRepo", "", expected_source_repo),
        ("sourceBaseOid", "source base ", source_base),
        ("committedHeadOid", "committed head ", committed_head),
    ):
        if projection[field] != expected:
            raise ValueError(f"the advisor projection was produced for {label}{projection[field]!r}, not {expected!r}")
    document = {
        "schemaVersion": 1,
        "slug": slug,
        "workflowId": workflow_id,
        "graph": graph,
        "coverage_plan": packet.get("coverage_plan"),
        "advisorProjection": projection,
        "recordedAt": utc_timestamp(),
    }
    if snapshot is not None:
        document["gateContext"] = {
            "base": str(snapshot["base"]).strip(),
            "candidate": str(snapshot["candidate"]).strip(),
            "repo": str(gitnexus.get("repo") or ""),
        }
    elif snapshot_gap is not None:
        if not _text(snapshot_gap):
            raise ValueError("a snapshot gap requires its measured reason")
        document["gateContextGap"] = snapshot_gap.strip()
    return document




def quality_candidates(report: JsonObject) -> list[str]:
    lines = []
    for finding in report.get("findings", []):
        if finding.get("status") != "finding" or finding.get("region", {}).get("scope") == "evaluation":
            continue
        regions = finding.get("region", {}).get("regions") or [region for group in finding.get("evidence", {}).get("duplicates", []) for region in group["regions"]]
        if not regions:
            continue
        locations = sorted({str(region["path"]) + ":" + str(region["displayLine"]) for region in regions})
        rules = finding.get("matchingRules") or [{"ruleId": finding["ruleId"]}]
        matched = sorted({rule["ruleId"] + (":" + rule["evidenceClass"] if rule.get("evidenceClass") else "") for rule in rules})
        lines.append("[" + finding["findingId"] + "] " + " <> ".join(locations) + " — " + ", ".join(matched))
    return lines
